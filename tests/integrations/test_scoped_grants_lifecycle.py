"""#2724: scope grant transitions require independent approver and atomic audit."""

from asyncio import CancelledError
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from flask import Flask, current_app

from app.access import scope_policy, scoped_grants
from app.extensions.db import db
from app.models.identity import ExternalIdentityLink, IdentityProvider
from app.models.integration import IntegrationInstance
from app.models.notification import Notification
from app.models.openbao import OpenBaoInstance
from app.models.rbac import Permission, Role, RolePermission
from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.user import User
from app.models.vault import VaultInstance


@pytest.fixture
def scope_store():
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY='test-only',
        SQLALCHEMY_DATABASE_URI='sqlite://',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        INTEGRATION_CREDENTIAL_KEY=Fernet.generate_key().decode('ascii'),
    )
    db.init_app(app)
    tables = [
        Role.__table__,
        Permission.__table__,
        RolePermission.__table__,
        User.__table__,
        IdentityProvider.__table__,
        ExternalIdentityLink.__table__,
        IntegrationInstance.__table__,
        VaultInstance.__table__,
        OpenBaoInstance.__table__,
        ScopeAccessPolicy.__table__,
        ScopeAccessPolicyRevision.__table__,
        Notification.__table__,
    ]
    with app.app_context():
        db.Model.metadata.create_all(bind=db.engine, tables=tables)
        role = Role(name='scope_test_admin', display_name='Scope Test Administrator')
        viewer_role = Role(name='scope_test_viewer', display_name='Scope Test Viewer')
        permissions = [
            Permission(key='roles.manage', module='access', action='manage'),
            Permission(key='users.manage', module='access', action='manage'),
            Permission(key='secrets_pki.view', module='secrets_pki', action='view'),
            Permission(key='intelligence.view', module='intelligence', action='view'),
            Permission(key='intelligence.decisions.create', module='intelligence', action='decisions.create'),
        ]
        db.session.add_all([role, viewer_role, *permissions])
        db.session.flush()
        db.session.add_all(
            [
                RolePermission(role_id=role.id, permission_id=permissions[0].id),
                RolePermission(role_id=role.id, permission_id=permissions[1].id),
                RolePermission(role_id=viewer_role.id, permission_id=permissions[2].id),
                RolePermission(role_id=viewer_role.id, permission_id=permissions[3].id),
            ]
        )
        actors = [
            User(username='scope-requester', email='requester@test.invalid', role_id=role.id),
            User(username='scope-approver', email='approver@test.invalid', role_id=role.id),
            User(username='scope-viewer', email='viewer@test.invalid', role_id=viewer_role.id),
        ]
        db.session.add_all(actors)
        source = IntegrationInstance(
            integration_type='secrets_pki',
            provider_key='vault',
            adapter_key='vault_http_v1',
            name='Scope Test Vault',
            enabled=True,
            lifecycle_status='active',
            readiness_status='ready',
        )
        db.session.add(source)
        db.session.flush()
        db.session.add(
            VaultInstance(
                integration_instance_id=source.id,
                endpoint='https://vault.invalid',
                auth_mount='approle',
                role_id='test',
                secret_id='test-only',
                kv2_mounts=['kv'],
                verify_ssl=True,
            )
        )
        db.session.commit()
        try:
            yield {'requester': actors[0].id, 'approver': actors[1].id, 'viewer': actors[2].id, 'source': source.id}
        finally:
            db.session.remove()
            db.Model.metadata.drop_all(bind=db.engine, tables=list(reversed(tables)))


def _request(ids, *, mount='kv', namespace=''):
    now = datetime.now(UTC)
    return scoped_grants.request_scope_grant(
        actor_user_id=ids['requester'],
        principal_user_id=ids['viewer'],
        integration_instance_id=ids['source'],
        scope_level='vault_mount',
        provider_namespace=namespace,
        mount=mount,
        validity=scoped_grants.ScopeGrantValidity(
            effective_from=now - timedelta(minutes=1),
            effective_until=now + timedelta(days=1),
        ),
        reason_code='operational_access',
    )


