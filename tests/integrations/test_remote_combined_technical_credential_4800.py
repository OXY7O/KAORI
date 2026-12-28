"""Distinct v4 credential draft and locked evidence; no material or activation."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from flask import current_app
from test_host_access_binding_persistence_5162 import _credential_request
from test_host_access_binding_persistence_5162 import binding_store as binding_store

from app.access import scoped_grants
from app.extensions.db import db
from app.infrastructure_automation import credential_evidence, credential_grants, credential_scope_target
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK
from app.models.integration import IntegrationInstance
from app.models.scope_access import AutomationCredentialScopeTarget


def test_combined_draft_persists_as_distinct_disabled_source_not_facts(binding_store, monkeypatch):
    actor, checker, intent, validity = _credential_request(binding_store)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
    # This fixture is SQLite; the source-only PG gate remains separately tested.
    monkeypatch.setattr(credential_grants, 'begin_security_review_transaction', lambda: None)
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    db.session.commit()
    db.session.remove()
    kwargs = dict(
        actor_user_id=checker,
        principal_user_id=actor,
        intent=intent,
        validity=validity,
        reason_code='operational_access',
    )
    old = credential_grants.request_remote_credential_grant_draft(**kwargs, allow_source_only_preparation=True)
    new = credential_grants.request_combined_remote_credential_grant_draft(**kwargs)
    target = db.session.get(AutomationCredentialScopeTarget, new.id)
    assert (
        target is not None
        and target.source_revision == TECHNICAL_CANDIDATE_SHA
        and target.operation_key == TECHNICAL_PLAYBOOK
    )
    assert new.id != old.id and new.revisions[0].lifecycle_status == 'draft'
    assert new.revisions[0].approved_by_user_id is None
    now = datetime.now(UTC)
    assert credential_scope_target.exact_combined_remote_draft_current(new, target, now=now)
    assert not credential_scope_target.exact_source_only_credential_draft_current(
        new, target, now=now, remote_candidate=True
    )
    assert not credential_scope_target.exact_credential_target_current(new, target, now=now)
    assert credential_evidence.resolve_current_credential_evidence(new, target, now=now) is None
    db.session.remove()
    with pytest.raises(scoped_grants.ScopedGrantRejected, match='overlapping'):
        credential_grants.request_combined_remote_credential_grant_draft(**kwargs)
    assert db.session.get(IntegrationInstance, intent.connection_id).enabled is False


def test_combined_draft_reader_uses_only_new_operation_cohort(monkeypatch):
    now = datetime.now(UTC)
    policy = SimpleNamespace(id='combined', current_revision=1)
    revision = SimpleNamespace(
        revision_number=1,
        lifecycle_status='draft',
        effective_from=now - timedelta(minutes=1),
        effective_until=now + timedelta(minutes=1),
        requested_by_user_id=8,
        approved_by_user_id=None,
        approved_at=None,
        credential_evidence_ref=None,
    )
    proof = SimpleNamespace(issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(minutes=2))
    monkeypatch.setattr(credential_grants, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(credential_grants, 'lock_explicit_permissions', lambda *args: True)

    def cohort(**args):
        assert args.get('combined_remote_only') is True
        assert args.get('remote_only') is False
        return [(policy, revision)]

    monkeypatch.setattr(credential_grants, 'locked_credential_policy_history', cohort)
    monkeypatch.setattr(
        credential_grants, 'db', SimpleNamespace(session=SimpleNamespace(get=lambda *args, **kwargs: object()))
    )
    monkeypatch.setattr(
        credential_grants, 'resolve_combined_remote_draft_credential_evidence', lambda *args, **kwargs: proof
    )
    result = credential_grants.review_combined_source_only_remote_credential_draft(
        actor_user_id=7, connection_id=31, assignment_id=1, now=now
    )
    assert result is not None and result.policy_id == 'combined' and result.execution_authorized is False
    revision.lifecycle_status = 'active'
    assert (
        credential_grants.review_combined_source_only_remote_credential_draft(
            actor_user_id=7, connection_id=31, assignment_id=1, now=now
        )
        is None
    )
