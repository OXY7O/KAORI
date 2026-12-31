"""Integrated source-only native producer; all identities and observations are synthetic."""

from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_stream_4800 import _combined, _feed
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS, _envelope

from app.infrastructure_automation.remote_combined_technical_result import build_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_witness_authority import CLOCK_PURPOSE, PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_witness_producer as producer


@pytest.fixture
def prepared(witness_fixture):
    context, binding, root, child, receipt, _wire, witness_keys, payloads = witness_fixture
    keys = {
        'appointment': Ed25519PrivateKey.generate(),
        'dns-policy': Ed25519PrivateKey.generate(),
        **{f'witness:{p}': witness_keys.get(p, Ed25519PrivateKey.generate()) for p in PURPOSES},
        **{f'provider:{p}': Ed25519PrivateKey.generate() for p in PURPOSES},
    }
    refs = {role: sha256(role.encode()).hexdigest() for role in keys}
    pins = {
        role: producer.NativePublicPin(key.public_key().public_bytes_raw(), refs[role]) for role, key in keys.items()
    }
    deployment = Ed25519PrivateKey.generate()
    scope = producer.NativeWitnessScope(
        'kaori-dev-fresh-vscode-' + 'a' * 16,
        '00000000-0000-4000-8000-000000000099',
        'a' * 40,
        'sha256:' + 'b' * 64,
        binding.connection_id,
        binding.source_review_fingerprint,
        binding.ee_digest,
    )
    manifest = {
        'schema': producer.INSTALL_SCHEMA,
        'purpose': 'combined_native_witness_installation',
        'scope': asdict(scope),
        'pins': {
            role: {'public_key': pin.public_key.hex(), 'authority_ref': pin.authority_ref} for role, pin in pins.items()
        },
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    manifest_wire = _envelope(manifest, deployment)
    excluded = (root.public_key().public_bytes_raw(), child.public_key().public_bytes_raw())
    installed = producer.qualify_native_witness_installation(
        manifest_wire,
        expected_fingerprint=sha256(manifest_wire).hexdigest(),
        deployment_root=deployment.public_key().public_bytes_raw(),
        scope=scope,
        now=_NOW + timedelta(seconds=1),
        read_native_pin=lambda role: pins[role],
        excluded_keys=excluded,
    )
    epoch = int(_NOW.timestamp() * 1000) + 1000
    events = _combined()
    for i in (1, 4, 7):
        events[i]['event_data']['res']['clock'] = {
            'state': 'observed',
            'synchronized': True,
            'observed_epoch_ms': epoch + 500,
        }
    result = build_combined_technical_handoff(
        _feed(events).finish(status='successful', rc=0),
        binding=binding,
        targets=_TARGETS,
        sign=child.sign,
        verification_key=child.public_key(),
        issued_at=_NOW + timedelta(seconds=2),
        expires_at=_END,
    )
    observation_rows = {p: row['observations'] for p, row in payloads.items()}
    observation_rows[CLOCK_PURPOSE] = {
        'reference_synchronized': True,
        'windows': [
            {'asset_id': t.asset_id, 'before_epoch_ms': epoch, 'after_epoch_ms': epoch + 1000} for t in _TARGETS
        ],
    }
    return dict(
        context=context,
        binding=binding,
        root=root,
        receipt=receipt,
        result=result,
        installation=installed,
        keys=keys,
        refs=refs,
        pins=pins,
        manifest=manifest,
        manifest_wire=manifest_wire,
        deployment=deployment,
        scope=scope,
        excluded=excluded,
        rows=observation_rows,
    )


def appointment(f, *, read_current=None, signer=None):
    return producer.prepare_native_witness_appointment(
        installation=f['installation'],
        binding=f['binding'],
        not_before=_NOW,
        not_after=_END,
        clock=lambda: _NOW + timedelta(seconds=1),
        read_current=read_current or (lambda: f['installation']),
        sign_appointment=signer or f['keys']['appointment'].sign,
        excluded_keys=f['excluded'],
    )


def provider_wires(f, change=None):
    out = {}
    appointed = appointment(f)
    for purpose, rows in f['rows'].items():
        start = {
            'schema': producer.PROVIDER_START_SCHEMA,
            'purpose': purpose,
            'binding': f['binding'].statement(),
            'context_fingerprint': f['context'].fingerprint(_TARGETS),
            'appointment_fingerprint': appointed.expected_fingerprint,
            'provider_authority_ref': f['refs']['provider:' + purpose],
            'native_capture_ref': sha256(purpose.encode()).hexdigest(),
            'source_fingerprint': sha256(('source:' + purpose).encode()).hexdigest(),
            'issued_at': (_NOW + timedelta(seconds=1)).isoformat(),
            'expires_at': _END.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        payload = {
            'schema': producer.PROVIDER_SCHEMA,
            'purpose': purpose,
            'binding': f['binding'].statement(),
            'context_fingerprint': f['context'].fingerprint(_TARGETS),
            'result_fingerprint': sha256(f['result']).hexdigest(),
            'appointment_fingerprint': appointed.expected_fingerprint,
            'start_receipt': _envelope(start, f['keys']['provider:' + purpose]).hex(),
            'provider_authority_ref': f['refs']['provider:' + purpose],
            'issued_at': (_NOW + timedelta(seconds=2)).isoformat(),
            'expires_at': _END.isoformat(),
            'observations': rows,
        }
        if change:
            change(purpose, payload)
        out[purpose] = _envelope(payload, f['keys']['provider:' + purpose])
    return out


def produce(f, *, wires=None, signing=None, current=None):
    wires = provider_wires(f) if wires is None else wires
    return producer.produce_native_witness_bundle(
        installation=f['installation'],
        appointment=appointment(f),
        context=f['context'],
        binding=f['binding'],
        targets=_TARGETS,
        result_wire=f['result'],
        root_key=f['root'].public_key(),
        receipt_wire=f['receipt'],
        not_before=_NOW,
        not_after=_END,
        clock=lambda: _NOW + timedelta(seconds=3),
        read_current=current or (lambda: f['installation']),
        read_provider=lambda purpose: wires.get(purpose),
        sign_witness=signing or (lambda purpose, statement: f['keys']['witness:' + purpose].sign(statement)),
        excluded_keys=f['excluded'],
    )


def test_integrated_producer_issues_only_exact_app_identified_four_purpose_bundle(prepared):
    out = produce(prepared)
    assert out is not None
    assert out.summary['dns_status'] == 'observed_resolution'
    assert out.summary['clock_status'] == 'observed_within_bound'
    assert out.summary['network_policy_status'] == out.summary['privilege_status'] == 'observed_policy'
    assert out.summary['full_preflight_verified'] is out.summary['execution_authorized'] is False
    assert out.summary['independent_requirements'] == ['source_ee_admission', 'canonical_commit', 'remote_cessation']


@pytest.mark.parametrize(
    'kind',
    [
        'wrong_binding',
        'wrong_result',
        'wrong_context',
        'wrong_provider',
        'expired',
        'unsupported',
        'untrusted_signature',
        'native_pin_drift',
    ],
)
def test_wrong_native_source_receipt_or_installation_drift_refused_before_any_witness_sign(prepared, kind):
    def change(p, body):
        if p != 'dns_resolution':
            return
        if kind == 'wrong_binding':
            body['binding']['connection_id'] = 999
        elif kind == 'wrong_result':
            body['result_fingerprint'] = '0' * 64
        elif kind == 'wrong_context':
            body['context_fingerprint'] = '0' * 64
        elif kind == 'wrong_provider':
            body['provider_authority_ref'] = '0' * 64
        elif kind == 'expired':
            body['expires_at'] = (_NOW + timedelta(seconds=2)).isoformat()
        elif kind == 'unsupported':
            body['observations'][0]['privilege'] = 'root'

    wires = provider_wires(prepared, change)
    if kind == 'untrusted_signature':
        wires['dns_resolution'] = wires['dns_resolution'].replace(b'"signature":"', b'"signature":"00', 1)
    current = (lambda: None) if kind == 'native_pin_drift' else (lambda: prepared['installation'])
    signs = []
    with pytest.raises(AutomationPilotDenied):
        produce(prepared, wires=wires, current=current, signing=lambda purpose, statement: signs.append(purpose))
    assert not signs


def test_missing_provider_key_does_not_produce_fake_pass(prepared):
    wires = provider_wires(prepared)
    wires.pop('dns_resolution')
    wires.pop(CLOCK_PURPOSE)
    out = produce(prepared, wires=wires)
    assert out.summary['dns_status'] == out.summary['clock_status'] == 'unknown'
    assert out.summary['network_policy_status'] == 'observed_policy'
    assert out.summary['full_preflight_verified'] is False
    assert produce(prepared, wires={}) is None


def test_installation_pin_metadata_and_role_isolation_must_be_current(prepared):
    f = prepared
    args = dict(
        expected_fingerprint=sha256(f['manifest_wire']).hexdigest(),
        deployment_root=f['deployment'].public_key().public_bytes_raw(),
        scope=f['scope'],
        now=_NOW + timedelta(seconds=1),
        read_native_pin=lambda role: f['pins'][role],
        excluded_keys=f['excluded'],
    )
    for drift in (
        {'expected_fingerprint': '0' * 64},
        {'scope': replace(f['scope'], connection_id=999)},
        {'read_native_pin': lambda role: f['pins']['appointment']},
        {'excluded_keys': (f['pins']['appointment'].public_key,)},
    ):
        with pytest.raises(AutomationPilotDenied):
            producer.qualify_native_witness_installation(f['manifest_wire'], **{**args, **drift})
    with pytest.raises(AutomationPilotDenied):
        appointment(f, signer=f['keys']['witness:dns_resolution'].sign)


def test_clock_observation_before_provider_start_refuses_even_inside_appointment(prepared):
    def change(purpose, payload):
        if purpose == CLOCK_PURPOSE:
            import json

            start = json.loads(bytes.fromhex(payload['start_receipt']))['payload']
            start['issued_at'] = (_NOW + timedelta(milliseconds=1100)).isoformat()
            payload['start_receipt'] = _envelope(start, prepared['keys']['provider:' + purpose]).hex()

    signs = []
    wires = provider_wires(prepared, change)
    with pytest.raises(AutomationPilotDenied):
        produce(prepared, wires=wires, signing=lambda purpose, statement: signs.append(purpose))
    assert not signs