def test_draft_approval_and_revocation_share_durable_activity(scope_store):
    ids = scope_store
    policy = _request(ids)
    assert policy.current_revision == 1
    assert ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id).one().lifecycle_status == 'draft'
    assert Notification.query.filter_by(event_type='access_scope_grant_requested').count() == 1

    scoped_grants.approve_scope_grant(
        policy_id=policy.id,
        approver_user_id=ids['approver'],
        expected_revision=1,
    )
    db.session.expire_all()
    policy = db.session.get(ScopeAccessPolicy, policy.id)
    assert policy.current_revision == 2
    latest = ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id, revision_number=2).one()
    assert latest.lifecycle_status == 'active'
    assert latest.approved_by_user_id != latest.requested_by_user_id
    assert Notification.query.filter_by(event_type='access_scope_grant_approved').count() == 1

    scoped_grants.revoke_scope_grant(
        policy_id=policy.id,
        actor_user_id=ids['requester'],
        expected_revision=2,
    )
    db.session.expire_all()
    policy = db.session.get(ScopeAccessPolicy, policy.id)
    assert policy.current_revision == 3
    assert (
        ScopeAccessPolicyRevision.query.filter_by(
            policy_id=policy.id,
            revision_number=3,
        )
        .one()
        .lifecycle_status
        == 'revoked'
    )
    assert Notification.query.filter_by(event_type='access_scope_grant_revoked').count() == 1
    assert ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id).count() == 3


def test_self_approval_and_stale_revision_denied(scope_store):
    ids = scope_store
    policy = _request(ids)
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        scoped_grants.approve_scope_grant(
            policy_id=policy.id,
            approver_user_id=ids['requester'],
            expected_revision=1,
        )
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        scoped_grants.approve_scope_grant(
            policy_id=policy.id,
            approver_user_id=ids['approver'],
            expected_revision=9,
        )
    assert ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id).count() == 1


def test_audit_write_failure_rolls_back_approval(scope_store, monkeypatch):
    ids = scope_store
    policy = _request(ids)

    def sink_failure(**_kwargs):
        raise RuntimeError('persistence unavailable')

    monkeypatch.setattr(scoped_grants, 'stage_operational_activity', sink_failure)
    with pytest.raises(RuntimeError, match='persistence unavailable'):
        scoped_grants.approve_scope_grant(
            policy_id=policy.id,
            approver_user_id=ids['approver'],
            expected_revision=1,
        )
    db.session.expire_all()
    assert db.session.get(ScopeAccessPolicy, policy.id).current_revision == 1
    assert ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id).count() == 1


@pytest.mark.parametrize('transition', ['request', 'approve', 'revoke'])
def test_interrupted_scope_grant_rolls_back_revision_and_staged_audit(scope_store, monkeypatch, transition):
    ids = scope_store
    policy_id = None
    expected_revision = 0
    if transition != 'request':
        policy_id = _request(ids).id
        expected_revision = 1
    if transition == 'revoke':
        scoped_grants.approve_scope_grant(policy_id=policy_id, approver_user_id=ids['approver'], expected_revision=1)
        expected_revision = 2

    audit_count = Notification.query.count()
    original_audit = scoped_grants.stage_operational_activity
    cancellation = CancelledError('scope grant interrupted')
    events = []

    def interrupt_after_audit(**kwargs):
        original_audit(**kwargs)
        db.session.flush()
        events.append(kwargs['event_type'])
        raise cancellation

    monkeypatch.setattr(scoped_grants, 'stage_operational_activity', interrupt_after_audit)
    with pytest.raises(CancelledError) as raised:
        if transition == 'request':
            _request(ids)
        elif transition == 'approve':
            scoped_grants.approve_scope_grant(
                policy_id=policy_id, approver_user_id=ids['approver'], expected_revision=expected_revision
            )
        else:
            scoped_grants.revoke_scope_grant(
                policy_id=policy_id, actor_user_id=ids['requester'], expected_revision=expected_revision
            )

    assert raised.value is cancellation
    assert len(events) == 1
    assert not db.session().in_transaction()
    assert Notification.query.count() == audit_count
    assert ScopeAccessPolicyRevision.query.count() == expected_revision
    if policy_id is None:
        assert ScopeAccessPolicy.query.count() == 0
    else:
        assert db.session.get(ScopeAccessPolicy, policy_id).current_revision == expected_revision


def test_foreign_mount_and_unauthorized_actor_fail_closed(scope_store):
    ids = scope_store
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        _request(ids, mount='elsewhere')
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        _request(ids, namespace='foreign')
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        scoped_grants.request_scope_grant(
            actor_user_id=ids['viewer'],
            principal_user_id=ids['viewer'],
            integration_instance_id=ids['source'],
            scope_level='instance',
            provider_namespace=None,
            mount=None,
            validity=scoped_grants.ScopeGrantValidity(
                effective_from=datetime.now(UTC),
                effective_until=datetime.now(UTC) + timedelta(days=1),
            ),
            reason_code='operational_access',
        )
    assert ScopeAccessPolicy.query.count() == 0
    assert Notification.query.count() == 0


