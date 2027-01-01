"""A provider policy review must precede a native policy signature."""

import json
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_dns_policy as policy
from app.infrastructure_automation.remote_technical_context import TechnicalDnsRequirement
from app.infrastructure_automation.source import AutomationPilotDenied


def requirements():
    return tuple(TechnicalDnsRequirement(t.asset_id, 'fixture.example.invalid', '192.0.2.10') for t in _TARGETS)


def ports(**changes):
    context = _context()
    result = dict(
        read_context=lambda: (context, _TARGETS, _END),
        read_provider_policy=lambda: ('b' * 64, requirements()),
        issued_at=_NOW,
        expires_at=_END,
        clock=lambda: _NOW + timedelta(seconds=1),
    )
    return {**result, **changes}


def test_exact_dns_policy_review_produces_existing_wire_only_after_current_approval():
    current = ports()
    review = policy.prepare_combined_dns_policy_review(**current)
    assert review.fingerprint == sha256(review.statement).hexdigest()
    assert review.execution_authorized is False and review.mutation_authorized is False
    assert review == policy.prepare_combined_dns_policy_review(**current)
    actual = policy.read_approved_combined_dns_policy_statement(
        review, read_approval=lambda: review.fingerprint, **current
    )
    assert actual == review.statement
    key = Ed25519PrivateKey.generate()
    wire = canonical_statement({'payload': json.loads(actual), 'signature': key.sign(actual).hex()})
    qualified = policy.qualify_combined_dns_policy(
        wire,
        root_public_key=key.public_key().public_bytes_raw(),
        expected_fingerprint=sha256(wire).hexdigest(),
        base_context=_context(),
        targets=_TARGETS,
        scope_expires_at=_END,
        now=current['clock'](),
    )
    assert qualified.context.dns_requirements == tuple(sorted(requirements(), key=lambda r: (r.asset_id, r.name)))


@pytest.mark.parametrize('kind', ('absent', 'missing_asset', 'loopback', 'foreign_asset', 'expired', 'wrong_ref'))
def test_dns_policy_review_refuses_unqualified_or_missing_independent_policy(kind):
    req = requirements()
    changes = {
        'absent': dict(read_provider_policy=lambda: None),
        'missing_asset': dict(read_provider_policy=lambda: ('b' * 64, req[:2])),
        'loopback': dict(
            read_provider_policy=lambda: ('b' * 64, (replace(req[0], expected_ipv4='127.0.0.1'), *req[1:]))
        ),
        'foreign_asset': dict(read_provider_policy=lambda: ('b' * 64, (replace(req[0], asset_id='foreign'), *req[1:]))),
        'expired': dict(clock=lambda: _END),
        'wrong_ref': dict(read_provider_policy=lambda: ('unqualified', req)),
    }[kind]
    with pytest.raises(AutomationPilotDenied):
        policy.prepare_combined_dns_policy_review(**ports(**changes))


@pytest.mark.parametrize('change', ('policy', 'context', 'approval', 'withdrawn'))
def test_dns_policy_review_readback_never_reuses_changed_decision(change):
    current = ports()
    review = policy.prepare_combined_dns_policy_review(**current)
    approved = iter((review.fingerprint, None)) if change == 'withdrawn' else None
    if change == 'policy':
        current['read_provider_policy'] = lambda: ('d' * 64, requirements())
    if change == 'context':
        current['read_context'] = lambda: (replace(_context(), host_access_fingerprint='e' * 64), _TARGETS, _END)

    def approval():
        return next(approved) if approved is not None else ('0' * 64 if change == 'approval' else review.fingerprint)

    with pytest.raises(AutomationPilotDenied):
        policy.read_approved_combined_dns_policy_statement(review, read_approval=approval, **current)


@pytest.mark.parametrize('last_read', (2, 3))
def test_dns_policy_review_refuses_approval_read_that_crosses_expiry(last_read):
    now = [_NOW + timedelta(seconds=1)]
    current = ports(clock=lambda: now[0])
    review = policy.prepare_combined_dns_policy_review(**current)
    calls = []

    def approval():
        calls.append(True)
        if len(calls) == last_read:
            now[0] = _END
        return review.fingerprint

    with pytest.raises(AutomationPilotDenied):
        policy.read_approved_combined_dns_policy_statement(review, read_approval=approval, **current)


def test_dns_policy_review_refuses_changed_independent_readback():
    snapshots = iter((('b' * 64, requirements()), ('d' * 64, requirements())))
    with pytest.raises(AutomationPilotDenied):
        policy.prepare_combined_dns_policy_review(**ports(read_provider_policy=lambda: next(snapshots)))


def test_dns_policy_review_refuses_revocation_during_last_source_recheck():
    current = ports()
    review = policy.prepare_combined_dns_policy_review(**current)
    approved = [review.fingerprint]
    calls = []

    def source():
        calls.append(True)
        if len(calls) == 5:  # first read of third exact preparation
            approved[0] = None
        return 'b' * 64, requirements()

    current['read_provider_policy'] = source
    with pytest.raises(AutomationPilotDenied):
        policy.read_approved_combined_dns_policy_statement(review, read_approval=lambda: approved[0], **current)
