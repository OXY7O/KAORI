"""Offline exact reference correlation; no provider transport or access permit."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Obj

import pytest

from app.infrastructure_automation import remote_access_evidence as subject

NOW = datetime(2026, 12, 15, tzinfo=UTC)
REFERENCE = 'a' * 64


@pytest.mark.parametrize('locked_reference, accepted', [(REFERENCE, True), ('b' * 64, False), (None, False)])
def test_plan_access_requires_the_same_locked_credential_reference(monkeypatch, locked_reference, accepted):
    end = NOW + timedelta(minutes=5)
    evidence = Obj(evidence_ref='synthetic-evidence', expires_at=end)
    grant = Obj(policy_id=1, revision=3, evidence=evidence, expires_at=end)
    draft = Obj(policy_id=2, revision=4, evidence=evidence, expires_at=end, execution_authorized=False)
    target = Obj(
        ansible_connection_id=7, assignment_id=9, host_revision='c' * 64, reference_fingerprint=locked_reference
    )
    policy = Obj(current_revision=grant.revision)
    trust = Obj(target=Obj(revision_number=5), evidence_ref='synthetic-trust', expires_at=end)
    trust_reads = []
    calls = []

    def locked_get(model, policy_id, *, populate_existing, with_for_update):
        assert policy_id == grant.policy_id and populate_existing and with_for_update
        calls.append(model)
        return policy if model is subject.ScopeAccessPolicy else target

    monkeypatch.setattr(subject, 'db', Obj(session=Obj(get=locked_get)))
    monkeypatch.setattr(subject, 'review_current_credential_grant', lambda **kwargs: grant)
    monkeypatch.setattr(subject, 'review_remote_credential_draft', lambda **kwargs: draft)
    monkeypatch.setattr(
        subject, 'review_current_console_trust', lambda *args, **kwargs: trust_reads.append(True) or trust
    )

    readback = subject._review_plan_bound_host_access(
        actor_user_id=12, connection_id=7, assignment_id=9, expected_reference_fingerprint=REFERENCE, now=NOW
    )
    assert calls == [subject.ScopeAccessPolicy, subject.AutomationCredentialScopeTarget]
    assert len(trust_reads) == int(accepted)
    if accepted:
        assert readback is not None and readback.execution_authorized is False
        assert readback.expires_at == end
    else:
        assert readback is None