def test_audit_does_not_include_vault_mount_or_provider_secret(scope_store):
    ids = scope_store
    _request(ids)
    notification = Notification.query.one()
    rendered = repr(notification.metadata_json)
    assert 'kv' not in notification.metadata_json
    assert 'mount' not in notification.metadata_json
    assert 'vault.invalid' not in rendered
    assert 'test-only' not in rendered


def test_exact_evaluator_only_qualifies_current_approved_mount(scope_store):
    ids = scope_store
    before = scope_policy.evaluate_exact_vault_scope(
        actor_user_id=ids['viewer'],
        instance_id=ids['source'],
        provider_namespace='',
        mount='kv',
    )
    assert before.status == 'deny'
    policy = _request(ids)
    pending = scope_policy.evaluate_exact_vault_scope(
        actor_user_id=ids['viewer'],
        instance_id=ids['source'],
        provider_namespace='',
        mount='kv',
    )
    assert pending.status == 'deny'
    scoped_grants.approve_scope_grant(
        policy_id=policy.id,
        approver_user_id=ids['approver'],
        expected_revision=1,
    )
    admitted = scope_policy.evaluate_exact_vault_scope(
        actor_user_id=ids['viewer'],
        instance_id=ids['source'],
        provider_namespace='',
        mount='kv',
    )
    assert admitted.allowed
    assert admitted.policy_ref == policy.id and admitted.revision == 2
    assert not scope_policy.evaluate_exact_vault_scope(
        actor_user_id=ids['viewer'],
        instance_id=ids['source'],
        provider_namespace='foreign',
        mount='kv',
    ).allowed
    assert not scope_policy.evaluate_exact_vault_scope(
        actor_user_id=ids['viewer'],
        instance_id=ids['source'],
        provider_namespace='',
        mount='other',
    ).allowed
    scoped_grants.revoke_scope_grant(
        policy_id=policy.id,
        actor_user_id=ids['requester'],
        expected_revision=2,
    )
    assert (
        scope_policy.evaluate_exact_vault_scope(
            actor_user_id=ids['viewer'],
            instance_id=ids['source'],
            provider_namespace='',
            mount='kv',
        ).status
        == 'deny'
    )


def test_instance_only_grant_is_not_inherited_to_vault_mount(scope_store):
    ids = scope_store
    now = datetime.now(UTC)
    grant = scoped_grants.request_scope_grant(
        actor_user_id=ids['requester'],
        principal_user_id=ids['viewer'],
        integration_instance_id=ids['source'],
        scope_level='instance',
        provider_namespace=None,
        mount=None,
        validity=scoped_grants.ScopeGrantValidity(
            effective_from=now - timedelta(minutes=1),
            effective_until=now + timedelta(days=1),
        ),
        reason_code='audit_review',
    )
    scoped_grants.approve_scope_grant(
        policy_id=grant.id,
        approver_user_id=ids['approver'],
        expected_revision=1,
    )
    result = scope_policy.evaluate_exact_vault_scope(
        actor_user_id=ids['viewer'],
        instance_id=ids['source'],
        provider_namespace='',
        mount='kv',
    )
    assert result.status == 'deny'


def test_scope_evaluator_rejects_unassigned_superadmin_role(scope_store):
    ids = scope_store
    admin = db.session.get(User, ids['requester'])
    admin.is_super_admin = True
    admin.role_id = None
    db.session.commit()
    result = scope_policy.evaluate_exact_vault_scope(
        actor_user_id=ids['requester'],
        instance_id=ids['source'],
        provider_namespace='',
        mount='kv',
    )
    assert not result.allowed


def test_sensitive_registry_uses_only_authoritative_evaluator_and_transaction():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'app/secrets_pki/scoped_registry.py').read_text(encoding='utf-8')
    assert 'def read_governed_scoped_secret_registry(' in source
    assert 'evaluate_exact_vault_scope(' in source
    assert 'lock_for_read=True' in source
    assert 'stage_operational_activity(' in source
    assert 'db.session.commit()' in source
    assert 'db.session.rollback()' in source


