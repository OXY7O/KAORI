"""Post-replacement consistency against synthetic canonical rows, no grants activated."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import remote_credential_readback as service
from app.infrastructure_automation.remote_credential_transition import RemoteCredentialTransitionReview
from tests.integrations.test_remote_credential_transition_5562 import _member, pair, transition  # noqa: F401


@pytest.fixture
def replaced(request, monkeypatch):
    prior = request.getfixturevalue('pair')
    member = _member(prior)
    assert member is not None
    now = prior.now
    local, remote = prior.revisions['local'], prior.revisions['remote']
    local.approved_by_user_id = 10
    local.approved_at = now - timedelta(seconds=20)
    local.credential_evidence_ref = 'c' * 64
    remote.change_reason = 'operational_access'
    old = {('local', 2): local, ('remote', 1): remote}
    prior.policies[0].current_revision = 3
    prior.policies[1].current_revision = 2
    prior.revisions['local'] = SimpleNamespace(
        revision_number=3,
        lifecycle_status='revoked',
        effective_from=local.effective_from,
        effective_until=local.effective_until,
        requested_by_user_id=9,
        approved_by_user_id=local.approved_by_user_id,
        approved_at=local.approved_at,
        change_reason='revocation',
        credential_evidence_ref=None,
    )
    prior.revisions['remote'] = SimpleNamespace(
        revision_number=2,
        lifecycle_status='active',
        effective_from=remote.effective_from,
        effective_until=remote.effective_until,
        requested_by_user_id=remote.requested_by_user_id,
        approved_by_user_id=9,
        approved_at=now,
        change_reason=remote.change_reason,
        credential_evidence_ref=local.credential_evidence_ref,
    )
    proof = SimpleNamespace(
        evidence_ref=local.credential_evidence_ref,
        issued_at=now - timedelta(minutes=1),
        expires_at=remote.effective_until,
    )
    trust = SimpleNamespace(
        evidence_ref='d' * 64, target=SimpleNamespace(revision_number=4), expires_at=remote.effective_until
    )
    state = SimpleNamespace(pair=prior, member=member, proof=proof, trust=trust, old=old, permitted=True)
    monkeypatch.setattr(
        service,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                execute=lambda statement: SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: prior.policies)),
                get=lambda model, identity, **kwargs: prior.targets.get(identity),
            )
        ),
    )
    monkeypatch.setattr(
        service,
        'locked_credential_policy_history',
        lambda **kwargs: [(p, prior.revisions.get(p.id)) for p in prior.policies],
    )

    def locked_rows(local_id, remote_id, local_revision, remote_revision):
        rows = (
            prior.targets.get(local_id),
            prior.targets.get(remote_id),
            old.get((local_id, local_revision)),
            old.get((remote_id, remote_revision)),
        )
        return rows if all(row is not None for row in rows) else None

    monkeypatch.setattr(service, '_locked_replacement_rows', locked_rows)
    monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: state.permitted)
    monkeypatch.setattr(service, 'resolve_source_only_credential_evidence', lambda *args, **kwargs: state.proof)
    monkeypatch.setattr(service, 'review_source_only_console_trust', lambda *args, **kwargs: state.trust)
    return state


def _read(state):
    return service._review_replaced_member(
        member=state.member, actor_id=7, checker_id=9, connection_id=31, now=state.pair.now
    )


def test_exact_replacement_readback(replaced):
    result = _read(replaced)
    assert result is not None
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert result.expires_at == replaced.member.expires_at
    assert replaced.pair.revisions['local'].lifecycle_status == 'revoked'
    assert replaced.pair.revisions['remote'].lifecycle_status == 'active'


@pytest.mark.parametrize(
    'policy,field,value',
    [
        ('local', 'lifecycle_status', 'active'),
        ('local', 'change_reason', 'operational_access'),
        ('local', 'requested_by_user_id', 8),
        ('remote', 'lifecycle_status', 'revoked'),
        ('remote', 'revision_number', 3),
        ('remote', 'approved_by_user_id', 7),
        ('remote', 'requested_by_user_id', 10),
        ('remote', 'credential_evidence_ref', 'f' * 64),
    ],
)
def test_wrong_revision_denied(replaced, policy, field, value):
    setattr(replaced.pair.revisions[policy], field, value)
    assert _read(replaced) is None


@pytest.mark.parametrize('field', ['proof', 'trust'])
def test_missing_independent_evidence_denied(replaced, field):
    setattr(replaced, field, None)
    assert _read(replaced) is None


def test_predecessor_missing_denied(replaced):
    del replaced.old[('remote', 1)]
    assert _read(replaced) is None


def test_remote_scope_drift_denied(replaced):
    replaced.pair.targets['remote'].secret_version += 1
    assert _read(replaced) is None


def test_requester_permission_lost_denied(replaced):
    replaced.permitted = False
    assert _read(replaced) is None


def test_overlapping_future_active_denied(replaced):
    now = replaced.pair.now
    replaced.pair.policies.append(SimpleNamespace(id='other', current_revision=1))
    replaced.pair.revisions['other'] = SimpleNamespace(
        revision_number=1,
        lifecycle_status='active',
        effective_from=now + timedelta(seconds=1),
        effective_until=now + timedelta(minutes=1),
    )
    assert _read(replaced) is None


@pytest.fixture
def batch(request, monkeypatch):
    prior = request.getfixturevalue('transition')
    members = tuple(prior.members.values())
    expiry = prior.preparation.expires_at
    review = RemoteCredentialTransitionReview('a' * 64, 'b' * 64, members, expiry)
    state = SimpleNamespace(review=review, failed=None, permitted=True)
    session = SimpleNamespace(
        in_transaction=lambda: True,
        new=set(),
        dirty=set(),
        deleted=set(),
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name='postgresql')),
        execute=lambda statement: SimpleNamespace(scalar_one=lambda: 'read committed'),
    )
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=lambda: session))
    monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: state.permitted)
    monkeypatch.setattr(
        service,
        '_review_replaced_member',
        lambda **kwargs: (
            None
            if kwargs['member'].assignment_id == state.failed
            else service._ReplacementReadback(kwargs['member'].fingerprint, expiry)
        ),
    )
    return state


def _batch(state):
    return service._review_replacement_readback(review=state.review, actor_id=7, checker_id=9, connection_id=31)


def test_complete_readback_is_not_admission(batch):
    result = _batch(batch)
    assert result is not None
    assert result.fingerprint != batch.review.fingerprint
    assert result.execution_authorized is False


def test_one_failed_member_denies_all(batch):
    batch.failed = batch.review.members[-1].assignment_id
    assert _batch(batch) is None


def test_duplicate_member_denied(batch):
    first, second, third = batch.review.members
    batch.review = replace(
        batch.review, members=(first, replace(second, remote_policy_id=first.remote_policy_id), third)
    )
    assert _batch(batch) is None


def test_current_permission_loss_denied(batch):
    batch.permitted = False
    assert _batch(batch) is None
