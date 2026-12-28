"""Source-only signed technical context and redacted partial result assessment."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_technical_signed_handoff_4800 import (
    _END,
    _NOW,
    _TARGETS,
    _binding,
    _envelope,
    _review,
)

from app.infrastructure_automation.remote_technical_context import TechnicalInventoryMember, TechnicalReviewContext
from app.infrastructure_automation.remote_technical_result_handoff import build_technical_result_handoff
from app.infrastructure_automation.remote_technical_summary import qualify_technical_partial_summary
from app.infrastructure_automation.source import AutomationPilotDenied


def _context():
    return TechnicalReviewContext(
        connection_id=2,
        target_authority_ref='a' * 64,
        host_registry_fingerprint='6' * 64,
        host_access_fingerprint='7' * 64,
        inventory_store_binding='8' * 64,
        members=tuple(
            TechnicalInventoryMember(target.asset_id, target.role, f'172.20.10.{index}', 22)
            for index, target in enumerate(_TARGETS, 1)
        ),
        pod_cidr='10.233.64.0/18',
        service_cidr='10.233.0.0/18',
    )


@pytest.fixture
def context_fixture():
    context = _context()
    binding = replace(_binding(), target_review_fingerprint=context.fingerprint(_TARGETS))
    root, child = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    receipt = _envelope(
        {
            'schema': 'kaori.automation.technical_result_key.v1',
            'purpose': 'technical_observation_result',
            'state': 'active',
            'binding': binding.statement(),
            'public_key': child.public_key().public_bytes_raw().hex(),
            'issued_at': _NOW.isoformat(),
            'expires_at': _END.isoformat(),
        },
        root,
    )
    wire = build_technical_result_handoff(
        _review(),
        binding=binding,
        targets=_TARGETS,
        sign=child.sign,
        verification_key=child.public_key(),
        issued_at=_NOW,
        expires_at=_END,
    )
    return context, binding, root, receipt, wire


def _qualify(fixture, **overrides):
    context, binding, root, receipt, wire = fixture
    values = {
        'context': context,
        'binding': binding,
        'targets': _TARGETS,
        'root_key': root.public_key(),
        'receipt_wire': receipt,
        'not_before': _NOW,
        'not_after': _END,
        'now': _NOW + timedelta(seconds=3),
    }
    values.update(overrides)
    return qualify_technical_partial_summary(values.pop('wire', wire), **values)


def test_signed_exact_context_yields_redacted_partial_technical_summary(context_fixture):
    summary = _qualify(context_fixture)
    assert summary['status'] == 'partially_succeeded'
    assert summary['network_status'] == 'observed_nonoverlap'
    assert summary['clock_status'] == 'unknown'
    assert summary['topology_status'] == 'prospective_intent_only'
    assert summary['observed_hosts'] == 3
    assert summary['full_preflight_verified'] is False
    assert summary['execution_authorized'] is False
    assert summary['mutation_authorized'] is False
    assert summary['remote_cessation_verified'] is False
    assert set(summary['independent_requirements']) >= {
        'dns_resolution',
        'network_path_policy',
        'privileged_identity',
        'current_os_capacity',
        'clock_reference',
    }
    wire = json.dumps(summary)
    assert '172.20.10' not in wire
    assert 'nameserver' not in wire
    assert 'observed_epoch_ms' not in wire


@pytest.mark.parametrize(
    'change',
    [
        lambda c: replace(c, connection_id=3),
        lambda c: replace(c, host_registry_fingerprint='f' * 64),
        lambda c: replace(c, host_access_fingerprint='f' * 64),
        lambda c: replace(c, inventory_store_binding='f' * 64),
        lambda c: replace(c, target_authority_ref='f' * 64),
        lambda c: replace(c, pod_cidr='10.244.0.0/16'),
        lambda c: replace(c, members=(replace(c.members[0], address='172.20.10.99'), *c.members[1:])),
    ],
)
def test_context_drift_refused_even_with_original_valid_signature(context_fixture, change):
    context, *_ = context_fixture
    with pytest.raises(AutomationPilotDenied):
        _qualify(context_fixture, context=change(context))


def test_context_rejects_invalid_or_overlapping_network_intent():
    context = _context()
    for change in (
        {'pod_cidr': context.service_cidr},
        {'pod_cidr': '172.20.10.0/24'},
        {'members': (context.members[0], context.members[0], context.members[2])},
    ):
        with pytest.raises(AutomationPilotDenied):
            replace(context, **change).fingerprint(_TARGETS)
