"""Distinct v4 credential draft and locked evidence; no material or activation."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from flask import current_app
from test_host_access_binding_persistence_5162 import _credential_request
from test_host_access_binding_persistence_5162 import activation_store as activation_store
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


@pytest.mark.parametrize('store_name', ['binding_store', 'activation_store'])
def test_combined_batch_stages_exact_six_and_rolls_back_on_failure(request, store_name, monkeypatch):
    binding_store = request.getfixturevalue(store_name)
    from test_host_access_binding_persistence_5162 import _record_pilot

    from app.infrastructure_automation.pilot_access_progress import (
        combined_batch_guard,
        committed_pilot_access_progress,
    )
    from app.models.notification import Notification
    from app.models.rbac import Permission, RolePermission
    from app.models.scope_access import ScopeAccessPolicy
    from app.models.user import User

    actor, _, original = binding_store
    connection, _ = _record_pilot(binding_store)
    role = db.session.get(User, actor).role_record
    for key in ('secrets_pki.use_automation_credential', 'jobs.execute', 'roles.manage', 'users.manage'):
        permission = Permission(key=key, module=key.split('.')[0], action=key.split('.')[1])
        db.session.add(permission)
        db.session.flush()
        db.session.add(RolePermission(role_id=role.id, permission_id=permission.id))
    db.session.commit()
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
    if store_name == 'binding_store':
        monkeypatch.setattr(credential_grants, 'begin_security_review_transaction', lambda: None)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    db.session.commit()
    progress = committed_pilot_access_progress(connection, actor_id=actor, can_request_drafts=True)
    guard = combined_batch_guard(progress)
    assert guard is not None
    connection_id = original.connection_id
    db.session.rollback()
    now = datetime.now(UTC)
    validity = scoped_grants.ScopeGrantValidity(now, now + timedelta(minutes=15))
    kwargs = dict(actor_user_id=actor, connection_id=connection_id, expected_guard=guard, validity=validity)
    original_stage = credential_grants.stage_scope_grant_transition
    calls = 0

    def fail_last(**values):
        nonlocal calls
        calls += 1
        original_stage(**values)
        if calls == 6:
            raise RuntimeError('injected audit failure')

    monkeypatch.setattr(credential_grants, 'stage_scope_grant_transition', fail_last)
    with pytest.raises(RuntimeError, match='injected'):
        credential_grants.request_combined_credential_batch(**kwargs)
    assert AutomationCredentialScopeTarget.query.count() == 0
    assert Notification.query.filter_by(event_type='access_scope_grant_requested').count() == 0
    db.session.rollback()
    monkeypatch.setattr(credential_grants, 'stage_scope_grant_transition', original_stage)
    assert credential_grants.request_combined_credential_batch(**kwargs) == 6
    targets = AutomationCredentialScopeTarget.query.all()
    assert len(targets) == 6
    assert sum(target.operation_key == TECHNICAL_PLAYBOOK for target in targets) == 3
    assert {db.session.get(ScopeAccessPolicy, t.policy_id).revisions[0].lifecycle_status for t in targets} == {'draft'}
    assert Notification.query.filter_by(event_type='access_scope_grant_requested').count() == 6
    assert db.session.get(IntegrationInstance, connection_id).enabled is False
    db.session.rollback()
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        credential_grants.request_combined_credential_batch(**kwargs)
    assert AutomationCredentialScopeTarget.query.count() == 6


def test_combined_batch_route_rejects_bad_form_and_unavailable_scope(monkeypatch, binding_store):
    from inspect import unwrap

    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import host_routes

    actor, _, _ = binding_store
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(host_routes, 'current_user', SimpleNamespace(id=actor))
    monkeypatch.setattr(host_routes, 'url_for', lambda *args, **kwargs: '/plans')
    calls = []
    monkeypatch.setattr(host_routes, 'request_combined_credential_batch', lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **kwargs: None)
    handler = unwrap(host_routes.combined_credential_batch)
    for data in ({'guard': 'not-digest'}, {'guard': 'a' * 64, 'validity_minutes': '120'}):
        with current_app.test_request_context('/batch', method='POST', data=data):
            with pytest.raises(HTTPException) as denied:
                handler(1)
            assert denied.value.code == 400
    assert not calls
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', True)
    with current_app.test_request_context('/batch', method='POST', data={'guard': 'a' * 64}):
        with pytest.raises(HTTPException) as denied:
            handler(1)
        assert denied.value.code == 400
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', False)
    with current_app.test_request_context('/batch', method='POST', data={'guard': 'a' * 64, 'validity_minutes': '15'}):
        assert handler(1).status_code == 302
    assert len(calls) == 1
    assert calls[0]['actor_user_id'] == actor
    assert calls[0]['expected_guard'] == 'a' * 64