@pytest.mark.parametrize(
    'permission_key', ['secrets_pki.sync', 'jobs.execute', 'secrets_pki.use_automation_credential']
)
def test_metadata_grant_cannot_authorize_automation_credential_use(scope_store, permission_key):
    ids = scope_store
    policy = _request(ids)
    scoped_grants.approve_scope_grant(
        policy_id=policy.id,
        approver_user_id=ids['approver'],
        expected_revision=1,
    )
    exact_scope = {
        'actor_user_id': ids['viewer'],
        'instance_id': ids['source'],
        'provider_namespace': '',
        'mount': 'kv',
        'lock_for_read': True,
    }
    metadata = scope_policy.evaluate_exact_vault_scope(**exact_scope)
    assert metadata.allowed and metadata.policy_ref == policy.id
    denied = scope_policy.evaluate_exact_vault_scope(**exact_scope, permission_key=permission_key)
    assert denied.status == 'deny'
    assert denied.reason == 'invalid_scope'
    assert denied.policy_ref is None and denied.revision is None


def test_explicit_credential_use_role_still_cannot_use_metadata_scope(scope_store):
    ids = scope_store
    policy = _request(ids)
    scoped_grants.approve_scope_grant(
        policy_id=policy.id,
        approver_user_id=ids['approver'],
        expected_revision=1,
    )
    actor = db.session.get(User, ids['viewer'])
    permission = Permission(
        key='secrets_pki.use_automation_credential', module='secrets_pki', action='use_automation_credential'
    )
    db.session.add(permission)
    db.session.flush()
    db.session.add(RolePermission(role_id=actor.role_id, permission_id=permission.id))
    db.session.commit()
    assert permission.key in actor.role_record.permission_keys()
    result = scope_policy.evaluate_exact_vault_scope(
        actor_user_id=ids['viewer'],
        instance_id=ids['source'],
        provider_namespace='',
        mount='kv',
        permission_key=permission.key,
        lock_for_read=True,
    )
    assert not result.allowed
    assert result.reason == 'invalid_scope'
    assert result.policy_ref is None


def _issuer_grant(ids, permission, *, provider='vault', state='active', monkeypatch=None):
    # Fixture-only rows: this is not a production grant writer.
    user = db.session.get(User, ids['viewer'])
    source = db.session.get(IntegrationInstance, ids['source'])
    source.provider_key = provider
    if provider == 'openbao':
        assert monkeypatch is not None
        source.adapter_key = 'openbao_http_v1'
        source.health_status = 'connected'
        source.readiness_status = 'degraded'
        monkeypatch.setenv('APP_ENV', 'development')
        monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
        monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', str(source.id))
        monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', 'kv')
        db.session.add(
            OpenBaoInstance(
                integration_instance_id=source.id,
                ownership='external',
                endpoint='https://bao.invalid',
                cluster_id='4f6db34e-2042-4f0c-a385-a0d39582acb8',
                auth_mount='approle',
                role_id='fixture',
                secret_id='test-only',
            )
        )
    role_permission = Permission(key=permission, module='secrets_pki', action=permission.split('.')[1])
    db.session.add(role_permission)
    db.session.flush()
    db.session.add(RolePermission(role_id=user.role_id, permission_id=role_permission.id))
    now = datetime.now(UTC)
    policy = ScopeAccessPolicy()
    policy.principal_user_id = user.id
    policy.permission_key = permission
    policy.integration_instance_id = source.id
    policy.scope_level = 'credential_issuer'
    policy.provider_namespace = ''
    policy.mount = 'kv'
    policy.issuer_deployment_ref = 'a' * 64
    policy.current_revision = 1
    revision = ScopeAccessPolicyRevision()
    revision.policy = policy
    revision.revision_number = 1
    revision.lifecycle_status = state
    revision.effective_from = now - timedelta(minutes=1)
    revision.effective_until = now + timedelta(minutes=10)
    revision.requested_by_user_id = ids['requester']
    revision.approved_by_user_id = ids['approver']
    revision.approved_at = now - timedelta(seconds=10)
    revision.change_reason = 'operational_access'
    db.session.add_all([policy, revision])
    db.session.commit()
    return scope_policy.CredentialIssuerScope(source.id, provider, '', 'kv', 'a' * 64), policy


