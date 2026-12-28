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
            'authority_ref': 'e' * 64,
            'issued_at': _NOW.isoformat(),
            'expires_at': _END.isoformat(),
            'observations': rows,
        }
        for purpose, rows in observations.items()
    }
    return context, binding, root, child, receipt, wire, keys, payloads


def _qualify(fixture, *, override_keys=None):
    context, binding, root, _child, receipt, wire, keys, payloads = fixture
    keys = keys if override_keys is None else override_keys
    witnesses = {
        purpose: TechnicalWitnessInput(_envelope(payload, keys[purpose]), keys[purpose].public_key(), 'e' * 64)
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
