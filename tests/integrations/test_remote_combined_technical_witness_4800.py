"""Distinct signed DNS/path/privilege observations with exact private intent."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_result_4800 import _binding
from test_remote_combined_technical_stream_4800 import _combined, _feed
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS, _envelope

from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
from app.infrastructure_automation.remote_combined_technical_result import build_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_summary import qualify_combined_technical_summary
from app.infrastructure_automation.remote_combined_technical_witness_authority import (
    CLOCK_PURPOSE,
    PURPOSES,
    CombinedWitnessAppointment,
    qualify_combined_witness_appointment,
)
from app.infrastructure_automation.remote_technical_context import TechnicalDnsRequirement
from app.infrastructure_automation.remote_technical_independent_witness import TechnicalWitnessInput
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def witness_fixture():
    context = replace(
        _context(),
        dns_policy_ref='a' * 64,
        dns_requirements=tuple(
            TechnicalDnsRequirement(target.asset_id, 'fixture.example.invalid', '192.0.2.10') for target in _TARGETS
        ),
    )
    binding = replace(_binding(), target_review_fingerprint=context.fingerprint(_TARGETS))
    root, child, dns, network, privilege = (Ed25519PrivateKey.generate() for _ in range(5))
    receipt = _envelope(
        {
            'schema': 'kaori.automation.combined_technical_result_key.v1',
            'purpose': 'combined_technical_observation_result',
            'state': 'active',
            'binding': binding.statement(),
            'public_key': child.public_key().public_bytes_raw().hex(),
            'issued_at': _NOW.isoformat(),
            'expires_at': _END.isoformat(),
        },
        root,
    )
    wire = build_combined_technical_handoff(
        _feed(_combined()).finish(status='successful', rc=0),
        binding=binding,
        targets=_TARGETS,
        sign=child.sign,
        verification_key=child.public_key(),
        issued_at=_NOW,
        expires_at=_END,
    )
    paths = assess_technical_topology(context.inventory(), context.topology()).peer_paths
    observations = {
        'dns_resolution': [
            {
                'asset_id': row.asset_id,
                'name': row.name,
                'state': 'resolved',
                'answers': ['192.0.2.10'],
                'native_evidence_ref': 'b' * 64,
            }
            for row in context.dns_requirements
        ],
        'network_path_policy': [
            {
                'kind': path.kind,
                'source_asset': path.source_asset,
                'destination_asset': path.destination_asset,
                'protocol': path.protocol,
                'port': path.port,
                'state': 'allowed',
                'native_evidence_ref': 'c' * 64,
            }
            for path in paths
        ],
        'privileged_identity': [
            {
                'asset_id': target.asset_id,
                'effective_uid': 1000,
                'state': 'eligible',
                'privilege_scope': 'prospective_kubespray_privilege_policy',
                'native_evidence_ref': 'd' * 64,
            }
            for target in _TARGETS
        ],
    }
    keys = {'dns_resolution': dns, 'network_path_policy': network, 'privileged_identity': privilege}
    payloads = {
        purpose: {
            'schema': 'kaori.automation.combined_technical_independent_witness.v1',
            'purpose': purpose,
            'binding': binding.statement(),
            'result_fingerprint': sha256(wire).hexdigest(),
            'context_fingerprint': context.fingerprint(_TARGETS),
            'authority_ref': sha256(purpose.encode()).hexdigest(),
            'issued_at': _NOW.isoformat(),
            'expires_at': _END.isoformat(),
            'observations': rows,
        }
        for purpose, rows in observations.items()
    }
    return context, binding, root, child, receipt, wire, keys, payloads


def make_appointment(binding, keys, refs, *, root=None, issued=_NOW, expires=_END, change=None):
    # Synthetic independent fixture only, not a live appointment.
    root = root or Ed25519PrivateKey.generate()
    keys = {**keys, **{p: Ed25519PrivateKey.generate() for p in PURPOSES - set(keys)}}
    refs = {**{p: sha256(p.encode()).hexdigest() for p in PURPOSES}, **refs}
    payload = {
        'schema': 'kaori.automation.combined_technical_observer_appointment.v1',
        'purpose': 'combined_technical_observer_appointment',
        'binding': binding.statement(),
        'pins': {
            p: {'public_key': key.public_key().public_bytes_raw().hex(), 'authority_ref': refs[p]}
            for p, key in keys.items()
        },
        'issued_at': issued.isoformat(),
        'expires_at': expires.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    if change:
        change(payload)
    wire = _envelope(payload, root)
    return CombinedWitnessAppointment(wire, sha256(wire).hexdigest(), root.public_key().public_bytes_raw())


def _qualify(fixture, *, override_keys=None, appointment_override=None):
    context, binding, root, _child, receipt, wire, keys, payloads = fixture
    appointment = appointment_override or make_appointment(binding, keys, {})
    keys = keys if override_keys is None else override_keys
    witnesses = {
        purpose: TechnicalWitnessInput(
            _envelope(payload, keys[purpose]), keys[purpose].public_key(), payload['authority_ref']
        )
        for purpose, payload in payloads.items()
    }
    return qualify_combined_technical_summary(
        wire,
        context=context,
        binding=binding,
        targets=_TARGETS,
        root_key=root.public_key(),
        receipt_wire=receipt,
        not_before=_NOW,
        not_after=_END,
        now=_NOW + timedelta(seconds=3),
        independent_witnesses=witnesses,
        witness_appointment=appointment,
    )


def test_distinct_independent_receipts_validate_exact_observations_without_promotion(witness_fixture):
    summary = _qualify(witness_fixture)
    assert summary['dns_status'] == 'observed_resolution'
    assert summary['network_policy_status'] == 'observed_policy'
    assert summary['privilege_status'] == 'observed_policy'
    assert len(summary['independent_witness_fingerprints']) == 3
    assert summary['full_preflight_verified'] is False
    assert summary['execution_authorized'] is False
    assert summary['os_supported_hosts'] == 3
    assert summary['capacity_qualified_hosts'] == 3
    assert 'current_os_capacity' not in summary['independent_requirements']
    assert 'source_ee_admission' in summary['independent_requirements']
    assert 'remote_cessation' in summary['independent_requirements']
    assert 'fixture.example.invalid' not in str(summary)
    assert '192.0.2.10' not in str(summary)


@pytest.mark.parametrize(
    ('purpose', 'change'),
    [
        ('dns_resolution', lambda p: p['observations'][0].update(name='other.example.invalid')),
        ('dns_resolution', lambda p: p['observations'][0].update(answers=['invalid'])),
        ('dns_resolution', lambda p: p['observations'].pop()),
        ('network_path_policy', lambda p: p['observations'][0].update(port=22)),
        ('network_path_policy', lambda p: p['observations'][0].update(protocol='udp')),
        ('privileged_identity', lambda p: p['observations'][0].update(effective_uid=0)),
        ('privileged_identity', lambda p: p['observations'][0].update(execution_authorized=True)),
        ('privileged_identity', lambda p: p.update(purpose='network_path_policy')),
        ('dns_resolution', lambda p: p.update(result_fingerprint='a' * 64)),
        ('dns_resolution', lambda p: p.update(schema='kaori.automation.technical_independent_witness.v1')),
    ],
)
def test_signed_wrong_scope_or_malformed_witness_denied(witness_fixture, purpose, change):
    payloads = witness_fixture[-1]
    change(payloads[purpose])
    with pytest.raises(AutomationPilotDenied):
        _qualify(witness_fixture)


def test_unknown_path_and_wrong_dns_answer_stay_nonqualifying(witness_fixture):
    payloads = witness_fixture[-1]
    payloads['network_path_policy']['observations'][0]['state'] = 'unknown'
    payloads['dns_resolution']['observations'][0]['answers'] = ['192.0.2.20']
    summary = _qualify(witness_fixture)
    assert summary['network_policy_status'] == 'unknown'
    assert summary['dns_status'] == 'blocked'
    assert 'network_path_policy' in summary['independent_requirements']
    assert 'dns_resolution' in summary['independent_requirements']


def test_result_signer_or_shared_independent_key_cannot_produce_witnesses(witness_fixture):
    _context_value, _binding_value, _root, child, _receipt, _wire, keys, _payloads = witness_fixture
    with pytest.raises(AutomationPilotDenied):
        _qualify(witness_fixture, override_keys={**keys, 'dns_resolution': child})
    with pytest.raises(AutomationPilotDenied):
        _qualify(witness_fixture, override_keys={**keys, 'network_path_policy': keys['dns_resolution']})


def test_self_selected_unappointed_witness_keys_are_not_accepted(witness_fixture):
    context, binding, root, _child, receipt, wire, keys, payloads = witness_fixture
    # A cryptographically valid signature from a distinct caller-selected key
    # proves only possession, not separately admitted observer authority.
    witnesses = {
        purpose: TechnicalWitnessInput(_envelope(payload, keys[purpose]), keys[purpose].public_key(), 'e' * 64)
        for purpose, payload in payloads.items()
    }
    with pytest.raises(AutomationPilotDenied):
        qualify_combined_technical_summary(
            wire,
            context=context,
            binding=binding,
            targets=_TARGETS,
            root_key=root.public_key(),
            receipt_wire=receipt,
            not_before=_NOW,
            not_after=_END,
            now=_NOW + timedelta(seconds=3),
            independent_witnesses=witnesses,
        )


@pytest.mark.parametrize(
    'change',
    [
        lambda p: p.update(execution_authorized=True),
        lambda p: p.update(mutation_authorized=True),
        lambda p: p.update(purpose='other'),
        lambda p: p['pins'].pop(CLOCK_PURPOSE),
        lambda p: p['pins']['dns_resolution'].update(authority_ref=p['pins']['network_path_policy']['authority_ref']),
        lambda p: p['pins']['dns_resolution'].update(public_key=p['pins']['network_path_policy']['public_key']),
        lambda p: p['binding'].update(connection_id=999),
        lambda p: p['binding'].update(attempt_nonce='0' * 64),
    ],
)
def test_appointment_rejects_wrong_scope_role_reuse_and_authority_claims(witness_fixture, change):
    _ctx, binding, _root, _child, _receipt, _wire, keys, _payloads = witness_fixture
    appointment = make_appointment(binding, keys, {}, change=change)
    with pytest.raises(AutomationPilotDenied):
        _qualify(witness_fixture, appointment_override=appointment)


def test_appointment_digest_root_and_purpose_pin_are_independently_bound(witness_fixture):
    _ctx, binding, root, child, _receipt, _wire, keys, payloads = witness_fixture
    appointment = make_appointment(binding, keys, {})
    for bad in (
        replace(appointment, expected_fingerprint='0' * 64),
        replace(appointment, root_public_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw()),
        make_appointment(binding, keys, {}, root=root),
        make_appointment(binding, {**keys, CLOCK_PURPOSE: child}, {}),
        make_appointment(binding, keys, {}, expires=_NOW + timedelta(seconds=2)),
        make_appointment(binding, keys, {}, expires=_END + timedelta(seconds=1)),
    ):
        with pytest.raises(AutomationPilotDenied):
            _qualify(witness_fixture, appointment_override=bad)
    # A valid signature with a wrong native authority ref remains denied.
    payloads['dns_resolution']['authority_ref'] = '9' * 64
    with pytest.raises(AutomationPilotDenied):
        _qualify(witness_fixture)


def test_witness_validity_cannot_extend_appointment_window(witness_fixture):
    _ctx, binding, _root, _child, _receipt, _wire, keys, _payloads = witness_fixture
    shorter = make_appointment(binding, keys, {}, expires=_END - timedelta(seconds=1))
    with pytest.raises(AutomationPilotDenied):
        _qualify(witness_fixture, appointment_override=shorter)


def test_appointment_excludes_all_existing_native_purpose_keys(witness_fixture):
    _ctx, binding, _root, _child, _receipt, _wire, keys, _payloads = witness_fixture
    appointment = make_appointment(binding, keys, {})
    with pytest.raises(AutomationPilotDenied):
        qualify_combined_witness_appointment(
            appointment,
            binding=binding,
            not_before=_NOW,
            not_after=_END,
            now=_NOW + timedelta(seconds=1),
            excluded_keys=(keys['dns_resolution'].public_key().public_bytes_raw(),),
        )


def test_bundle_transports_all_four_purpose_evidence_without_keys_or_authority_claims(witness_fixture):
    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.remote_combined_technical_witness_bundle import decode_combined_witness_bundle

    context, binding, root, child, receipt, _old_wire, keys, payloads = witness_fixture
    clock = Ed25519PrivateKey.generate()
    keys = {**keys, CLOCK_PURPOSE: clock}
    refs = {CLOCK_PURPOSE: sha256(CLOCK_PURPOSE.encode()).hexdigest()}
    epoch = int(_NOW.timestamp() * 1000)
    events = _combined()
    for index in (1, 4, 7):
        events[index]['event_data']['res']['clock'] = {
            'state': 'observed',
            'synchronized': True,
            'observed_epoch_ms': epoch + 500,
        }
    wire = build_combined_technical_handoff(
        _feed(events).finish(status='successful', rc=0),
        binding=binding,
        targets=_TARGETS,
        sign=child.sign,
        verification_key=child.public_key(),
        issued_at=_NOW + timedelta(seconds=2),
        expires_at=_END,
    )
    actual = sha256(wire).hexdigest()
    appointment = make_appointment(binding, keys, refs)
    for payload in payloads.values():
        payload['result_fingerprint'] = actual
    clock_payload = {
        'schema': 'kaori.automation.combined_technical_clock_reference.v1',
        'purpose': CLOCK_PURPOSE,
        'binding': binding.statement(),
        'result_fingerprint': actual,
        'reference_authority_ref': refs[CLOCK_PURPOSE],
        'reference_synchronized': True,
        'windows': [
            {'asset_id': t.asset_id, 'before_epoch_ms': epoch, 'after_epoch_ms': epoch + 1000} for t in _TARGETS
        ],
        'issued_at': (_NOW + timedelta(seconds=2)).isoformat(),
        'expires_at': _END.isoformat(),
    }
    body = {
        'schema': 'kaori.automation.combined_technical_witness_bundle.v1',
        'binding': binding.statement(),
        'result_fingerprint': actual,
        'appointment_fingerprint': appointment.expected_fingerprint,
        'witnesses': {p: _envelope(payload, keys[p]).hex() for p, payload in payloads.items()},
        'clock': _envelope(clock_payload, clock).hex(),
    }
    inputs = dict(
        appointment=appointment,
        binding=binding,
        result_fingerprint=actual,
        not_before=_NOW,
        not_after=_END,
        now=_NOW + timedelta(seconds=3),
        excluded_keys=(root.public_key().public_bytes_raw(), child.public_key().public_bytes_raw()),
    )
    decoded = decode_combined_witness_bundle(canonical_statement(body), **inputs)
    result = qualify_combined_technical_summary(
        wire,
        context=context,
        binding=binding,
        targets=_TARGETS,
        root_key=root.public_key(),
        receipt_wire=receipt,
        not_before=_NOW,
        not_after=_END,
        now=_NOW + timedelta(seconds=3),
        witness_appointment=appointment,
        independent_witnesses=decoded.witnesses,
        clock_reference_wire=decoded.clock_reference_wire,
        clock_observer_key=decoded.clock_observer_key,
        clock_reference_authority_ref=decoded.clock_reference_authority_ref,
    )
    assert result['clock_status'] == 'observed_within_bound'
    assert result['dns_status'] == 'observed_resolution'
    assert result['network_policy_status'] == result['privilege_status'] == 'observed_policy'
    assert result['independent_requirements'] == ['source_ee_admission', 'canonical_commit', 'remote_cessation']
    assert result['full_preflight_verified'] is result['execution_authorized'] is False
    for bad in (
        {**body, 'observer_key': 'a' * 64},
        {**body, 'result_fingerprint': '0' * 64},
        {**body, 'appointment_fingerprint': '0' * 64},
        {**body, 'clock': None, 'witnesses': {}},
        {**body, 'witnesses': {'dns_resolution': 'zz'}},
        {**body, 'witnesses': {'dns_resolution': {'public_key': 'a' * 64}}},
        {**body, 'witnesses': {'unknown': 'aa'}},
    ):
        with pytest.raises(AutomationPilotDenied):
            decode_combined_witness_bundle(canonical_statement(bad), **inputs)
