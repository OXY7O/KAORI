"""Combined source and purpose-specific signed same-attempt result fixtures."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_stream_4800 import _combined, _feed
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS, _envelope
from test_remote_technical_signed_handoff_4800 import _binding as _old_binding

from app.infrastructure_automation.remote_combined_technical_result import (
    CombinedTechnicalResultBinding,
    build_combined_technical_handoff,
    verify_combined_technical_handoff,
)
from app.infrastructure_automation.remote_combined_technical_source import combined_technical_source_fingerprint
from app.infrastructure_automation.source import AutomationPilotDenied


def _binding():
    old = _old_binding()
    return CombinedTechnicalResultBinding(
        old.job_public_id,
        old.actor_id,
        old.connection_id,
        old.attempt_nonce,
        combined_technical_source_fingerprint(),
        old.worker_review_fingerprint,
        old.target_review_fingerprint,
        old.runtime_evidence_fingerprint,
        old.attempt_authority_fingerprint,
        old.host_registry_fingerprint,
        old.host_access_fingerprint,
        old.inventory_store_binding,
        old.ee_digest,
        old.targets_fingerprint,
    )


@pytest.fixture
def signed():
    root, child = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    binding = _binding()
    receipt = {
        'schema': 'kaori.automation.combined_technical_result_key.v1',
        'purpose': 'combined_technical_observation_result',
        'state': 'active',
        'binding': binding.statement(),
        'public_key': child.public_key().public_bytes_raw().hex(),
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
    }
    review = _feed(_combined()).finish(status='successful', rc=0)
    wire = build_combined_technical_handoff(
        review,
        binding=binding,
        targets=_TARGETS,
        sign=child.sign,
        verification_key=child.public_key(),
        issued_at=_NOW + timedelta(seconds=1),
        expires_at=_END,
    )
    return binding, root, child, receipt, wire


def _verify(signed, **overrides):
    binding, root, _child, receipt, wire = signed
    params = {
        'binding': binding,
        'targets': _TARGETS,
        'root_key': root.public_key(),
        'receipt_wire': _envelope(receipt, root),
        'not_before': _NOW,
        'not_after': _END,
        'now': _NOW + timedelta(seconds=2),
    }
    params.update(overrides)
    return verify_combined_technical_handoff(params.pop('wire', wire), **params)


def test_exact_combined_scope_validates_signed_facts_and_observations(signed):
    result = _verify(signed)
    assert len(result.review.hosts) == 3
    assert all(h.facts.asset_id == h.technical.asset_id for h in result.review.hosts)
    assert result.review.hosts[0].facts.memory_mib == 8192
    assert result.full_preflight_verified is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert '172.20.10' not in repr(result)
    assert signed[0].statement()['source_revision'] == '2acdce2bafd68ea8a63e806fa21909251a412aa8'
    assert signed[0].statement()['operation'] == 'automation_kubespray_combined_technical_preflight'


@pytest.mark.parametrize(
    'field,value',
    [
        ('actor_id', 13),
        ('attempt_nonce', 'a' * 64),
        ('source_review_fingerprint', 'b' * 64),
        ('host_registry_fingerprint', 'c' * 64),
        ('target_review_fingerprint', 'd' * 64),
        ('attempt_authority_fingerprint', 'e' * 64),
    ],
)
def test_scope_drift_denied(signed, field, value):
    with pytest.raises(AutomationPilotDenied):
        _verify(signed, binding=replace(signed[0], **{field: value}))


@pytest.mark.parametrize(
    'change',
    [
        {'schema': 'kaori.automation.technical_result_key.v1'},
        {'purpose': 'technical_observation_result'},
        {'state': 'revoked'},
        {'expires_at': (_END + timedelta(seconds=1)).isoformat()},
    ],
)
def test_old_purpose_and_expired_or_revoked_receipt_cannot_transfer(signed, change):
    with pytest.raises(AutomationPilotDenied):
        _verify(signed, receipt_wire=_envelope(signed[3] | change, signed[1]))


@pytest.mark.parametrize(
    'change',
    [
        lambda p: p.update(schema='kaori.automation.technical_observation_handoff.v1'),
        lambda p: p['observations'].update(full_preflight_verified=True),
        lambda p: p['observations']['hosts'][0]['facts'].update(capacity_sufficient=True, memory_mib=1),
        lambda p: p['observations']['hosts'][0]['facts'].update(effective_user_id=0),
        lambda p: p['observations']['hosts'][0]['technical'].update(role='worker'),
        lambda p: p['observations']['hosts'][0]['facts'].pop('root_disk_gib'),
        lambda p: p['observations']['hosts'][0].update(raw_stdout='secret'),
        lambda p: p['observations']['hosts'].reverse(),
    ],
)
def test_even_resigned_malformed_or_mixed_host_result_is_denied(signed, change):
    payload = json.loads(signed[-1])['payload']
    change(payload)
    with pytest.raises(AutomationPilotDenied):
        _verify(signed, wire=_envelope(payload, signed[2]))


def test_prior_binding_and_expired_attempt_are_rejected(signed):
    with pytest.raises(AutomationPilotDenied):
        _verify(signed, binding=_old_binding())
    with pytest.raises(AutomationPilotDenied):
        _verify(signed, now=_END)