@pytest.mark.parametrize('provider', ['vault', 'openbao'])
@pytest.mark.parametrize('operation', ['request', 'approve', 'revoke'])
def test_exact_issuer_scope_is_separate_from_metadata_and_worker_grants(scope_store, provider, operation, monkeypatch):
    ids = scope_store
    permission = f'secrets_pki.{operation}_credential_issuer'
    scope, policy = _issuer_grant(ids, permission, provider=provider, monkeypatch=monkeypatch)
    result = scope_policy.evaluate_exact_issuer_scope(
        actor_user_id=ids['viewer'], scope=scope, permission_key=permission
    )
    assert result.allowed
    assert result.policy_ref == policy.id
    assert result.revision == 1
    for other in ('secrets_pki.view', 'secrets_pki.use_automation_credential', 'integrations.manage'):
        assert not scope_policy.evaluate_exact_issuer_scope(
            actor_user_id=ids['viewer'], scope=scope, permission_key=other
        ).allowed
    for other_operation in ('request', 'approve', 'revoke'):
        if other_operation != operation:
            assert not scope_policy.evaluate_exact_issuer_scope(
                actor_user_id=ids['viewer'],
                scope=scope,
                permission_key=f'secrets_pki.{other_operation}_credential_issuer',
            ).allowed


def test_issuer_scope_denies_substitution_and_stale_pointer(scope_store):
    ids = scope_store
    permission = 'secrets_pki.approve_credential_issuer'
    scope, policy = _issuer_grant(ids, permission)
    for changed in (
        scope_policy.CredentialIssuerScope(scope.instance_id, 'openbao', '', 'kv', 'a' * 64),
        scope_policy.CredentialIssuerScope(scope.instance_id, 'vault', 'other', 'kv', 'a' * 64),
        scope_policy.CredentialIssuerScope(scope.instance_id, 'vault', '', 'other', 'a' * 64),
        scope_policy.CredentialIssuerScope(scope.instance_id, 'vault', '', 'kv', 'b' * 64),
    ):
        assert not scope_policy.evaluate_exact_issuer_scope(
            actor_user_id=ids['viewer'], scope=changed, permission_key=permission
        ).allowed
    current = ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id, revision_number=1).one()
    revoked = ScopeAccessPolicyRevision()
    revoked.policy_id = policy.id
    revoked.revision_number = 2
    revoked.lifecycle_status = 'revoked'
    revoked.effective_from = current.effective_from
    revoked.effective_until = current.effective_until
    revoked.requested_by_user_id = ids['approver']
    revoked.change_reason = 'revocation'
    db.session.add(revoked)
    db.session.commit()
    assert not scope_policy.evaluate_exact_issuer_scope(
        actor_user_id=ids['viewer'], scope=scope, permission_key=permission
    ).allowed


@pytest.mark.parametrize('operation', ['request', 'approve', 'revoke'])
def test_issuer_scope_disabled_source_only_allows_explicit_revoke(scope_store, operation):
    ids = scope_store
    permission = f'secrets_pki.{operation}_credential_issuer'
    scope, _policy = _issuer_grant(ids, permission)
    source = db.session.get(IntegrationInstance, scope.instance_id)
    source.enabled = False
    db.session.commit()
    result = scope_policy.evaluate_exact_issuer_scope(
        actor_user_id=ids['viewer'], scope=scope, permission_key=permission
    )
    assert result.allowed == (operation == 'revoke')


@pytest.mark.parametrize('state', ['draft', 'revoked', 'suspended'])
def test_issuer_scope_inactive_revision_denied(scope_store, state):
    ids = scope_store
    permission = 'secrets_pki.request_credential_issuer'
    scope, _policy = _issuer_grant(ids, permission, state=state)
    assert not scope_policy.evaluate_exact_issuer_scope(
        actor_user_id=ids['viewer'], scope=scope, permission_key=permission
    ).allowed


def _request_instance(ids, *, permission_key='secrets_pki.view', scope_level='instance'):
    now = datetime.now(UTC)
    request_grant = (
        scoped_grants.request_vault_case_operator_grant
        if permission_key == 'intelligence.decisions.create'
        else scoped_grants.request_scope_grant
    )
    return request_grant(
        actor_user_id=ids['requester'],
        principal_user_id=ids['viewer'],
        integration_instance_id=ids['source'],
        scope_level=scope_level,
        provider_namespace=None if scope_level == 'instance' else '',
        mount=None if scope_level == 'instance' else 'kv',
        validity=scoped_grants.ScopeGrantValidity(
            effective_from=now - timedelta(minutes=1),
            effective_until=now + timedelta(hours=1),
        ),
        reason_code='incident_response',
    )


def _approve_instance(ids, policy):
    return scoped_grants.approve_scope_grant(policy_id=policy.id, approver_user_id=ids['approver'], expected_revision=1)


def _operator_role(ids):
    actor = db.session.get(User, ids['viewer'])
    permission = Permission.query.filter_by(key='intelligence.decisions.create').one()
    db.session.add(RolePermission(role_id=actor.role_id, permission_id=permission.id))
    db.session.commit()


