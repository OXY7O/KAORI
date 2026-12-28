"""Remote draft proof is distinct from local grant and never active."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import (
    credential_evidence,
    credential_grants,
    credential_scope_target,
    remote_access_evidence,
)


@pytest.mark.parametrize('remote', [False, True])
def test_provider_proof_resolver_preserves_operation_separation(monkeypatch, remote):
    calls = []
    policy, target = object(), object()
    monkeypatch.setattr(credential_evidence, 'exact_credential_target_current', lambda *args, **kwargs: not remote)
    monkeypatch.setattr(credential_evidence, 'exact_remote_credential_draft_current', lambda *args, **kwargs: remote)
    monkeypatch.setattr(
        credential_evidence,
        '_resolve_qualified_credential_evidence',
        lambda *args, **kwargs: calls.append('proof') or 'proof',
    )
    now = datetime.now(UTC)
    assert credential_evidence.resolve_current_credential_evidence(policy, target, now=now) == (
        None if remote else 'proof'
    )
    assert credential_evidence.resolve_remote_draft_credential_evidence(policy, target, now=now) == (
        'proof' if remote else None
    )
    assert calls == ['proof']


@pytest.mark.parametrize(
    'failure', [None, 'active', 'duplicate', 'expired', 'revoked', 'approved', 'proof', 'revision']
)
def test_remote_draft_qualifies_latest_exact_draft_only(monkeypatch, failure):
    now = datetime.now(UTC)
    policy = SimpleNamespace(id='draft', current_revision=1)
    revision = SimpleNamespace(
        revision_number=1,
        lifecycle_status='draft',
        effective_from=now - timedelta(minutes=1),
        effective_until=now + timedelta(minutes=5),
        requested_by_user_id=8,
        approved_by_user_id=None,
        approved_at=None,
        credential_evidence_ref=None,
    )
    evidence = SimpleNamespace(issued_at=now - timedelta(minutes=2), expires_at=now + timedelta(minutes=10))
    policies = [policy]
    if failure == 'duplicate':
        policies.append(SimpleNamespace(id='other', current_revision=1))
    elif failure in ('active', 'revoked'):
        revision.lifecycle_status = failure
    elif failure == 'expired':
        revision.effective_until = now
    elif failure == 'approved':
        revision.approved_by_user_id = 9
    elif failure == 'revision':
        revision.revision_number = 2
    monkeypatch.setattr(credential_grants, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(credential_grants, 'lock_explicit_permissions', lambda *args: True)
    monkeypatch.setattr(
        credential_grants, 'locked_credential_policy_history', lambda **kwargs: [(p, revision) for p in policies]
    )
    monkeypatch.setattr(
        credential_grants,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                execute=lambda statement: SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: policies)),
                get=lambda *args, **kwargs: object(),
            )
        ),
    )
    monkeypatch.setattr(
        credential_grants,
        'resolve_remote_draft_credential_evidence',
        lambda *args, **kwargs: None if failure == 'proof' else evidence,
    )
    result = credential_grants.review_remote_credential_draft(
        actor_user_id=7, connection_id=31, assignment_id=1, now=now
    )
    if failure is None:
        assert result is not None and result.policy_id == 'draft'
        assert result.execution_authorized is False
    else:
        assert result is None


@pytest.mark.parametrize('failure', [None, 'missing_draft', 'wrong_proof', 'same_policy', 'missing_trust'])
def test_remote_access_requires_distinct_draft_and_matching_proof(monkeypatch, failure):
    now = datetime.now(UTC)
    evidence = SimpleNamespace(evidence_ref='a' * 64, expires_at=now + timedelta(minutes=10))
    grant = SimpleNamespace(policy_id='local', revision=2, evidence=evidence, expires_at=now + timedelta(minutes=9))
    draft = SimpleNamespace(
        policy_id='draft',
        revision=1,
        evidence=evidence,
        expires_at=now + timedelta(minutes=4),
        execution_authorized=False,
    )
    if failure == 'wrong_proof':
        draft.evidence = object()
    elif failure == 'same_policy':
        draft.policy_id = grant.policy_id
    policy = SimpleNamespace(current_revision=2)
    target = SimpleNamespace(
        ansible_connection_id=31, assignment_id=1, host_revision='b' * 64, reference_fingerprint='c' * 64
    )
    trust = SimpleNamespace(
        expires_at=now + timedelta(minutes=8),
        target=SimpleNamespace(revision_number=1),
        evidence_ref='d' * 64,
    )
    monkeypatch.setattr(remote_access_evidence, 'review_current_credential_grant', lambda **kwargs: grant)
    monkeypatch.setattr(
        remote_access_evidence,
        'review_remote_credential_draft',
        lambda **kwargs: None if failure == 'missing_draft' else draft,
    )
    monkeypatch.setattr(
        remote_access_evidence,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                get=lambda model, *args, **kwargs: (
                    policy if model is remote_access_evidence.ScopeAccessPolicy else target
                ),
            )
        ),
    )
    monkeypatch.setattr(
        remote_access_evidence,
        'review_current_console_trust',
        lambda *args, **kwargs: None if failure == 'missing_trust' else trust,
    )
    result = remote_access_evidence.review_remote_access_evidence(
        actor_user_id=7, connection_id=31, assignment_id=1, now=now
    )
    if failure is None:
        assert result is not None and result.expires_at == draft.expires_at
        assert result.execution_authorized is False
        draft.revision = 2
        changed = remote_access_evidence.review_remote_access_evidence(
            actor_user_id=7, connection_id=31, assignment_id=1, now=now
        )
        assert changed is not None and changed.fingerprint != result.fingerprint
    else:
        assert result is None


@pytest.mark.parametrize('remote', [False, True])
def test_source_only_draft_resolver_is_explicit_and_operation_specific(monkeypatch, remote):
    service = credential_scope_target
    policy = object()
    target = SimpleNamespace(
        source_revision=service.REMOTE_CANDIDATE_SHA if remote else service.SOURCE_CANDIDATE_SHA,
        operation_key=service.REMOTE_PLAYBOOK if remote else service.READ_ONLY_FACTS_OPERATION,
    )
    calls = []
    monkeypatch.setattr(service, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(service, '_exact_reference_current', lambda *args, **kwargs: calls.append(kwargs) or True)
    now = datetime.now(UTC)
    assert service.exact_source_only_credential_draft_current(policy, target, now=now, remote_candidate=remote)
    assert calls == [{'now': now, 'source_only_draft': True}]
    assert not service.exact_source_only_credential_draft_current(policy, target, now=now, remote_candidate=not remote)
    monkeypatch.setattr(service, 'local_security_review_enabled', lambda: False)
    assert not service.exact_source_only_credential_draft_current(policy, target, now=now, remote_candidate=remote)
    assert len(calls) == 1
    reader = service.exact_remote_credential_draft_current if remote else service.exact_credential_target_current
    assert reader(policy, target, now=now)
    assert calls[-1] == {'now': now}


@pytest.mark.parametrize('remote', [False, True])
def test_source_only_draft_writer_requires_security_transaction_before_actor_lookup(monkeypatch, remote):
    calls = []

    def reject_transaction():
        calls.append('gate')
        raise credential_grants.ScopedGrantRejected('gate denied')

    monkeypatch.setattr(credential_grants, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(credential_grants, 'begin_security_review_transaction', reject_transaction)
    monkeypatch.setattr(credential_grants, 'require_scope_grant_administrator', lambda actor: calls.append('actor'))
    monkeypatch.setattr(
        credential_grants, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: calls.append('rollback')))
    )
    writer = (
        credential_grants.request_remote_credential_grant_draft
        if remote
        else credential_grants.request_automation_credential_grant
    )
    with pytest.raises(credential_grants.ScopedGrantRejected, match='gate denied'):
        writer(
            actor_user_id=1,
            principal_user_id=2,
            intent=object(),
            validity=object(),
            reason_code='operational_access',
            allow_source_only_preparation=True,
        )
    assert calls == ['gate', 'rollback']


@pytest.mark.parametrize('remote', [False, True])
def test_source_only_proof_reader_preserves_explicit_selector(monkeypatch, remote):
    calls = []
    monkeypatch.setattr(
        credential_evidence,
        'exact_source_only_credential_draft_current',
        lambda *args, **kwargs: kwargs['remote_candidate'] is remote,
    )
    monkeypatch.setattr(
        credential_evidence,
        '_resolve_qualified_credential_evidence',
        lambda *args, **kwargs: calls.append(1) or 'proof',
    )
    now = datetime.now(UTC)
    assert (
        credential_evidence.resolve_source_only_credential_evidence(
            object(), object(), now=now, remote_candidate=remote
        )
        == 'proof'
    )
    assert (
        credential_evidence.resolve_source_only_credential_evidence(
            object(), object(), now=now, remote_candidate=not remote
        )
        is None
    )
    assert calls == [1]


@pytest.mark.parametrize('source_only', [False, True])
@pytest.mark.parametrize('history', ['expired', 'boundary', 'overlap', 'current', 'future', 'naive', 'pointer_drift'])
def test_preparation_distinguishes_expired_remote_history_from_live_authority(monkeypatch, source_only, history):
    now = datetime.now(UTC)
    policy = SimpleNamespace(id='fresh-draft', current_revision=1)
    revision = SimpleNamespace(
        revision_number=1,
        lifecycle_status='draft',
        effective_from=now - timedelta(minutes=1),
        effective_until=now + timedelta(minutes=5),
        requested_by_user_id=8,
        approved_by_user_id=None,
        approved_at=None,
        credential_evidence_ref=None,
    )
    historical_policy = SimpleNamespace(id='historical-remote', current_revision=2)
    old = SimpleNamespace(
        revision_number=2,
        lifecycle_status='active',
        effective_from=now - timedelta(minutes=60),
        effective_until=now - timedelta(minutes=2),
    )
    if history == 'boundary':
        old.effective_until = now
        revision.effective_from = now
    elif history == 'overlap':
        old.effective_until = now - timedelta(seconds=1)
    elif history == 'current':
        old.effective_until = now + timedelta(seconds=1)
    elif history == 'future':
        old.effective_from = now + timedelta(minutes=1)
        old.effective_until = now + timedelta(minutes=2)
    elif history == 'naive':
        old.effective_until = old.effective_until.replace(tzinfo=None)
    elif history == 'pointer_drift':
        old.revision_number = 1
    evidence = SimpleNamespace(issued_at=now - timedelta(minutes=2), expires_at=now + timedelta(minutes=10))
    monkeypatch.setattr(credential_grants, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(credential_grants, 'lock_explicit_permissions', lambda *args: True)
    monkeypatch.setattr(
        credential_grants,
        'locked_credential_policy_history',
        lambda **kwargs: [(historical_policy, old), (policy, revision)],
    )
    monkeypatch.setattr(credential_grants, 'db', SimpleNamespace(session=SimpleNamespace(get=lambda *a, **k: object())))
    calls = []
    monkeypatch.setattr(
        credential_grants,
        'resolve_remote_draft_credential_evidence',
        lambda *a, **k: calls.append('normal') or evidence,
    )
    monkeypatch.setattr(
        credential_grants,
        'resolve_source_only_credential_evidence',
        lambda *a, **k: calls.append(k['remote_candidate']) or evidence,
    )
    reader = (
        credential_grants.review_source_only_remote_credential_draft
        if source_only
        else credential_grants.review_remote_credential_draft
    )
    result = reader(actor_user_id=7, connection_id=31, assignment_id=1, now=now)
    if source_only and history in ('expired', 'boundary'):
        assert result is not None and result.policy_id == 'fresh-draft'
        assert result.execution_authorized is False
        assert calls == [True]
    else:
        assert result is None
        assert not calls
    assert old.lifecycle_status == 'active'
    assert policy.current_revision == 1
