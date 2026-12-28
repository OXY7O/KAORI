"""Separate technical result signature/receipt fixture; no live authority."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_technical_result_binding import (
    TechnicalResultBinding,
    technical_targets_fingerprint,
)
from app.infrastructure_automation.remote_technical_result_handoff import (
    build_technical_result_handoff,
    verify_technical_result_handoff,
)
from app.infrastructure_automation.remote_technical_source import technical_source_fingerprint
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalHost, RemoteTechnicalReview
from app.infrastructure_automation.source import AutomationPilotDenied

_NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
_END = _NOW + timedelta(seconds=90)
_TARGETS = tuple(
    RemoteFactsTarget(f'kaori-{i}', f'00000000-0000-4000-8000-00000000000{i}', 'control_plane' if i == 1 else 'worker')
    for i in (1, 2, 3)
)


def _binding():
    return TechnicalResultBinding(
        '00000000-0000-4000-8000-000000000099',
        12,
        2,
        '1' * 64,
        technical_source_fingerprint(),
        '2' * 64,
        '3' * 64,
        '4' * 64,
        '5' * 64,
        '6' * 64,
        '7' * 64,
        '8' * 64,
        'sha256:' + '9' * 64,
        technical_targets_fingerprint(_TARGETS),
    )


def _review():
    hosts = []
    for index, target in enumerate(_TARGETS, 1):
        network = {
            'asset_id': target.asset_id,
            'interfaces': {'state': 'observed', 'addresses': [f'172.20.10.{index}/24']},
            'routes': {'state': 'observed', 'networks': ['172.20.10.0/24']},
        }
        clock = {'state': 'unknown', 'synchronized': None, 'observed_epoch_ms': 1798452000000}
        prerequisites = {
            'service_manager': {'state': 'observed', 'systemd': True},
            'cgroup': {'state': 'observed', 'mode': 'v2'},
            'swap': {'state': 'observed', 'active_count': 0},
            'resolver': {'state': 'observed', 'nameserver_count': 1},
            'ports': {'state': 'observed', 'occupied': ['tcp:22'], 'tcp_nodeport_occupied_count': 0},
            'kernel': {'state': 'observed', 'overlay_filesystem_listed': True, 'modules_listed': ['vxlan']},
            'module_availability': {'state': 'unknown', 'modules_available': []},
        }
        hosts.append(
            RemoteTechnicalHost(
                target.asset_id,
                target.role,
                canonical_statement(network),
                canonical_statement(clock),
                1000,
                canonical_statement(prerequisites),
            )
        )
    return RemoteTechnicalReview(tuple(hosts))


def _envelope(payload, key):
    return canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})


@pytest.fixture
def signed_fixture():
    root, child = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    binding = _binding()
    receipt_payload = {
        'schema': 'kaori.automation.technical_result_key.v1',
        'purpose': 'technical_observation_result',
        'state': 'active',
        'binding': binding.statement(),
        'public_key': child.public_key().public_bytes_raw().hex(),
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
    }
    receipt = _envelope(receipt_payload, root)
    result = build_technical_result_handoff(
        _review(),
        binding=binding,
        targets=_TARGETS,
        sign=child.sign,
        verification_key=child.public_key(),
        issued_at=_NOW + timedelta(seconds=1),
        expires_at=_END,
    )
    return binding, root, child, receipt_payload, receipt, result


def _verify(fixture, **overrides):
    binding, root, _child, _payload, receipt, wire = fixture
    params = {
        'binding': binding,
        'targets': _TARGETS,
        'root_key': root.public_key(),
        'receipt_wire': receipt,
        'not_before': _NOW,
        'not_after': _END,
        'now': _NOW + timedelta(seconds=3),
    }
    params.update(overrides)
    return verify_technical_result_handoff(params.pop('wire', wire), **params)


def test_distinct_signed_result_is_verified_but_always_partial(signed_fixture):
    result = _verify(signed_fixture)
    assert len(result.fingerprint) == 64
    assert len(result.receipt_fingerprint) == 64
    assert len(result.review.hosts) == 3
    assert result.review.hosts[0].clock['state'] == 'unknown'
    assert result.full_preflight_verified is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert '172.20.10' not in repr(result)
    assert signed_fixture[0].statement()['operation'] == 'automation_kubespray_technical_observations'


@pytest.mark.parametrize(
    'field,value',
    [
        ('actor_id', 13),
        ('connection_id', 3),
        ('attempt_nonce', 'a' * 64),
        ('target_review_fingerprint', 'b' * 64),
        ('host_registry_fingerprint', 'c' * 64),
        ('host_access_fingerprint', 'd' * 64),
        ('inventory_store_binding', 'e' * 64),
        ('runtime_evidence_fingerprint', 'f' * 64),
        ('attempt_authority_fingerprint', 'a' * 64),
    ],
)
def test_signed_receipt_and_result_do_not_transfer_to_changed_scope(signed_fixture, field, value):
    changed = replace(signed_fixture[0], **{field: value})
    with pytest.raises(AutomationPilotDenied):
        _verify(signed_fixture, binding=changed)


@pytest.mark.parametrize(
    'change',
    [
        {'schema': 'kaori.automation.remote_result_key.v2'},
        {'purpose': 'facts_result'},
        {'state': 'revoked'},
        {'expires_at': (_END + timedelta(seconds=1)).isoformat()},
        {'issued_at': (_NOW + timedelta(seconds=5)).isoformat()},
    ],
)
def test_facts_key_purpose_revoked_or_stale_receipt_cannot_qualify(signed_fixture, change):
    _binding_value, root, _child, payload, _receipt, _wire = signed_fixture
    with pytest.raises(AutomationPilotDenied):
        _verify(signed_fixture, receipt_wire=_envelope(payload | change, root))


def test_wrong_root_or_supplied_result_key_refusal(signed_fixture):
    _binding_value, root, _child, payload, _receipt, _wire = signed_fixture
    with pytest.raises(AutomationPilotDenied):
        _verify(signed_fixture, root_key=Ed25519PrivateKey.generate().public_key())
    with pytest.raises(AutomationPilotDenied):
        _verify(
            signed_fixture,
            receipt_wire=_envelope(payload | {'public_key': root.public_key().public_bytes_raw().hex()}, root),
        )


@pytest.mark.parametrize(
    'change',
    [
        lambda payload: payload.update(execution_authorized=True),
        lambda payload: payload['observations'].update(full_preflight_verified=True),
        lambda payload: payload['observations']['hosts'][0].update(raw_stdout='fixture'),
        lambda payload: payload['observations']['hosts'][0]['network']['interfaces'].update(addresses=['bad']),
        lambda payload: payload['observations']['hosts'].append(payload['observations']['hosts'][0]),
        lambda payload: payload.update(schema='kaori.automation.remote_facts_handoff.v1'),
    ],
)
def test_even_valid_signature_cannot_override_partial_wire_schema(signed_fixture, change):
    _binding_value, _root, child, _receipt_payload, _receipt, wire = signed_fixture
    payload = json.loads(wire)['payload']
    change(payload)
    with pytest.raises(AutomationPilotDenied):
        _verify(signed_fixture, wire=_envelope(payload, child))


def test_expired_or_unapproved_attempt_window_denies(signed_fixture):
    for overrides in (
        {'now': _END},
        {'not_after': _END + timedelta(seconds=1)},
        {'not_before': _NOW + timedelta(seconds=2)},
    ):
        with pytest.raises(AutomationPilotDenied):
            _verify(signed_fixture, **overrides)