def _operator_scope(ids):
    decision = scope_policy.evaluate_exact_vault_instance_operator_scope(
        actor_user_id=ids['viewer'], instance_id=ids['source']
    )
    db.session.rollback()
    return decision


def test_operator_scope_requires_two_independent_approved_instance_grants(scope_store):
    ids = scope_store
    _operator_role(ids)
    read = _approve_instance(ids, _request_instance(ids))
    assert not _operator_scope(ids).allowed
    operator = _request_instance(ids, permission_key='intelligence.decisions.create')
    assert not _operator_scope(ids).allowed
    _approve_instance(ids, operator)
    decision = _operator_scope(ids)
    assert decision.allowed and decision.policy_ref == operator.id and decision.revision == 2
    scoped_grants.revoke_scope_grant(policy_id=read.id, actor_user_id=ids['requester'], expected_revision=2)
    assert not _operator_scope(ids).allowed


def test_operator_grant_cannot_supply_read_scope_or_mount_scope(scope_store):
    ids = scope_store
    _operator_role(ids)
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        _request_instance(ids, permission_key='intelligence.decisions.create', scope_level='vault_mount')
    _approve_instance(ids, _request_instance(ids, permission_key='intelligence.decisions.create'))
    assert not _operator_scope(ids).allowed
    assert not scope_policy.evaluate_exact_vault_instance_case_scope(
        actor_user_id=ids['viewer'], instance_id=ids['source']
    ).allowed


def test_operator_permission_absent_or_revoked_denies(scope_store):
    ids = scope_store
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        _request_instance(ids, permission_key='intelligence.decisions.create')
    _operator_role(ids)
    _approve_instance(ids, _request_instance(ids))
    operator = _approve_instance(ids, _request_instance(ids, permission_key='intelligence.decisions.create'))
    assert _operator_scope(ids).allowed
    scoped_grants.revoke_scope_grant(policy_id=operator.id, actor_user_id=ids['requester'], expected_revision=2)
    assert not _operator_scope(ids).allowed


def test_operator_grant_ambiguity_denies_without_read_scope_regression(scope_store):
    ids = scope_store
    _operator_role(ids)
    _approve_instance(ids, _request_instance(ids))
    for _ in range(2):
        _approve_instance(ids, _request_instance(ids, permission_key='intelligence.decisions.create'))
    assert _operator_scope(ids).reason == 'ambiguous_scope'
    assert scope_policy.evaluate_exact_vault_instance_case_scope(
        actor_user_id=ids['viewer'], instance_id=ids['source']
    ).allowed


def test_operator_grant_approval_requires_independence_and_atomic_audit(scope_store, monkeypatch):
    ids = scope_store
    _operator_role(ids)
    operator = _request_instance(ids, permission_key='intelligence.decisions.create')
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        scoped_grants.approve_scope_grant(policy_id=operator.id, approver_user_id=ids['requester'], expected_revision=1)

    def sink_failure(**_kwargs):
        raise RuntimeError('persistence unavailable')

    monkeypatch.setattr(scoped_grants, 'stage_operational_activity', sink_failure)
    with pytest.raises(RuntimeError, match='persistence unavailable'):
        _approve_instance(ids, operator)
    assert db.session.get(ScopeAccessPolicy, operator.id).current_revision == 1
    assert ScopeAccessPolicyRevision.query.filter_by(policy_id=operator.id).count() == 1


def test_local_openbao_scope_is_independent_of_vault_and_material_use(scope_store, monkeypatch):
    ids = scope_store
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
    source = IntegrationInstance(
        integration_type='secrets_pki',
        provider_key='openbao',
        adapter_key='openbao_http_v1',
        name='Scope Test OpenBao',
        enabled=True,
        lifecycle_status='active',
        health_status='connected',
        readiness_status='degraded',
    )
    db.session.add(source)
    db.session.flush()
    db.session.add(
        OpenBaoInstance(
            integration_instance_id=source.id,
            ownership='external',
            endpoint='https://bao.invalid',
            cluster_id='4f6db34e-2042-4f0c-a385-a0d39582acb8',
            auth_mount='approle',
            role_id='fixture',
            secret_id='test-only',
        )
    )
    db.session.commit()
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', str(source.id))
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', 'kv')
    now = datetime.now(UTC)
    policy = scoped_grants.request_scope_grant(
        actor_user_id=ids['requester'],
        principal_user_id=ids['viewer'],
        integration_instance_id=source.id,
        scope_level='openbao_mount',
        provider_namespace='',
        mount='kv',
        validity=scoped_grants.ScopeGrantValidity(now - timedelta(minutes=1), now + timedelta(hours=1)),
        reason_code='operational_access',
    )
    selector = dict(actor_user_id=ids['viewer'], instance_id=source.id, provider_namespace='', mount='kv')
    assert not scope_policy.evaluate_exact_openbao_scope(**selector).allowed
    scoped_grants.approve_scope_grant(policy_id=policy.id, approver_user_id=ids['approver'], expected_revision=1)
    assert scope_policy.evaluate_exact_openbao_scope(**selector).allowed
    assert not scope_policy.evaluate_exact_vault_scope(**selector).allowed
    assert not scope_policy.evaluate_exact_openbao_scope(**{**selector, 'mount': 'other'}).allowed
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', 'other')
    assert not scope_policy.evaluate_exact_openbao_scope(**selector).allowed


def _metadata_review_fixture(ids, monkeypatch):
    principal = db.session.get(User, ids['viewer'])
    for key in ('integrations.manage', 'inventory.view'):
        module, action = key.split('.')
        permission = Permission(key=key, module=module, action=action)
        db.session.add(permission)
        db.session.flush()
        db.session.add(RolePermission(role_id=principal.role_id, permission_id=permission.id))
    db.session.commit()
    monkeypatch.setattr(scoped_grants, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(scoped_grants, '_target', lambda **_: ('', 'kaori-automation'))
    monkeypatch.setattr(scoped_grants, '_require_kubespray_metadata_source', lambda **_: None)


def test_kubespray_metadata_self_request_and_independent_super_approval(scope_store, monkeypatch):
    ids = scope_store
    _metadata_review_fixture(ids, monkeypatch)
    principal = ids['viewer']
    policy = scoped_grants.request_kubespray_metadata_grant(actor_user_id=principal, instance_id=ids['source'])
    assert policy.scope_level == 'openbao_mount' and policy.permission_key == 'secrets_pki.view'
    assert policy.mount == 'kaori-automation' and policy.principal_user_id == principal
    assert policy.current_revision == 1 and policy.revisions[0].lifecycle_status == 'draft'
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        scoped_grants.request_kubespray_metadata_grant(actor_user_id=principal, instance_id=ids['source'])
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        scoped_grants.approve_kubespray_metadata_grant(
            policy_id=policy.id,
            approver_user_id=ids['approver'],
            expected_revision=1,
        )
    checker = db.session.get(User, ids['approver'])
    checker.is_super_admin = True
    checker.auth_source = 'database'
    db.session.commit()
    approved = scoped_grants.approve_kubespray_metadata_grant(
        policy_id=policy.id,
        approver_user_id=checker.id,
        expected_revision=1,
    )
    assert approved.current_revision == 2
    active = ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id, revision_number=2).one()
    draft = ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id, revision_number=1).one()
    assert active.effective_from == active.approved_at
    assert active.effective_until - active.approved_at == timedelta(minutes=15)
    assert draft.effective_until - draft.effective_from == timedelta(minutes=15)
    assert (
        ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id, revision_number=2).one().lifecycle_status
        == 'active'
    )
    assert Notification.query.filter_by(event_type='access_scope_grant_approved').count() == 1
    monkeypatch.setattr(scope_policy, 'current_local_inventory_source', lambda *_a, **_k: object())
    monkeypatch.setattr(scope_policy, 'local_security_review_enabled', lambda: True)
    selector = dict(actor_user_id=principal, instance_id=ids['source'], provider_namespace='', mount='kaori-automation')
    assert scope_policy.evaluate_exact_openbao_scope(**selector).allowed
    checker.is_super_admin = False
    db.session.commit()
    assert not scope_policy.evaluate_exact_openbao_scope(**selector).allowed


def test_kubespray_metadata_draft_cannot_be_approved_on_generic_route(scope_store, monkeypatch):
    ids = scope_store
    _metadata_review_fixture(ids, monkeypatch)
    policy = scoped_grants.request_kubespray_metadata_grant(actor_user_id=ids['viewer'], instance_id=ids['source'])
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        scoped_grants.approve_scope_grant(policy_id=policy.id, approver_user_id=ids['approver'], expected_revision=1)
    assert policy.current_revision == 1


def test_metadata_review_controls_are_separate_and_csrf_protected():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    picker = (root / 'app/templates/infrastructure_automation/_access_reference_content.html').read_text()
    checker = (root / 'app/templates/infrastructure_automation/access_checker.html').read_text()
    routes = (root / 'app/infrastructure_automation/host_routes.py').read_text()
    assert 'Request Metadata Review' in picker and 'csrf_token' in picker
    assert 'Approve Metadata Visibility' in checker and 'csrf_token' in checker
    assert 'def request_metadata_review(' in routes
    assert 'def approve_metadata_review(' in routes
    assert routes.count('approve_kubespray_metadata_grant(') == 1


def test_metadata_routes_reject_bad_csrf_and_non_super_before_grant_write(monkeypatch):
    from inspect import unwrap
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import UUID

    from werkzeug.exceptions import BadRequest, Forbidden

    from app.infrastructure_automation import host_routes

    app = Flask(__name__)
    app.config['SECRET_KEY'] = 'synthetic-only'
    policy = UUID('79358be5-ecf4-451f-9ccd-058af7b03e04')
    writer = Mock()
    monkeypatch.setattr(host_routes, '_metadata_review_connection', Mock())
    monkeypatch.setattr(host_routes, 'request_kubespray_metadata_grant', writer)
    monkeypatch.setattr(host_routes, 'approve_kubespray_metadata_grant', writer)
    with app.test_request_context(method='POST', data={'csrf_token': 'not-valid'}), pytest.raises(BadRequest):
        unwrap(host_routes.request_metadata_review)(1, policy)
    monkeypatch.setattr(host_routes, 'validate_csrf', Mock())
    monkeypatch.setattr(
        host_routes, 'current_user', SimpleNamespace(id=4, is_super_admin=False, auth_source='database')
    )
    with (
        app.test_request_context(method='POST', data={'csrf_token': 'fixture', 'revision': '1'}),
        pytest.raises(Forbidden),
    ):
        unwrap(host_routes.approve_metadata_review)(1, policy)
    writer.assert_not_called()


def test_ssh_import_request_and_super_admin_decision_share_real_inbox_and_audit(scope_store, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    from app.infrastructure_automation import ssh_import_review as review
    from app.models.audit import AuditEvent
    from app.platform_operations.notifications.constants import WORK_INBOX_EVENT_TYPES

    AuditEvent.__table__.create(bind=db.engine)
    maker = db.session.get(User, scope_store['viewer'])
    checker = db.session.get(User, scope_store['approver'])
    maker.username, maker.auth_source = 'lethisa', 'database'
    checker.username, checker.auth_source, checker.is_super_admin = 'super', 'database', True
    db.session.commit()
    maker_id, checker_id = maker.id, checker.id
    db.session.rollback()
    # SQLite fixture exercises persisted audit and notification rows. The
    # production path uses the existing PostgreSQL lock and permission gate.
    monkeypatch.setattr(review, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(review, 'lock_explicit_permissions', lambda *_: True)
    monkeypatch.setattr(review, '_binding', lambda *_args, **_kwargs: ('dev-cluster', 'a' * 40))
    monkeypatch.setattr(review, 'url_for', lambda _endpoint, connection_id, review_id: f'/review/{connection_id}/{review_id}')

    raw = Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode()
    review.request_import_review(2, actor_id=maker_id, public_key=raw)
    pending = AuditEvent.query.one()
    inbox = Notification.query.one()
    assert inbox.event_type in WORK_INBOX_EVENT_TYPES and inbox.user_id == checker_id
    assert str(pending.id) in inbox.action_url
    assert raw not in str(pending.metadata_json)
    assert pending.metadata_json['provider_write'] is False
    with pytest.raises(review.ImportReviewDenied):
        review.review_import(2, pending.id, actor_id=maker_id, approve=True)
    db.session.rollback()
    with pytest.raises(review.ImportReviewDenied):
        review.request_import_review(2, actor_id=maker_id, public_key=raw)
    db.session.rollback()

    review.review_import(2, pending.id, actor_id=checker_id, approve=True)
    decision = AuditEvent.query.order_by(AuditEvent.id.desc()).first()
    assert decision.actor_user_id == checker_id and decision.metadata_json['request_event_id'] == pending.id
    assert decision.metadata_json['provider_write'] is False
    assert not db.session.get(Notification, inbox.id).deck_visible
    assert Notification.query.filter_by(user_id=maker_id, event_type='automation_ssh_import_review_approved').count() == 1
    with pytest.raises(review.ImportReviewDenied):
        review.review_import(2, pending.id, actor_id=checker_id, approve=True)
    db.session.rollback()
    AuditEvent.__table__.drop(bind=db.engine)
