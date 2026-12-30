"""Real database reference recording, exact scope and mandatory audit (#5162)."""

import base64
import os
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from flask import Flask, current_app
from sqlalchemy import create_engine, text
from sqlalchemy.orm import joinedload
from sqlalchemy.schema import CreateSchema, DropSchema

from app.access import scoped_grants
from app.bootstrap.automation_operations import register_automation_provider_operations
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation import (
    credential_evidence,
    credential_grants,
    remote_preflight_target,
    security_review,
    ssh_trust_authority,
    ssh_trust_lifecycle,
)
from app.infrastructure_automation import host_access_binding as service
from app.infrastructure_automation.credential_evidence import resolve_current_credential_evidence
from app.infrastructure_automation.credential_scope_target import (
    CREDENTIAL_USE_PERMISSION,
    READ_ONLY_FACTS_OPERATION,
    exact_credential_target_current,
    exact_remote_credential_draft_current,
    exact_source_only_credential_draft_current,
)
from app.infrastructure_automation.host_enrollment import host_revision
from app.infrastructure_automation.kubernetes.committed_host_access import committed_pilot_access_fingerprint
from app.infrastructure_automation.kubernetes.inventory_receipt import InventoryReceiptReview
from app.infrastructure_automation.kubernetes.kubespray_preflight import KUBESPRAY_RELEASE
from app.infrastructure_automation.kubernetes.source_policy import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
)
from app.infrastructure_automation.remote_access_evidence import (
    RemoteAccessEvidence,
    review_remote_access_evidence,
    review_source_only_access_preparation,
)
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK
from app.models.audit import AuditEvent
from app.models.automation import (
    AutomationHostAccessBinding,
    AutomationHostAsset,
    AutomationHostTrustRevision,
    AutomationInventoryAssignment,
)
from app.models.identity import ExternalIdentityLink, IdentityProvider
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution, JobExecutionSubscriber
from app.models.notification import Notification
from app.models.openbao import OpenBaoInstance
from app.models.rbac import Permission, Role, RolePermission
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.secrets_pki import (
    SecretCredentialIssuerRevision,
    SecretIdentity,
    SecretInventoryCollectionState,
    SecretProviderRepresentation,
    SecretVersionObservation,
)
from app.models.user import User
from app.models.vault import VaultInstance
from app.secrets_pki.issuer_authority import TypedCredentialEvidence


def _source_metadata():
    digest = 'sha256:' + 'b' * 64
    if os.environ.get('KAORI_QA_NATIVE_SUPERVISOR') == '1':
        from scripts.devcontainer.worker_authority_observation import selected_ee_release

        # The actual production selector requires the real pinned cached EE.
        # Bind it before any fixture request, approval, or measurement exists.
        digest = selected_ee_release().manifest_digest
    return {
        'source_repository': REPOSITORY,
        'source_sha': SOURCE_CANDIDATE_SHA,
        'profile_key': PROFILE_KEY,
        'ansible_core_version': ANSIBLE_CORE_VERSION,
        'ansible_runner_version': ANSIBLE_RUNNER_VERSION,
        'kubespray_release': KUBESPRAY_RELEASE,
        'execution_environment_digest': digest,
        'source_validation': {
            'status': 'source_checked',
            'repository': REPOSITORY,
            'revision': SOURCE_CANDIDATE_SHA,
            'profile_key': PROFILE_KEY,
            'checked_files': 5,
            'operation_authorized': False,
        },
    }


def _actor_records():
    role = Role(name='binding_operator', display_name='Binding Operator')
    permissions = [
        Permission(key='integrations.manage', module='integrations', action='manage'),
        Permission(key='inventory.view', module='inventory', action='view'),
        Permission(key='secrets_pki.view', module='secrets_pki', action='view'),
    ]
    db.session.add_all([role, *permissions])
    db.session.flush()
    db.session.add_all([RolePermission(role_id=role.id, permission_id=perm.id) for perm in permissions])
    actors = [
        User(username='binding-actor', email='actor@test.invalid', role_id=role.id),
        User(username='binding-checker', email='checker@test.invalid', role_id=role.id),
    ]
    db.session.add_all(actors)
    db.session.flush()
    return actors


def _source_records():
    connection = IntegrationInstance(
        integration_type='configuration_automation',
        provider_key='ansible',
        adapter_key='ansible',
        name='Fixture Ansible',
        environment='laboratory',
        enabled=True,
        lifecycle_status='active',
        metadata_json=_source_metadata(),
    )
    provider = IntegrationInstance(
        integration_type='secrets_pki',
        provider_key='vault',
        adapter_key='vault_http_v1',
        name='Fixture Vault',
        environment='laboratory',
        enabled=True,
        lifecycle_status='active',
        readiness_status='ready',
    )
    db.session.add_all([connection, provider])
    db.session.flush()
    db.session.add(
        VaultInstance(
            integration_instance_id=provider.id,
            endpoint='https://vault.invalid',
            auth_mount='approle',
            role_id='fixture',
            secret_id='test-only',
            kv2_mounts=['kv'],
            namespace='',
            verify_ssl=True,
        )
    )
    return connection, provider


def _secret_records(provider, now):
    identity = SecretIdentity()
    representation = SecretProviderRepresentation(
        secret_identity=identity,
        integration_instance_id=provider.id,
        provider_key=provider.provider_key,
        provider_namespace='',
        mount='kv',
        path='fixture/private/path',
        path_sha256=sha256(b'fixture/private/path').hexdigest(),
        representation_role='material_authority',
        observation_status='observed',
        current_version=2,
        oldest_version=2,
        last_observed_at=now,
    )
    db.session.add(representation)
    db.session.flush()
    db.session.add_all(
        [
            SecretVersionObservation(
                representation_id=representation.id, version=2, destroyed=False, last_observed_at=now
            ),
            SecretInventoryCollectionState(
                integration_instance_id=provider.id,
                provider_namespace='',
                mount='kv',
                status='ready',
                observed_count=1,
                last_observed_at=now,
                last_committed_at=now,
            ),
        ]
    )
    return identity


@contextmanager
def _binding_fixture(database_url='sqlite://', engine_options=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY='fixture-only',
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_ENGINE_OPTIONS=engine_options or {},
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        INTEGRATION_CREDENTIAL_KEY=Fernet.generate_key().decode('ascii'),
    )
    db.init_app(app)
    register_automation_provider_operations(app)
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
        AutomationCredentialScopeTarget.__table__,
        AutomationHostAsset.__table__,
        AutomationInventoryAssignment.__table__,
        SecretIdentity.__table__,
        SecretProviderRepresentation.__table__,
        SecretVersionObservation.__table__,
        SecretCredentialIssuerRevision.__table__,
        SecretInventoryCollectionState.__table__,
        AutomationHostAccessBinding.__table__,
        AutomationHostTrustRevision.__table__,
        Notification.__table__,
        AuditEvent.__table__,
        JobExecution.__table__,
        JobExecutionSubscriber.__table__,
    ]
    with app.app_context():
        db.Model.metadata.create_all(bind=db.engine, tables=tables)
        now = datetime.now(UTC)
        actor, checker = _actor_records()
        connection, provider = _source_records()
        identity = _secret_records(provider, now)
        native_hosts = __import__('json').loads(os.environ.get('KAORI_QA_NATIVE_PUBLIC_HOSTS', '[]'))
        if os.environ.get('KAORI_QA_REAL_PARENT_PIPE') == '1':
            assert len(native_hosts) == 3 and native_hosts[0]['alias'] == 'kaori-1'
            first_host = native_hosts[0]
            host = AutomationHostAsset(
                id=first_host['asset_id'],
                name='node-one',
                environment='laboratory',
                address=first_host['address'],
                ssh_port=2222,
            )
        else:
            host = AutomationHostAsset(name='node-one', environment='laboratory', address='10.0.0.1')
        assignment = AutomationInventoryAssignment(
            integration_instance_id=connection.id, host=host, role='control_plane', enabled=True
        )
        policy = ScopeAccessPolicy(
            principal_user_id=actor.id,
            permission_key='secrets_pki.view',
            integration_instance_id=provider.id,
            scope_level='vault_mount',
            provider_namespace='',
            mount='kv',
            current_revision=1,
        )
        db.session.add_all([assignment, policy])
        db.session.flush()
        db.session.add(
            ScopeAccessPolicyRevision(
                policy_id=policy.id,
                revision_number=1,
                lifecycle_status='active',
                effective_from=now - timedelta(minutes=1),
                effective_until=now + timedelta(minutes=30),
                requested_by_user_id=actor.id,
                approved_by_user_id=checker.id,
                approved_at=now,
                change_reason='fixture-only',
            )
        )
        db.session.commit()
        intent = service.HostAccessBindingIntent(
            connection_id=connection.id,
            host_id=host.id,
            expected_host_revision=host_revision(assignment),
            scope_ref=policy.id,
            secret_identity_id=identity.id,
            expected_secret_version=2,
            host_key_digest='sha256:' + 'e' * 64,
        )
        actor_id, checker_id = actor.id, checker.id
        db.session.remove()
        try:
            yield actor_id, checker_id, intent
        finally:
            db.session.remove()
            db.Model.metadata.drop_all(bind=db.engine, tables=list(reversed(tables)))


@pytest.fixture
def binding_store():
    with _binding_fixture() as store:
        yield store


@pytest.fixture
def activation_store(monkeypatch):
    # Match the existing isolated CI PostgreSQL fixture contract; never use
    # arbitrary operator or production DSNs.
    dsn = (
        'postgresql://postgres:fixture-owner-test@127.0.0.1:55447/kaori_test'
        if os.environ.get('KAORI_QA_REAL_PARENT_PIPE') == '1'
        else 'postgresql://postgres:postgres@postgres:5432/kaori_test'
    )
    if (
        os.environ.get('APP_ENV') != 'testing'
        or os.environ.get('TEST_DATABASE_URL') != dsn
        or os.environ.get('DATABASE_URL') != dsn
    ):
        pytest.skip('Requires the exact isolated KAORI CI PostgreSQL fixture.')
    schema = f'activation_5184_{uuid4().hex}'
    admin = create_engine(dsn, connect_args={'connect_timeout': 5})
    try:
        with admin.begin() as connection:
            assert connection.scalar(text('SELECT current_database()')) == 'kaori_test'
            connection.execute(CreateSchema(schema))
        try:
            with _binding_fixture(
                dsn,
                {
                    'isolation_level': 'READ COMMITTED',
                    'connect_args': {'options': f'-c search_path={schema}', 'connect_timeout': 5},
                },
            ) as store:
                monkeypatch.setenv('APP_ENV', 'development')
                monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
                monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
                yield store
        finally:
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
    finally:
        admin.dispose()


def _assert_no_writes():
    assert AutomationHostAccessBinding.query.count() == 0
    assert Notification.query.count() == 0


def test_committed_binding_and_audit_with_real_exact_scope(binding_store):
    actor, _, intent = binding_store
    result = service.record_host_access_reference(actor_id=actor, intent=intent)
    db.session.remove()
    binding = AutomationHostAccessBinding.query.one()
    audit = Notification.query.one()
    assert binding.reference_fingerprint == result.fingerprint
    assert binding.host_revision == intent.expected_host_revision
    assert binding.recorded_by_user_id == actor
    assert binding.secret_version == 2
    assert audit.actor_key == f'user:{actor}'
    assert audit.event_type == 'automation_host_access_reference_recorded'
    assert 'fixture/private/path' not in str(audit.metadata_json)
    assert intent.secret_identity_id not in str(audit.metadata_json)
    assert intent.host_key_digest not in str(audit.metadata_json)
    assert result.ssh_trust_verified is False
    assert result.privileged_identity_verified is False
    assert result.execution_authorized is False
    with pytest.raises(service.HostAccessBindingDenied):
        service.record_host_access_reference(actor_id=actor, intent=intent)
    assert AutomationHostAccessBinding.query.count() == Notification.query.count() == 1


@pytest.mark.parametrize(
    'failure', ['foreign_actor', 'wrong_secret', 'version_drift', 'revoked', 'incomplete', 'host_drift']
)
def test_database_denials_leave_no_binding_or_audit(binding_store, failure):
    actor, checker, intent = binding_store
    if failure == 'foreign_actor':
        actor = checker
    elif failure == 'wrong_secret':
        intent = replace(intent, secret_identity_id=str(uuid4()))
    elif failure == 'version_drift':
        intent = replace(intent, expected_secret_version=1)
    elif failure == 'revoked':
        ScopeAccessPolicyRevision.query.one().lifecycle_status = 'revoked'
    elif failure == 'incomplete':
        SecretInventoryCollectionState.query.one().observed_count = 2
    elif failure == 'host_drift':
        AutomationHostAsset.query.one().address = '10.0.0.2'
    db.session.commit()
    db.session.remove()
    with pytest.raises(service.HostAccessBindingDenied):
        service.record_host_access_reference(actor_id=actor, intent=intent)
    _assert_no_writes()


def test_real_transaction_rolls_back_after_audit_was_staged(binding_store, monkeypatch):
    actor, _, intent = binding_store
    original = service.stage_operational_activity

    def fail_after_stage(**kwargs):
        original(**kwargs)
        db.session.flush()
        raise RuntimeError('injected audit boundary failure')

    monkeypatch.setattr(service, 'stage_operational_activity', fail_after_stage)
    with pytest.raises(service.HostAccessBindingDenied):
        service.record_host_access_reference(actor_id=actor, intent=intent)
    db.session.remove()
    _assert_no_writes()


def _record_pilot(binding_store):
    actor, _, intent = binding_store
    service.record_host_access_reference(actor_id=actor, intent=intent)
    for index in (2, 3):
        host = AutomationHostAsset(name=f'node-{index}', environment='laboratory', address=f'10.0.0.{index}')
        assignment = AutomationInventoryAssignment(
            integration_instance_id=intent.connection_id, host=host, role='worker', enabled=True
        )
        db.session.add(assignment)
        db.session.commit()
        service.record_host_access_reference(
            actor_id=actor,
            intent=replace(intent, host_id=host.id, expected_host_revision=host_revision(assignment)),
        )
    db.session.remove()
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    assignments = AutomationInventoryAssignment.query.filter_by(integration_instance_id=intent.connection_id).all()
    return connection, assignments


@pytest.mark.parametrize(
    'drift', ['host', 'port', 'role', 'key', 'version', 'destroyed', 'missing_binding', 'generation', 'disabled_source']
)
def test_persisted_pilot_access_correlation_invalidates_on_drift(binding_store, drift):
    connection, assignments = _record_pilot(binding_store)
    now = datetime.now(UTC)
    original = committed_pilot_access_fingerprint(connection, assignments, now=now)
    assert original and len(original) == 64
    assert original == committed_pilot_access_fingerprint(connection, list(reversed(assignments)), now=now)
    if drift == 'host':
        assignments[0].host.address = '10.0.0.99'
    elif drift == 'port':
        assignments[0].host.ssh_port = 2222
    elif drift == 'role':
        assignments[0].role = 'worker' if assignments[0].role == 'control_plane' else 'control_plane'
    elif drift == 'key':
        AutomationHostAccessBinding.query.filter_by(assignment_id=assignments[0].id).one().host_key_digest = (
            'sha256:' + 'f' * 64
        )
    elif drift == 'version':
        SecretProviderRepresentation.query.one().current_version = 3
    elif drift == 'destroyed':
        SecretVersionObservation.query.one().destroyed = True
    elif drift == 'missing_binding':
        db.session.delete(AutomationHostAccessBinding.query.first())
    elif drift == 'generation':
        SecretInventoryCollectionState.query.one().last_committed_at = now + timedelta(seconds=1)
    elif drift == 'disabled_source':
        IntegrationInstance.query.filter_by(provider_key='vault').one().enabled = False
    db.session.commit()
    changed = committed_pilot_access_fingerprint(connection, assignments, now=now + timedelta(seconds=2))
    if drift == 'generation':
        assert changed and changed != original
    else:
        assert changed is None
    assert Notification.query.count() == 3


@pytest.mark.parametrize(
    'drift',
    [
        None,
        'host',
        'role',
        'key',
        'version',
        'destroyed',
        'generation',
        'namespace',
        'wrong_policy',
        'wrong_identity',
        'wrong_operation',
        'wrong_source',
        'wrong_profile',
        'wrong_assignment',
        'metadata_permission',
    ],
)
def test_exact_credential_target_currentness_is_not_a_grant(binding_store, drift):
    actor, _, intent = binding_store
    service.record_host_access_reference(actor_id=actor, intent=intent)
    binding = AutomationHostAccessBinding.query.one()
    assignment = AutomationInventoryAssignment.query.one()
    representation = SecretProviderRepresentation.query.one()
    # A transient policy/selector is sufficient for this non-authorizing
    # predicate test; no grant writer or active credential grant is created.
    policy = ScopeAccessPolicy(
        id=str(uuid4()),
        principal_user_id=actor,
        permission_key=CREDENTIAL_USE_PERMISSION,
        integration_instance_id=representation.integration_instance_id,
        scope_level='automation_credential',
        provider_namespace=representation.provider_namespace,
        mount=representation.mount,
        current_revision=1,
    )
    target = AutomationCredentialScopeTarget(
        policy_id=policy.id,
        ansible_connection_id=intent.connection_id,
        assignment_id=assignment.id,
        host_id=assignment.host_id,
        host_revision=binding.host_revision,
        reference_fingerprint=binding.reference_fingerprint,
        secret_identity_id=representation.secret_identity_id,
        secret_representation_id=representation.id,
        secret_version=binding.secret_version,
        source_revision=SOURCE_CANDIDATE_SHA,
        profile_key=PROFILE_KEY,
        operation_key=READ_ONLY_FACTS_OPERATION,
    )
    now = datetime.now(UTC)
    assert exact_credential_target_current(policy, target, now=now)
    if drift == 'host':
        assignment.host.address = '10.0.0.99'
    elif drift == 'role':
        assignment.role = 'worker'
    elif drift == 'key':
        binding.host_key_digest = 'sha256:' + 'f' * 64
    elif drift == 'version':
        representation.current_version += 1
    elif drift == 'destroyed':
        SecretVersionObservation.query.one().destroyed = True
    elif drift == 'generation':
        SecretInventoryCollectionState.query.one().observed_count = 2
    elif drift == 'namespace':
        VaultInstance.query.one().namespace = 'other'
    elif drift == 'wrong_policy':
        target.policy_id = str(uuid4())
    elif drift == 'wrong_identity':
        target.secret_identity_id = str(uuid4())
    elif drift == 'wrong_operation':
        target.operation_key = 'arbitrary'
    elif drift == 'wrong_source':
        target.source_revision = '0' * 40
    elif drift == 'wrong_profile':
        target.profile_key = 'other'
    elif drift == 'wrong_assignment':
        target.assignment_id += 100
    elif drift == 'metadata_permission':
        policy.permission_key = 'secrets_pki.view'
    db.session.commit()
    assert exact_credential_target_current(policy, target, now=datetime.now(UTC)) is (drift is None)
    assert ScopeAccessPolicy.query.count() == 1
    assert Notification.query.count() == 1


def _credential_request(binding_store):
    actor, checker, intent = binding_store
    service.record_host_access_reference(actor_id=actor, intent=intent)
    role = db.session.get(User, actor).role_record
    for key in (CREDENTIAL_USE_PERMISSION, 'jobs.execute', 'roles.manage', 'users.manage'):
        permission = Permission(key=key, module=key.split('.')[0], action=key.split('.')[1])
        db.session.add(permission)
        db.session.flush()
        db.session.add(RolePermission(role_id=role.id, permission_id=permission.id))
    db.session.commit()
    binding = AutomationHostAccessBinding.query.one()
    request = credential_grants.CredentialGrantIntent(
        connection_id=intent.connection_id,
        host_id=intent.host_id,
        expected_host_revision=binding.host_revision,
        expected_reference_fingerprint=binding.reference_fingerprint,
    )
    now = datetime.now(UTC)
    validity = scoped_grants.ScopeGrantValidity(now, now + timedelta(minutes=10))
    return actor, checker, request, validity


def test_credential_request_commits_only_draft_and_exact_selector(binding_store):
    actor, checker, request, validity = _credential_request(binding_store)
    policy = credential_grants.request_automation_credential_grant(
        actor_user_id=checker,
        principal_user_id=actor,
        intent=request,
        validity=validity,
        reason_code='operational_access',
    )
    target = db.session.get(AutomationCredentialScopeTarget, policy.id)
    assert target is not None
    assert target.host_id == request.host_id
    assert target.reference_fingerprint == request.expected_reference_fingerprint
    assert policy.permission_key == CREDENTIAL_USE_PERMISSION
    assert policy.current_revision == 1
    assert policy.revisions[0].lifecycle_status == 'draft'
    assert policy.revisions[0].approved_by_user_id is None
    audit = Notification.query.filter_by(event_type='access_scope_grant_requested').one()
    assert audit.actor_key == f'user:{checker}'
    assert request.host_id not in str(audit.metadata_json)
    assert 'fixture/private/path' not in str(audit.metadata_json)
    # The existing metadata approval service must NOT activate this scope.
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        scoped_grants.approve_scope_grant(policy_id=policy.id, approver_user_id=actor, expected_revision=1)
    assert policy.current_revision == 1
    assert policy.revisions[0].lifecycle_status == 'draft'


@pytest.mark.parametrize('failure', ['stale', 'permission', 'audit'])
def test_credential_request_denial_is_atomic(binding_store, monkeypatch, failure):
    actor, checker, request, validity = _credential_request(binding_store)
    if failure == 'stale':
        request = replace(request, expected_reference_fingerprint='0' * 64)
    elif failure == 'permission':
        permission = Permission.query.filter_by(key=CREDENTIAL_USE_PERMISSION).one()
        RolePermission.query.filter_by(permission_id=permission.id).delete()
        db.session.commit()
    else:
        original = scoped_grants.stage_operational_activity

        def fail_after_stage(**kwargs):
            original(**kwargs)
            db.session.flush()
            raise scoped_grants.ScopedGrantRejected('injected audit failure')

        monkeypatch.setattr(scoped_grants, 'stage_operational_activity', fail_after_stage)
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        credential_grants.request_automation_credential_grant(
            actor_user_id=checker,
            principal_user_id=actor,
            intent=request,
            validity=validity,
            reason_code='operational_access',
        )
    assert AutomationCredentialScopeTarget.query.count() == 0
    assert ScopeAccessPolicy.query.count() == 1
    assert Notification.query.count() == 1


def _seed_revocable_trust(binding_store):
    actor, checker, intent = binding_store
    service.record_host_access_reference(actor_id=actor, intent=intent)
    role = db.session.get(User, actor).role_record
    for key in ('roles.manage', 'users.manage'):
        permission = Permission(key=key, module=key.split('.')[0], action=key.split('.')[1])
        db.session.add(permission)
        db.session.flush()
        db.session.add(RolePermission(role_id=role.id, permission_id=permission.id))
    binding = AutomationHostAccessBinding.query.one()
    assignment = AutomationInventoryAssignment.query.one()
    now = datetime.now(UTC)
    # Synthetic historical row, not an independently verified live host.
    record = AutomationHostTrustRevision(
        assignment_id=assignment.id,
        revision_number=1,
        lifecycle_status='active',
        host_revision=binding.host_revision,
        reference_fingerprint=binding.reference_fingerprint,
        address=assignment.host.address,
        ssh_port=assignment.host.ssh_port,
        algorithm='ssh-ed25519',
        public_key='fixture-public-key-not-operational',
        host_key_digest=binding.host_key_digest,
        source_kind='independent_console',
        evidence_ref='sha256:' + 'c' * 64,
        requested_by_user_id=actor,
        verified_by_user_id=checker,
        verified_at=now - timedelta(hours=3),
        effective_until=now - timedelta(hours=1),
        recorded_at=now - timedelta(hours=2),
        recorded_by_user_id=checker,
    )
    db.session.add(record)
    assignment.enabled = False
    db.session.commit()
    return actor, checker, assignment.id, intent.connection_id


def test_revoke_expired_disabled_trust_preserves_history_and_audit(binding_store):
    actor, checker, assignment_id, connection_id = _seed_revocable_trust(binding_store)
    result = ssh_trust_lifecycle.revoke_host_trust(
        actor_id=checker, connection_id=connection_id, assignment_id=assignment_id, expected_revision=1
    )
    db.session.remove()
    rows = AutomationHostTrustRevision.query.order_by(AutomationHostTrustRevision.revision_number).all()
    assert result == 2
    assert [row.lifecycle_status for row in rows] == ['active', 'revoked']
    assert rows[0].recorded_by_user_id == checker
    assert rows[1].requested_by_user_id == actor
    assert rows[1].evidence_ref == rows[0].evidence_ref
    assert rows[1].public_key == rows[0].public_key
    assert ssh_trust_lifecycle.latest_host_trust_revision(assignment_id).lifecycle_status == 'revoked'
    audit = Notification.query.filter_by(event_type='automation_host_trust_revoked').one()
    assert audit.actor_key == f'user:{checker}'
    for value in (rows[0].address, rows[0].public_key, rows[0].evidence_ref, rows[0].host_key_digest):
        assert value not in str(audit.metadata_json)
    with pytest.raises(ssh_trust_lifecycle.SSHTrustTransitionDenied):
        ssh_trust_lifecycle.revoke_host_trust(
            actor_id=checker, connection_id=connection_id, assignment_id=assignment_id, expected_revision=2
        )
    assert AutomationHostTrustRevision.query.count() == 2
    assert Notification.query.count() == 2


@pytest.mark.parametrize('failure', ['foreign_connection', 'stale', 'unauthorized', 'audit'])
def test_revoke_host_trust_denial_leaves_history_unchanged(binding_store, monkeypatch, failure):
    _, checker, assignment_id, connection_id = _seed_revocable_trust(binding_store)
    expected_revision = 1
    if failure == 'foreign_connection':
        connection_id = IntegrationInstance.query.filter_by(provider_key='vault').one().id
    elif failure == 'stale':
        expected_revision = 2
    elif failure == 'unauthorized':
        permission = Permission.query.filter_by(key='roles.manage').one()
        RolePermission.query.filter_by(permission_id=permission.id).delete()
        db.session.commit()
    else:
        original = ssh_trust_lifecycle.stage_operational_activity

        def fail_after_stage(**kwargs):
            original(**kwargs)
            db.session.flush()
            raise RuntimeError('fixture audit failure')

        monkeypatch.setattr(ssh_trust_lifecycle, 'stage_operational_activity', fail_after_stage)
    with pytest.raises((ssh_trust_lifecycle.SSHTrustTransitionDenied, scoped_grants.ScopedGrantRejected, RuntimeError)):
        ssh_trust_lifecycle.revoke_host_trust(
            actor_id=checker,
            connection_id=connection_id,
            assignment_id=assignment_id,
            expected_revision=expected_revision,
        )
    assert AutomationHostTrustRevision.query.one().lifecycle_status == 'active'
    assert Notification.query.count() == 1


def test_local_openbao_binding_uses_exact_scope_and_deployment(binding_store, monkeypatch):
    actor, checker, intent = binding_store
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT', 'laboratory')
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', 'kv')
    now = datetime.now(UTC)
    source = IntegrationInstance(
        integration_type='secrets_pki',
        provider_key='openbao',
        adapter_key='openbao_http_v1',
        name='Fixture OpenBao',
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
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', str(source.id))
    identity = _secret_records(source, now)
    policy = ScopeAccessPolicy(
        principal_user_id=actor,
        permission_key='secrets_pki.view',
        integration_instance_id=source.id,
        scope_level='openbao_mount',
        provider_namespace='',
        mount='kv',
        current_revision=1,
    )
    db.session.add(policy)
    db.session.flush()
    db.session.add(
        ScopeAccessPolicyRevision(
            policy_id=policy.id,
            revision_number=1,
            lifecycle_status='active',
            effective_from=now - timedelta(minutes=1),
            effective_until=now + timedelta(minutes=30),
            requested_by_user_id=actor,
            approved_by_user_id=checker,
            approved_at=now,
            change_reason='fixture-only',
        )
    )
    db.session.commit()
    selected = replace(intent, scope_ref=policy.id, secret_identity_id=identity.id)
    with pytest.raises(service.HostAccessBindingDenied):
        service.record_host_access_reference(actor_id=actor, intent=replace(intent, scope_ref=policy.id))
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT', 'testing')
    with pytest.raises(service.HostAccessBindingDenied):
        service.record_host_access_reference(actor_id=actor, intent=selected)
    _assert_no_writes()
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT', 'laboratory')
    review = service.record_host_access_reference(actor_id=actor, intent=selected)
    binding = AutomationHostAccessBinding.query.one()
    representation = db.session.get(SecretProviderRepresentation, binding.secret_representation_id)
    assert representation.provider_key == 'openbao'
    assert review.execution_authorized is False
    assert review.ssh_trust_verified is False
    assert binding.reference_fingerprint == review.fingerprint
    assert Notification.query.count() == 1


def test_credential_evidence_requires_current_issuer_and_provider_created_time(binding_store):
    actor, checker, request, validity = _credential_request(binding_store)
    policy = credential_grants.request_automation_credential_grant(
        actor_user_id=checker,
        principal_user_id=actor,
        intent=request,
        validity=validity,
        reason_code='operational_access',
    )
    target = db.session.get(AutomationCredentialScopeTarget, policy.id)
    assert target is not None
    assert exact_credential_target_current(policy, target, now=datetime.now(UTC))
    assert resolve_current_credential_evidence(policy, target, now=datetime.now(UTC)) is None
    version = SecretVersionObservation.query.one()
    version.provider_created_time = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    db.session.commit()
    assert resolve_current_credential_evidence(policy, target, now=datetime.now(UTC)) is None
    assert policy.current_revision == 1
    assert policy.revisions[0].lifecycle_status == 'draft'
    assert SecretCredentialIssuerRevision.query.count() == 0


def _activation_draft(store):
    actor, maker, request, validity = _credential_request(store)
    role = db.session.get(User, actor).role_record
    checker = User(
        username='activation-checker', email='activation-checker@test.invalid', role_id=role.id, is_super_admin=True
    )
    db.session.add(checker)
    db.session.flush()
    checker_id = checker.id
    db.session.commit()
    policy = credential_grants.request_automation_credential_grant(
        actor_user_id=maker,
        principal_user_id=actor,
        intent=request,
        validity=validity,
        reason_code='operational_access',
    )
    policy_id = policy.id
    db.session.remove()
    return actor, maker, checker_id, policy_id, validity


def _disable_preparation_connection(policy_id):
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    connection = db.session.get(IntegrationInstance, target.ansible_connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    db.session.commit()
    db.session.remove()


def test_local_activation_is_disabled_without_postgresql_and_explicit_opt_in(binding_store):
    with pytest.raises(security_review.AutomationSecurityReviewDenied):
        credential_grants.approve_automation_credential_grant(
            policy_id='fixture', approver_user_id=binding_store[1], expected_revision=1
        )
    with pytest.raises(security_review.AutomationSecurityReviewDenied):
        ssh_trust_lifecycle.activate_host_console_trust(
            policy_id='fixture',
            requester_id=binding_store[0],
            verifier_id=binding_store[1],
            expected_revision=0,
        )


@pytest.mark.parametrize('source_only', [False, True])
def test_credential_activation_and_revocation_use_canonical_revisions(activation_store, monkeypatch, source_only):
    actor, maker, checker, policy_id, validity = _activation_draft(activation_store)
    if source_only:
        _disable_preparation_connection(policy_id)
    approve = (
        credential_grants.approve_source_only_credential_grant
        if source_only
        else credential_grants.approve_automation_credential_grant
    )
    reader = (
        credential_grants.review_source_only_credential_grant
        if source_only
        else credential_grants.review_current_credential_grant
    )
    proof_reader = 'resolve_source_only_credential_evidence' if source_only else 'resolve_current_credential_evidence'
    if source_only:
        with pytest.raises(scoped_grants.ScopedGrantRejected):
            approve(policy_id=policy_id, approver_user_id=checker, expected_revision=1)
    now = datetime.now(UTC)
    proof = TypedCredentialEvidence('a' * 64, now - timedelta(seconds=1), validity.effective_until)
    monkeypatch.setattr(credential_grants, proof_reader, lambda *args, **kwargs: proof)
    for forbidden in (maker, actor):
        with pytest.raises(scoped_grants.ScopedGrantRejected):
            approve(policy_id=policy_id, approver_user_id=forbidden, expected_revision=1)
    assert approve(policy_id=policy_id, approver_user_id=checker, expected_revision=1) == 2
    policy = db.session.get(ScopeAccessPolicy, policy_id)
    assert policy.current_revision == 2
    assert policy.revisions[-1].credential_evidence_ref == proof.evidence_ref
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    connection_id, assignment_id = target.ansible_connection_id, target.assignment_id
    decision = reader(
        actor_user_id=actor, connection_id=connection_id, assignment_id=assignment_id, now=datetime.now(UTC)
    )
    assert decision is not None
    assert decision.policy_id == policy_id
    assert decision.revision == 2
    if source_only:
        assert (
            credential_grants.review_current_credential_grant(
                actor_user_id=actor, connection_id=connection_id, assignment_id=assignment_id, now=datetime.now(UTC)
            )
            is None
        )
        assert db.session.get(IntegrationInstance, connection_id).enabled is False
    db.session.rollback()
    monkeypatch.setattr(
        credential_grants,
        proof_reader,
        lambda *args, **kwargs: replace(proof, evidence_ref='b' * 64),
    )
    assert (
        reader(actor_user_id=actor, connection_id=connection_id, assignment_id=assignment_id, now=datetime.now(UTC))
        is None
    )
    db.session.rollback()
    scoped_grants.revoke_scope_grant(policy_id=policy_id, actor_user_id=checker, expected_revision=2)
    assert (
        reader(actor_user_id=actor, connection_id=connection_id, assignment_id=assignment_id, now=datetime.now(UTC))
        is None
    )
    assert db.session.get(ScopeAccessPolicy, policy_id).current_revision == 3


def test_credential_activation_audit_failure_rolls_back(activation_store, monkeypatch):
    _, _, checker, policy_id, validity = _activation_draft(activation_store)
    proof = TypedCredentialEvidence('a' * 64, datetime.now(UTC) - timedelta(seconds=1), validity.effective_until)
    monkeypatch.setattr(credential_grants, 'resolve_current_credential_evidence', lambda *args, **kwargs: proof)
    original = credential_grants.stage_operational_activity

    def fail_after_stage(**kwargs):
        original(**kwargs)
        db.session.flush()
        raise RuntimeError('injected audit failure')

    monkeypatch.setattr(credential_grants, 'stage_operational_activity', fail_after_stage)
    with pytest.raises(RuntimeError):
        credential_grants.approve_automation_credential_grant(
            policy_id=policy_id, approver_user_id=checker, expected_revision=1
        )
    policy = db.session.get(ScopeAccessPolicy, policy_id)
    assert policy.current_revision == 1
    assert len(policy.revisions) == 1
    assert Notification.query.filter_by(event_type='access_scope_grant_approved').count() == 0


@pytest.mark.parametrize('source_only', [False, True])
def test_signed_console_activation_and_revocation(activation_store, monkeypatch, source_only):
    actor, maker, intent = activation_store
    key = Ed25519PrivateKey.generate().public_key()
    public_key = key.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode('ascii')
    digest = 'sha256:' + sha256(base64.b64decode(public_key.split(' ')[1])).hexdigest()
    actor, maker, checker, policy_id, validity = _activation_draft(
        (actor, maker, replace(intent, host_key_digest=digest))
    )
    if source_only:
        _disable_preparation_connection(policy_id)
    activate = (
        ssh_trust_lifecycle.record_source_only_console_trust
        if source_only
        else ssh_trust_lifecycle.activate_host_console_trust
    )
    trust_reader = (
        ssh_trust_lifecycle.review_source_only_console_trust
        if source_only
        else ssh_trust_lifecycle.review_current_console_trust
    )
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    assignment = db.session.get(AutomationInventoryAssignment, target.assignment_id)
    binding = db.session.get(AutomationHostAccessBinding, assignment.id)
    selected = ssh_trust_authority.console_target(
        assignment, binding, revision_number=1, requester_id=maker, verifier_id=checker
    )
    assert selected is not None
    root = Ed25519PrivateKey.generate()
    now = datetime.now(UTC)
    payload = {
        'schema': 'kaori.automation.ssh_console_evidence.v1',
        'state': 'active',
        'target': asdict(selected),
        'source_kind': 'independent_console',
        'console_asset_ref': 'c' * 64,
        'public_key': public_key,
        'verified_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=10)).isoformat(),
    }
    files = {
        'root.pub': root.public_key().public_bytes_raw().hex().encode('ascii'),
        ssh_trust_authority.console_evidence_name(selected): canonical_statement(
            {'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()}
        ),
    }
    monkeypatch.setattr(ssh_trust_authority, '_read_console_file', files.get)
    db.session.remove()
    if source_only:
        with pytest.raises(ssh_trust_lifecycle.SSHTrustTransitionDenied):
            ssh_trust_lifecycle.activate_host_console_trust(
                policy_id=policy_id, requester_id=maker, verifier_id=checker, expected_revision=0
            )
    with pytest.raises(ssh_trust_lifecycle.SSHTrustTransitionDenied):
        activate(policy_id=policy_id, requester_id=maker, verifier_id=actor, expected_revision=0)
    original = ssh_trust_lifecycle.stage_operational_activity

    def fail_after_stage(**kwargs):
        original(**kwargs)
        db.session.flush()
        raise RuntimeError('injected trust audit failure')

    monkeypatch.setattr(ssh_trust_lifecycle, 'stage_operational_activity', fail_after_stage)
    with pytest.raises(RuntimeError):
        activate(policy_id=policy_id, requester_id=maker, verifier_id=checker, expected_revision=0)
    assert AutomationHostTrustRevision.query.count() == 0
    assert Notification.query.filter_by(event_type='automation_host_trust_activated').count() == 0
    db.session.rollback()
    monkeypatch.setattr(ssh_trust_lifecycle, 'stage_operational_activity', original)
    assert activate(policy_id=policy_id, requester_id=maker, verifier_id=checker, expected_revision=0) == 1
    policy = db.session.get(ScopeAccessPolicy, policy_id)
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    assert trust_reader(policy, target, now=datetime.now(UTC)) is not None
    if source_only:
        assert ssh_trust_lifecycle.review_current_console_trust(policy, target, now=datetime.now(UTC)) is None
    access_args = {
        'actor_user_id': actor,
        'connection_id': selected.connection_id,
        'assignment_id': selected.assignment_id,
    }
    assert review_remote_access_evidence(**access_args, now=datetime.now(UTC)) is None
    db.session.rollback()
    proof = TypedCredentialEvidence('a' * 64, now - timedelta(seconds=1), validity.effective_until)
    if source_only:
        # Stub only the independently issued typed proof; preserve the real
        # exact disabled reference selector and signed console reader.
        monkeypatch.setattr(
            credential_evidence, '_resolve_qualified_credential_evidence', lambda *args, **kwargs: proof
        )
        target = db.session.get(AutomationCredentialScopeTarget, policy_id)
        draft_intent = credential_grants.CredentialGrantIntent(
            connection_id=target.ansible_connection_id,
            host_id=target.host_id,
            expected_host_revision=target.host_revision,
            expected_reference_fingerprint=target.reference_fingerprint,
        )
        db.session.rollback()
        credential_grants.request_remote_credential_grant_draft(
            actor_user_id=maker,
            principal_user_id=actor,
            intent=draft_intent,
            validity=validity,
            reason_code='operational_access',
            allow_source_only_preparation=True,
        )
        db.session.remove()
    else:
        monkeypatch.setattr(credential_grants, 'resolve_current_credential_evidence', lambda *args, **kwargs: proof)
    approve = (
        credential_grants.approve_source_only_credential_grant
        if source_only
        else credential_grants.approve_automation_credential_grant
    )
    assert approve(policy_id=policy_id, approver_user_id=checker, expected_revision=1) == 2
    review_at = datetime.now(UTC)
    grant_reader = (
        credential_grants.review_source_only_credential_grant
        if source_only
        else credential_grants.review_current_credential_grant
    )
    grant = grant_reader(**access_args, now=review_at)
    assert grant is not None
    assert grant.policy_id == policy_id
    assert grant.revision == 2
    policy = db.session.get(ScopeAccessPolicy, policy_id)
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    assert trust_reader(policy, target, now=review_at) is not None
    # Preparation has the separate remote draft; enabled-only readers still
    # deny both paths on the disabled connection.
    assert credential_grants.review_remote_credential_draft(**access_args, now=review_at) is None
    assert review_remote_access_evidence(**access_args, now=review_at) is None
    prepared = review_source_only_access_preparation(**access_args, now=review_at)
    if source_only:
        assert prepared is not None
        assert prepared.execution_authorized is False
        assert db.session.get(IntegrationInstance, selected.connection_id).enabled is False
    else:
        assert prepared is None
    db.session.rollback()
    with pytest.raises(ssh_trust_lifecycle.SSHTrustTransitionDenied):
        activate(policy_id=policy_id, requester_id=maker, verifier_id=checker, expected_revision=0)
    assert (
        ssh_trust_lifecycle.revoke_host_trust(
            actor_id=checker,
            connection_id=selected.connection_id,
            assignment_id=selected.assignment_id,
            expected_revision=1,
        )
        == 2
    )
    policy = db.session.get(ScopeAccessPolicy, policy_id)
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    assert trust_reader(policy, target, now=datetime.now(UTC)) is None
    assert review_source_only_access_preparation(**access_args, now=datetime.now(UTC)) is None
    assert review_remote_access_evidence(**access_args, now=datetime.now(UTC)) is None
    assert Notification.query.filter_by(event_type='automation_host_trust_activated').count() == 1


def test_remote_target_review_requires_all_three_current_member_evidence(binding_store, monkeypatch):
    actor, _, _ = binding_store
    connection, assignments = _record_pilot(binding_store)
    now = datetime.now(UTC)
    # The inventory readback and individual grants are synthetic here; the
    # canonical inventory membership, role and endpoint checks are real DB reads.
    receipt = InventoryReceiptReview(
        'historical_aligned',
        'Fixture historical evidence',
        fingerprint='a' * 64,
        parser_verified=True,
    )
    monkeypatch.setattr(remote_preflight_target, 'committed_inventory_receipt_review', lambda connection: receipt)
    proofs = {
        assignment.id: RemoteAccessEvidence(f'{assignment.id:064x}', now + timedelta(minutes=5))
        for assignment in assignments
    }

    def access(*, actor_user_id, connection_id, assignment_id, now):
        assert actor_user_id == actor
        assert connection_id == connection.id
        return proofs.get(assignment_id)

    monkeypatch.setattr(remote_preflight_target, 'review_remote_access_evidence', access)

    def review():
        return remote_preflight_target.review_remote_preflight_target(
            actor_id=actor, connection_id=connection.id, now=now
        )

    result = review()
    assert result is not None
    assert len(result.targets) == 3
    assert result.expires_at == now + timedelta(minutes=5)
    assert result.execution_authorized is False
    member = assignments[0].id
    original = proofs[member]
    del proofs[member]
    assert review() is None
    proofs[member] = replace(original, fingerprint='c' * 64)
    changed = review()
    assert changed is not None
    assert changed.access_fingerprint != result.access_fingerprint
    proofs[member] = replace(original, expires_at=now)
    assert review() is None
    proofs[member] = original
    assignments[0].role = 'worker' if assignments[0].role == 'control_plane' else 'control_plane'
    db.session.commit()
    assert review() is None


def test_remote_credential_draft_is_distinct_and_never_active(binding_store, monkeypatch):
    actor, checker, request, validity = _credential_request(binding_store)
    kwargs = {
        'actor_user_id': checker,
        'principal_user_id': actor,
        'intent': request,
        'validity': validity,
        'reason_code': 'operational_access',
    }
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        credential_grants.request_remote_credential_grant_draft(**kwargs)
    monkeypatch.setattr(credential_grants, 'local_security_review_enabled', lambda: True)
    policy = credential_grants.request_remote_credential_grant_draft(**kwargs)
    target = db.session.get(AutomationCredentialScopeTarget, policy.id)
    assert target is not None
    assert target.source_revision == REMOTE_CANDIDATE_SHA
    assert target.operation_key == REMOTE_PLAYBOOK
    assert policy.revisions[0].lifecycle_status == 'draft'
    assert exact_remote_credential_draft_current(policy, target, now=datetime.now(UTC))
    assert not exact_credential_target_current(policy, target, now=datetime.now(UTC))
    assert resolve_current_credential_evidence(policy, target, now=datetime.now(UTC)) is None
    assert (
        credential_grants.review_current_credential_grant(
            actor_user_id=actor,
            connection_id=target.ansible_connection_id,
            assignment_id=target.assignment_id,
            now=datetime.now(UTC),
        )
        is None
    )


def test_remote_draft_cannot_be_activated_by_existing_approval_writer(activation_store, monkeypatch):
    actor, maker, request, validity = _credential_request(activation_store)
    role = db.session.get(User, actor).role_record
    checker = User(username='remote-checker', email='remote-checker@test.invalid', role_id=role.id)
    db.session.add(checker)
    db.session.flush()
    checker_id = checker.id
    db.session.commit()
    policy = credential_grants.request_remote_credential_grant_draft(
        actor_user_id=maker,
        principal_user_id=actor,
        intent=request,
        validity=validity,
        reason_code='operational_access',
    )
    policy_id = policy.id
    db.session.remove()
    monkeypatch.setattr(
        credential_grants,
        'resolve_current_credential_evidence',
        lambda *args, **kwargs: pytest.fail('Remote candidate must not reach typed approval'),
    )
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        credential_grants.approve_automation_credential_grant(
            policy_id=policy_id,
            approver_user_id=checker_id,
            expected_revision=1,
        )
    persisted = db.session.get(ScopeAccessPolicy, policy_id)
    assert persisted.current_revision == 1
    assert persisted.revisions[0].lifecycle_status == 'draft'


@pytest.mark.parametrize('store_fixture', ['binding_store', 'activation_store'])
@pytest.mark.parametrize('remote', [False, True])
def test_source_only_credential_draft_persists_without_authority(request, monkeypatch, store_fixture, remote):
    store = request.getfixturevalue(store_fixture)
    actor, checker, intent, validity = _credential_request(store)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
    if store_fixture == 'binding_store':
        # Exercise real SQLite persistence separately from the PostgreSQL
        # transaction gate, which the activation_store cases exercise intact.
        monkeypatch.setattr(credential_grants, 'begin_security_review_transaction', lambda: None)
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    db.session.commit()
    db.session.remove()
    writer = (
        credential_grants.request_remote_credential_grant_draft
        if remote
        else credential_grants.request_automation_credential_grant
    )
    kwargs = {
        'actor_user_id': checker,
        'principal_user_id': actor,
        'intent': intent,
        'validity': validity,
        'reason_code': 'operational_access',
    }
    with pytest.raises(scoped_grants.ScopedGrantRejected):
        writer(**kwargs)
    assert AutomationCredentialScopeTarget.query.count() == 0
    assert Notification.query.count() == 1
    db.session.remove()
    policy = writer(**kwargs, allow_source_only_preparation=True)
    policy_id = policy.id
    db.session.remove()
    with pytest.raises(scoped_grants.ScopedGrantRejected, match='overlapping'):
        writer(**kwargs, allow_source_only_preparation=True)
    policy = db.session.get(ScopeAccessPolicy, policy_id)
    target = db.session.get(AutomationCredentialScopeTarget, policy.id)
    assert target is not None
    assert policy.current_revision == 1
    assert policy.revisions[0].lifecycle_status == 'draft'
    assert policy.revisions[0].approved_by_user_id is None
    assert target.reference_fingerprint == intent.expected_reference_fingerprint
    assert target.source_revision == (REMOTE_CANDIDATE_SHA if remote else SOURCE_CANDIDATE_SHA)
    assert target.operation_key == (REMOTE_PLAYBOOK if remote else READ_ONLY_FACTS_OPERATION)
    # Inventory receipt review eagerly loads the same assignments and retains
    # them in the identity map before credential qualification.
    assignment = (
        AutomationInventoryAssignment.query.options(joinedload(AutomationInventoryAssignment.host))
        .filter_by(id=target.assignment_id)
        .one()
    )
    assert assignment.host.id == target.host_id
    assert exact_source_only_credential_draft_current(policy, target, now=datetime.now(UTC), remote_candidate=remote)
    assert not exact_credential_target_current(policy, target, now=datetime.now(UTC))
    assert not exact_remote_credential_draft_current(policy, target, now=datetime.now(UTC))
    assert resolve_current_credential_evidence(policy, target, now=datetime.now(UTC)) is None
    assert db.session.get(IntegrationInstance, intent.connection_id).enabled is False
    assert SecretCredentialIssuerRevision.query.count() == 0
    assert AutomationHostTrustRevision.query.count() == 0
    assert Notification.query.filter_by(event_type='access_scope_grant_requested').count() == 1


def test_pilot_access_progress_reads_committed_records_without_granting_authority(binding_store):
    from app.infrastructure_automation.pilot_access_progress import committed_pilot_access_progress

    connection, assignments = _record_pilot(binding_store)
    actor, checker, _ = binding_store
    result = committed_pilot_access_progress(connection, actor_id=actor)
    assert result is not None
    assert result['reference_count'] == 3
    assert len(result['rows']) == 3
    assert all(row['reference'] == 'Recorded' for row in result['rows'])
    assert all(row['local_grant'] == row['remote_grant'] == 'No Current Record' for row in result['rows'])
    assert all(row['trust'] == 'No Record' for row in result['rows'])
    assert result['execution_authorized'] is False
    assert set(result['rows'][0]) == {'name', 'role', 'reference', 'local_grant', 'remote_grant', 'trust'}
    other = committed_pilot_access_progress(connection, actor_id=checker)
    assert other is not None and other['reference_count'] == 3
    assignments[0].host.address = '10.0.0.99'
    db.session.commit()
    changed = committed_pilot_access_progress(connection, actor_id=actor)
    assert changed is not None and changed['reference_count'] == 2


def test_pilot_access_grant_record_is_principal_and_operation_scoped(binding_store):
    from app.infrastructure_automation.pilot_access_progress import _grant_record

    actor, checker, intent, validity = _credential_request(binding_store)
    policy = credential_grants.request_automation_credential_grant(
        actor_user_id=checker,
        principal_user_id=actor,
        intent=intent,
        validity=validity,
        reason_code='operational_access',
    )
    binding = AutomationHostAccessBinding.query.one()
    kwargs = {
        'connection_id': intent.connection_id,
        'host_id': intent.host_id,
        'source': SOURCE_CANDIDATE_SHA,
        'operation': READ_ONLY_FACTS_OPERATION,
        'now': datetime.now(UTC),
    }
    assert _grant_record(binding, actor_id=actor, **kwargs) == 'Draft Recorded'
    assert _grant_record(binding, actor_id=checker, **kwargs) == 'No Current Record'
    remote = dict(kwargs, source=REMOTE_CANDIDATE_SHA, operation=REMOTE_PLAYBOOK)
    expired = dict(kwargs, now=validity.effective_until + timedelta(seconds=1))
    assert _grant_record(binding, actor_id=actor, **remote) == 'No Current Record'
    assert _grant_record(binding, actor_id=actor, **expired) == 'No Current Record'
    assert policy.revisions[0].lifecycle_status == 'draft'


@pytest.mark.parametrize('remote', [False, True])
@pytest.mark.parametrize('store_fixture', ['binding_store', 'activation_store'])
@pytest.mark.parametrize('duration', [None, 15, 30, 60])
def test_authenticated_pilot_draft_handler_records_exact_self_scope(
    request, monkeypatch, remote, store_fixture, duration
):
    from inspect import unwrap
    from types import SimpleNamespace
    from uuid import UUID

    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import host_routes
    from app.infrastructure_automation.pilot_access_progress import draft_selection_guard

    store = request.getfixturevalue(store_fixture)
    actor, _, intent, _ = _credential_request(store)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', False)
    if store_fixture == 'binding_store':
        monkeypatch.setattr(credential_grants, 'begin_security_review_transaction', lambda: None)
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    db.session.commit()
    binding = AutomationHostAccessBinding.query.one()
    guard = draft_selection_guard(binding, actor_id=actor, connection_id=intent.connection_id, host_id=intent.host_id)
    db.session.remove()
    monkeypatch.setattr(host_routes, 'current_user', SimpleNamespace(id=actor))
    monkeypatch.setattr(host_routes, 'url_for', lambda *args, **kwargs: '/plans')
    feedback = []
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **kwargs: feedback.append(kwargs))
    handler = unwrap(host_routes.credential_draft)
    data = {'operation': 'remote' if remote else 'local', 'guard': guard}
    if duration is not None:
        data['validity_minutes'] = str(duration)
    for rejected, status in (
        ({**data, 'validity_minutes': '120'}, 400),
        ({**data, 'operation': 'provision'}, 400),
        ({**data, 'guard': '0' * 64}, 409),
    ):
        with current_app.test_request_context('/credential-draft', method='POST', data=rejected):
            with pytest.raises(HTTPException) as denial:
                handler(intent.connection_id, UUID(intent.host_id))
            assert denial.value.code == status
        db.session.rollback()
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', True)
    with current_app.test_request_context('/credential-draft', method='POST', data=data):
        with pytest.raises(HTTPException) as denial:
            handler(intent.connection_id, UUID(intent.host_id))
        assert denial.value.code == 400
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '0')
    with current_app.test_request_context('/credential-draft', method='POST', data=data):
        with pytest.raises(HTTPException) as denial:
            handler(intent.connection_id, UUID(intent.host_id))
        assert denial.value.code == 404
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    assert AutomationCredentialScopeTarget.query.count() == 0
    db.session.rollback()
    with current_app.test_request_context('/credential-draft', method='POST', data=data):
        response = handler(intent.connection_id, UUID(intent.host_id))
    assert response.status_code == 302
    assert feedback[-1]['status'] == 'success'
    assert feedback[-1]['message'] == (
        'Remote draft recorded.' if remote else 'Local draft awaits independent Super Admin review in Work Inbox.'
    )
    target = AutomationCredentialScopeTarget.query.one()
    policy = db.session.get(ScopeAccessPolicy, target.policy_id)
    assert policy.principal_user_id == actor
    assert policy.revisions[0].requested_by_user_id == actor
    assert policy.revisions[0].lifecycle_status == 'draft'
    assert policy.revisions[0].approved_by_user_id is None
    assert policy.revisions[0].effective_until - policy.revisions[0].effective_from == timedelta(minutes=duration or 60)
    assert target.source_revision == (REMOTE_CANDIDATE_SHA if remote else SOURCE_CANDIDATE_SHA)
    assert target.operation_key == (REMOTE_PLAYBOOK if remote else READ_ONLY_FACTS_OPERATION)
    assert Notification.query.filter_by(event_type='access_scope_grant_requested').count() == 1
    assert SecretCredentialIssuerRevision.query.count() == AutomationHostTrustRevision.query.count() == 0
    assert db.session.get(IntegrationInstance, intent.connection_id).enabled is False


def test_local_access_checker_rejects_self_stale_csrf_and_unfresh_requests(binding_store, monkeypatch):
    from inspect import unwrap
    from types import SimpleNamespace

    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import host_routes

    actor, _, intent, validity = _credential_request(binding_store)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    monkeypatch.setitem(current_app.config, 'APP_ENV', 'development')
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(credential_grants, 'begin_security_review_transaction', lambda: None)
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    db.session.commit()
    checker_id = binding_store[1]
    policy = credential_grants.request_automation_credential_grant(
        actor_user_id=actor,
        principal_user_id=actor,
        intent=intent,
        validity=validity,
        reason_code='operational_access',
        allow_source_only_preparation=True,
    )
    policy_id = policy.id
    db.session.remove()
    calls = []
    checker = SimpleNamespace(
        id=checker_id,
        auth_session_issued_at=datetime.now(UTC),
        is_active=True,
        is_super_admin=True,
        auth_source='database',
        role_record=SimpleNamespace(
            is_active=True,
            permission_keys=lambda: {
                'integrations.manage',
                'inventory.view',
                'secrets_pki.view',
                'roles.manage',
                'users.manage',
            },
        ),
    )
    monkeypatch.setattr(host_routes, 'current_user', checker)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(host_routes, 'approve_source_only_credential_grant', lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(
        host_routes, 'record_source_only_console_trust', lambda **kwargs: pytest.fail('Trust writer reached')
    )
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **kwargs: None)
    monkeypatch.setattr(host_routes, 'url_for', lambda *args, **kwargs: '/checker')
    handler = unwrap(host_routes.access_checker)
    data = {'operation': 'approve', 'policy_id': policy_id, 'revision': '1', 'trust_revision': '0'}

    def reject(values, status):
        with current_app.test_request_context('/checker', method='POST', data=values):
            with pytest.raises(HTTPException) as denial:
                handler(intent.connection_id)
            assert denial.value.code == status
        db.session.rollback()

    reject({**data, 'revision': '2'}, 409)
    reject({**data, 'operation': 'trust'}, 409)
    reject({**data, 'operation': 'execute'}, 400)
    checker.id = actor
    reject(data, 409)
    checker.id = checker_id
    checker.auth_session_issued_at = datetime.now(UTC) - timedelta(minutes=10)
    with current_app.test_request_context('/checker', method='POST', data=data):
        response = handler(intent.connection_id)
        assert response.status_code == 303 and response.location == '/checker'
    assert not calls
    checker.auth_session_issued_at = datetime.now(UTC)
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', True)
    reject(data, 400)
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '0')
    reject(data, 404)
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    assert calls == []
    with current_app.test_request_context('/checker', method='POST', data={**data, 'verifier_id': str(actor)}):
        response = handler(intent.connection_id)
    assert response.status_code == 302
    assert calls == [{'policy_id': policy_id, 'approver_user_id': checker_id, 'expected_revision': 1}]
    assert db.session.get(ScopeAccessPolicy, policy_id).current_revision == 1
    assert db.session.get(IntegrationInstance, intent.connection_id).enabled is False


def _expired_console_renewal_fixture(activation_store):
    actor, maker, intent = activation_store
    key = Ed25519PrivateKey.generate().public_key()
    public = key.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode('ascii')
    digest = 'sha256:' + sha256(base64.b64decode(public.split(' ')[1])).hexdigest()
    actor, maker, checker, policy_id, _ = _activation_draft((actor, maker, replace(intent, host_key_digest=digest)))
    _disable_preparation_connection(policy_id)
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    assignment = db.session.get(AutomationInventoryAssignment, target.assignment_id)
    binding = db.session.get(AutomationHostAccessBinding, assignment.id)
    now = datetime.now(UTC)
    binding.recorded_at = now - timedelta(minutes=30)
    record = AutomationHostTrustRevision(
        assignment_id=assignment.id,
        revision_number=1,
        lifecycle_status='active',
        host_revision=binding.host_revision,
        reference_fingerprint=binding.reference_fingerprint,
        address=assignment.host.address,
        ssh_port=assignment.host.ssh_port,
        algorithm='ssh-ed25519',
        public_key=public,
        host_key_digest=digest,
        source_kind='independent_console',
        evidence_ref='sha256:' + 'a' * 64,
        requested_by_user_id=maker,
        verified_by_user_id=checker,
        recorded_by_user_id=checker,
        verified_at=now - timedelta(minutes=20),
        recorded_at=now - timedelta(minutes=19),
        effective_until=now - timedelta(minutes=1),
    )
    db.session.add(record)
    db.session.commit()
    result = actor, maker, checker, target.assignment_id, target.ansible_connection_id
    db.session.remove()
    return result


def test_expired_console_renewal_appends_only_revocation_without_current_credential(activation_store):
    actor, maker, checker, assignment_id, connection_id = _expired_console_renewal_fixture(activation_store)
    assert (
        ssh_trust_lifecycle.revoke_host_trust(
            actor_id=checker,
            connection_id=connection_id,
            assignment_id=assignment_id,
            expected_revision=1,
            expired_console_renewal=True,
        )
        == 2
    )
    rows = AutomationHostTrustRevision.query.order_by(AutomationHostTrustRevision.revision_number).all()
    assert [row.lifecycle_status for row in rows] == ['active', 'revoked']
    assert rows[0].effective_until == rows[1].effective_until
    assert rows[0].evidence_ref == rows[1].evidence_ref
    assert rows[0].public_key == rows[1].public_key
    assert (
        ScopeAccessPolicyRevision.query.join(
            AutomationCredentialScopeTarget,
            AutomationCredentialScopeTarget.policy_id == ScopeAccessPolicyRevision.policy_id,
        )
        .filter(ScopeAccessPolicyRevision.lifecycle_status == 'active')
        .count()
        == 0
    )
    audit = Notification.query.filter_by(event_type='automation_host_trust_revoked').one()
    assert audit.metadata_json['renewal_preparation'] is True
    assert audit.metadata_json['execution_authorized'] is False


@pytest.mark.parametrize(
    'failure', ['unexpired', 'stale', 'self', 'foreign', 'non_super', 'permissions', 'revoked', 'audit']
)
def test_expired_console_renewal_denies_without_mutating_history(activation_store, monkeypatch, failure):
    actor, maker, checker, assignment_id, connection_id = _expired_console_renewal_fixture(activation_store)
    expected = 1
    if failure == 'unexpired':
        AutomationHostTrustRevision.query.one().effective_until = datetime.now(UTC) + timedelta(minutes=1)
    elif failure == 'stale':
        expected = 2
    elif failure == 'self':
        checker = maker
    elif failure == 'foreign':
        connection_id = IntegrationInstance.query.filter_by(provider_key='vault').one().id
    elif failure == 'non_super':
        db.session.get(User, checker).is_super_admin = False
    elif failure == 'permissions':
        permission = Permission.query.filter_by(key='inventory.view').one()
        RolePermission.query.filter_by(permission_id=permission.id).delete()
    elif failure == 'revoked':
        AutomationHostTrustRevision.query.one().lifecycle_status = 'revoked'
    elif failure == 'audit':

        def fail(**kwargs):
            raise RuntimeError('synthetic audit failure')

        monkeypatch.setattr(ssh_trust_lifecycle, 'stage_operational_activity', fail)
    db.session.commit()
    db.session.remove()
    with pytest.raises((ssh_trust_lifecycle.SSHTrustTransitionDenied, scoped_grants.ScopedGrantRejected, RuntimeError)):
        ssh_trust_lifecycle.revoke_host_trust(
            actor_id=checker,
            connection_id=connection_id,
            assignment_id=assignment_id,
            expected_revision=expected,
            expired_console_renewal=True,
        )
    assert AutomationHostTrustRevision.query.count() == 1
    assert Notification.query.filter_by(event_type='automation_host_trust_revoked').count() == 0


def test_expired_console_renewal_checker_fallback_and_http_guards(activation_store, monkeypatch):
    from types import SimpleNamespace

    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import host_routes

    actor, maker, checker, assignment_id, connection_id = _expired_console_renewal_fixture(activation_store)
    candidates = host_routes._expired_checker_trust_rows(connection_id, checker, now=datetime.now(UTC))
    assert len(candidates) == 1
    assert candidates[0]['assignment_id'] == assignment_id and candidates[0]['state'] == 'trust_only'
    assert set(candidates[0]) == {
        'assignment_id',
        'host',
        'principal',
        'state',
        'trust_revision',
        'trust_expires',
        'trust_expired',
        'trust_available',
        'revision',
        'expires',
        'approval_ready',
        'trust_ready',
        'renewal_ready',
    }
    assert host_routes._expired_checker_trust_rows(connection_id, maker, now=datetime.now(UTC)) == []
    assert host_routes._expired_checker_trust_rows(connection_id + 999, checker, now=datetime.now(UTC)) == []
    db.session.rollback()
    assert ssh_trust_lifecycle.expired_console_renewal_ready(
        actor_id=checker,
        connection_id=connection_id,
        assignment_id=assignment_id,
        expected_revision=1,
        now=datetime.now(UTC),
    )
    db.session.rollback()
    calls = []
    user = SimpleNamespace(
        id=checker,
        auth_session_issued_at=datetime.now(UTC),
        is_active=True,
        is_super_admin=True,
        auth_source='database',
        role_record=SimpleNamespace(
            is_active=True,
            permission_keys=lambda: {
                'integrations.manage',
                'inventory.view',
                'secrets_pki.view',
                'roles.manage',
                'users.manage',
            },
        ),
    )
    monkeypatch.setattr(host_routes, 'current_user', user)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(host_routes, 'revoke_host_trust', lambda **kw: calls.append(kw))
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **kw: None)
    monkeypatch.setattr(host_routes, 'url_for', lambda *a, **kw: '/checker')
    handler = host_routes.prepare_expired_console_renewal
    while hasattr(handler, '__wrapped__'):
        handler = handler.__wrapped__
    payload = {'assignment_id': str(assignment_id), 'expected_revision': '1', 'confirm_renewal': 'yes'}

    def reject(data, code):
        with current_app.test_request_context('/checker', method='POST', data=data):
            with pytest.raises(HTTPException) as denial:
                handler(connection_id)
            assert denial.value.code == code
        db.session.rollback()

    reject(payload | {'confirm_renewal': 'no'}, 400)
    reject(payload | {'expected_revision': '0'}, 400)
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', True)
    reject(payload, 400)
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', False)
    user.auth_session_issued_at = datetime.now(UTC) - timedelta(minutes=10)
    reject(payload | {'expected_revision': '2'}, 409)
    reject(payload | {'assignment_id': str(assignment_id + 999)}, 409)
    with current_app.test_request_context('/checker', method='POST', data=payload):
        response = handler(connection_id)
        assert response.status_code == 303 and response.location == '/checker'
    assert not calls
    user.auth_session_issued_at = datetime.now(UTC)
    user.is_super_admin = False
    reject(payload, 403)
    user.is_super_admin = True
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '0')
    reject(payload, 404)
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    assert calls == []
    with current_app.test_request_context('/checker', method='POST', data=payload | {'actor_id': str(actor)}):
        assert handler(connection_id).status_code == 302
    assert calls == [
        dict(
            actor_id=checker,
            connection_id=connection_id,
            assignment_id=assignment_id,
            expected_revision=1,
            expired_console_renewal=True,
        )
    ]
    assert AutomationHostTrustRevision.query.count() == 1


def _seed_expired_credential_history(connection_id, count, *, defect=None):
    """Synthetic append-only history; never copy real credentials or mutate a live database."""
    now = datetime.now(UTC)
    old_end = now - timedelta(days=2)

    def columns(row, excluded):
        return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in excluded}

    originals = AutomationCredentialScopeTarget.query.filter_by(ansible_connection_id=connection_id).all()
    assert len(originals) == 6
    poisoned = False
    for target in originals:
        policy = db.session.get(ScopeAccessPolicy, target.policy_id)
        revision = ScopeAccessPolicyRevision.query.filter_by(
            policy_id=policy.id, revision_number=policy.current_revision
        ).one()
        for _ in range(count):
            historical = ScopeAccessPolicy(**columns(policy, {'id', 'created_at', 'updated_at'}))
            db.session.add(historical)
            db.session.flush()
            db.session.add(AutomationCredentialScopeTarget(policy_id=historical.id, **columns(target, {'policy_id'})))
            fields = columns(
                revision, {'id', 'policy_id', 'effective_from', 'effective_until', 'created_at', 'approved_at'}
            )
            start, end = old_end - timedelta(hours=1), old_end
            if not poisoned and revision.lifecycle_status == 'active':
                if defect == 'pointer':
                    historical.current_revision += 1
                    poisoned = True
                elif defect == 'overlap':
                    start, end = now - timedelta(seconds=1), now + timedelta(minutes=1)
                    poisoned = True
            db.session.add(
                ScopeAccessPolicyRevision(
                    policy_id=historical.id,
                    effective_from=start,
                    effective_until=end,
                    approved_at=start if revision.approved_at else None,
                    **fields,
                )
            )
    assert poisoned == (defect is not None)
    db.session.commit()
    db.session.remove()


@pytest.mark.parametrize(
    'historical_count,relevant,expected_reads',
    [(34, False, 2), (65, False, 4), (31, True, 2), (32, True, 2)],
)
def test_locked_history_pages_independent_of_relevant_cap(activation_store, historical_count, relevant, expected_reads):
    """Real PostgreSQL: bounded paging may be wider than authority cardinality."""
    from sqlalchemy import event

    from app.infrastructure_automation.credential_policy_history import locked_credential_policy_history

    actor, checker, request, validity = _credential_request(activation_store)
    policy = credential_grants.request_automation_credential_grant(
        actor_user_id=checker,
        principal_user_id=actor,
        intent=request,
        validity=validity,
        reason_code='operational_access',
    )
    target = db.session.get(AutomationCredentialScopeTarget, policy.id)
    assignment_id, connection_id = target.assignment_id, target.ansible_connection_id
    revision = ScopeAccessPolicyRevision.query.filter_by(policy_id=policy.id, revision_number=1).one()
    now = datetime.now(UTC)

    def columns(row, excluded):
        return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in excluded}

    for _ in range(historical_count):
        historical = ScopeAccessPolicy(**columns(policy, {'id', 'created_at', 'updated_at'}))
        db.session.add(historical)
        db.session.flush()
        db.session.add(AutomationCredentialScopeTarget(policy_id=historical.id, **columns(target, {'policy_id'})))
        end = now + timedelta(minutes=2) if relevant else now - timedelta(days=1)
        db.session.add(
            ScopeAccessPolicyRevision(
                policy_id=historical.id,
                effective_from=end - timedelta(minutes=10),
                effective_until=end,
                **columns(revision, {'id', 'policy_id', 'effective_from', 'effective_until', 'created_at'}),
            )
        )
    db.session.commit()
    db.session.remove()
    selects = []

    def count(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith('SELECT'):
            selects.append(1)

    engine = db.engine
    event.listen(engine, 'before_cursor_execute', count)
    try:
        with db.session.begin():
            rows = locked_credential_policy_history(
                actor_id=actor,
                connection_id=connection_id,
                assignment_id=assignment_id,
                relevant_at=now,
            )
            if relevant and historical_count + 1 > 32:
                assert rows is None
            else:
                assert rows is not None and len(rows) == historical_count + 1
                assert [item[0].id for item in rows] == sorted(item[0].id for item in rows)
                assert all(item[0].current_revision == item[1].revision_number for item in rows)
    finally:
        event.remove(engine, 'before_cursor_execute', count)
        db.session.remove()
    assert len(selects) == expected_reads, f'exact history read count: {len(selects)}'


def test_locked_replacement_rows_are_exact_and_batched(activation_store):
    """Lock both targets and each exact historical revision; missing rows deny."""
    from sqlalchemy import event

    from app.infrastructure_automation import remote_credential_readback as readback

    actor, checker, request, validity = _credential_request(activation_store)
    local = credential_grants.request_automation_credential_grant(
        actor_user_id=checker,
        principal_user_id=actor,
        intent=request,
        validity=validity,
        reason_code='operational_access',
    )
    target = db.session.get(AutomationCredentialScopeTarget, local.id)
    revision = ScopeAccessPolicyRevision.query.filter_by(policy_id=local.id, revision_number=1).one()

    def columns(row, excluded):
        return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in excluded}

    remote = ScopeAccessPolicy(**columns(local, {'id', 'created_at', 'updated_at'}))
    db.session.add(remote)
    db.session.flush()
    db.session.add(AutomationCredentialScopeTarget(policy_id=remote.id, **columns(target, {'policy_id'})))
    db.session.add(
        ScopeAccessPolicyRevision(policy_id=remote.id, **columns(revision, {'id', 'policy_id', 'created_at'}))
    )
    local_id, remote_id = local.id, remote.id
    db.session.commit()
    db.session.remove()
    reads = []

    def count(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith('SELECT'):
            reads.append('FOR UPDATE' in statement.upper())

    engine = db.engine
    event.listen(engine, 'before_cursor_execute', count)
    try:
        with db.session.begin():
            rows = readback._locked_replacement_rows(local_id, remote_id, 1, 1)
            assert rows is not None
            lt, rt, lr, rr = rows
            assert (lt.policy_id, rt.policy_id, lr.policy_id, rr.policy_id) == (
                local_id,
                remote_id,
                local_id,
                remote_id,
            )
            assert (lr.revision_number, rr.revision_number) == (1, 1)
        assert reads == [True, True]
        reads.clear()
        with db.session.begin():
            assert readback._locked_replacement_rows(local_id, remote_id, 1, 2) is None
        assert reads == [True, True]
        reads.clear()
        with db.session.begin():
            assert readback._locked_replacement_rows(local_id, local_id, 1, 1) is None
        assert reads == []
    finally:
        event.remove(engine, 'before_cursor_execute', count)
        db.session.remove()


def test_explicit_permissions_lock_only_qualified_columns(activation_store):
    """Real PostgreSQL: user, role and actual permission locks; no eager unrelated graph."""
    from sqlalchemy import event

    from app.access.scope_policy import lock_explicit_permissions

    actor, _checker, _intent = activation_store
    db.session.remove()
    required = {'integrations.manage', 'inventory.view'}
    reads = []

    def count(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith('SELECT'):
            reads.append('FOR UPDATE' in statement.upper())

    engine = db.engine
    event.listen(engine, 'before_cursor_execute', count)
    try:
        with db.session.begin():
            assert lock_explicit_permissions(actor, required)
        assert reads == [True, True, True], f'permission query count: {len(reads)}'
    finally:
        event.remove(engine, 'before_cursor_execute', count)
        db.session.remove()

    def denied():
        with db.session.begin():
            assert not lock_explicit_permissions(actor, required)
        db.session.remove()

    user = db.session.get(User, actor)
    user.account_is_active = False
    db.session.commit()
    db.session.remove()
    denied()
    user = db.session.get(User, actor)
    user.account_is_active = True
    user.deleted_at = datetime.now(UTC)
    db.session.commit()
    db.session.remove()
    denied()
    user = db.session.get(User, actor)
    user.deleted_at = None
    role_id = user.role_id
    db.session.get(Role, role_id).is_active = False
    db.session.commit()
    db.session.remove()
    denied()
    db.session.get(Role, role_id).is_active = True
    permission = Permission.query.filter_by(key='inventory.view').one()
    membership = RolePermission.query.filter_by(role_id=role_id, permission_id=permission.id).one()
    db.session.delete(membership)
    db.session.commit()
    db.session.remove()
    denied()


def test_actual_fixture_typed_credential_public_proof(activation_store, monkeypatch):
    """Actual PostgreSQL issuer metadata and native proof parser; no provider access."""
    from app.models.secrets_pki import SecretCredentialIssuerRevision
    from tests.integrations.native_fixture_issuer_5562 import seed_fixture_typed_evidence

    actor, checker, request, validity = _credential_request(activation_store)
    policy = credential_grants.request_automation_credential_grant(
        actor_user_id=checker,
        principal_user_id=actor,
        intent=request,
        validity=validity,
        reason_code='operational_access',
    )
    policy_id = policy.id
    db.session.remove()
    files, _scope, _public, proof = seed_fixture_typed_evidence(
        policy_id,
        owner_id=actor,
        checker_id=checker,
        expires_at=validity.effective_until,
        monkeypatch=monkeypatch,
    )

    def resolve():
        with db.session.begin():
            policy = db.session.get(ScopeAccessPolicy, policy_id)
            target = db.session.get(AutomationCredentialScopeTarget, policy_id)
            value = credential_evidence._resolve_qualified_credential_evidence(policy, target, now=datetime.now(UTC))
        db.session.remove()
        return value

    assert resolve() == proof
    name = next(k for k in files if k.startswith('credential-'))
    exact = files[name]
    files[name] = exact[:-1] + b'!'
    assert resolve() is None
    files[name] = exact
    assert resolve() == proof
    root = files['root.pub']
    files['root.pub'] = b'0' * 64
    assert resolve() is None
    files['root.pub'] = root
    assert resolve() == proof
    issuer = SecretCredentialIssuerRevision.query.one()
    issuer.lifecycle_status = 'revoked'
    db.session.commit()
    db.session.remove()
    assert resolve() is None


def test_fixture_inventory_receipt_rederives_exact_host_document(activation_store):
    """Actual historical validator; the parser port is isolated in this unit of work."""
    from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review
    from tests.integrations.native_fixture_inventory_5562 import seed_fixture_inventory_receipt

    _actor, _checker, intent = activation_store
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    for i in (2, 3):
        host = AutomationHostAsset(name=f'fixture-worker-{i}', environment='laboratory', address=f'10.0.0.{i}')
        db.session.add(
            AutomationInventoryAssignment(integration_instance_id=connection.id, host=host, role='worker', enabled=True)
        )
    provider_id = IntegrationInstance.query.filter_by(provider_key='vault').one().id
    connection_id = connection.id
    db.session.commit()
    db.session.remove()
    parsed = []

    def parser(document):
        assert document['execution_authorized'] is False and len(document['hosts']) == 3
        parsed.append(document)
        # The full native fixture calls the pinned EE; this focused test
        # exercises persisted receipt rederivation and denial after drift.
        return sha256(canonical_statement(document)).hexdigest()

    receipt = seed_fixture_inventory_receipt(connection_id, provider_id, parser)
    assert len(parsed) == 1 and receipt.parser_verified and not receipt.execution_authorized
    connection = db.session.get(IntegrationInstance, connection_id)
    assert committed_inventory_receipt_review(connection) == receipt
    data = dict(connection.metadata_json)
    historical = dict(data['local_inventory_store_receipt'])
    historical['provider_origin_sha256'] = '0' * 64
    connection.metadata_json = {**data, 'local_inventory_store_receipt': historical}
    db.session.commit()
    assert committed_inventory_receipt_review(connection).state == 'provider_changed'
    connection.metadata_json = data
    db.session.commit()
    host = AutomationHostAsset.query.filter_by(name='fixture-worker-2').one()
    host.address = '10.0.0.99'
    db.session.commit()
    assert committed_inventory_receipt_review(connection).state == 'source_changed'


def test_native_projection_three_persisted_hosts_benchmark(activation_store, monkeypatch):
    history = (
        32
        if os.environ.get('KAORI_QA_OBSERVED_HEADROOM_STRESS') == '1'
        else 16
        if os.environ.get('KAORI_QA_RENEWAL_STRESS') == '1'
        else 0
    )
    _persisted_projection_benchmark(activation_store, monkeypatch, history, None)


@pytest.mark.parametrize('historical_count,history_defect', [(16, None), (32, None), (16, 'pointer'), (16, 'overlap')])
def test_historical_credential_cohort_projection(activation_store, monkeypatch, historical_count, history_defect):
    _persisted_projection_benchmark(activation_store, monkeypatch, historical_count, history_defect)


def _persisted_projection_benchmark(activation_store, monkeypatch, historical_count, history_defect):
    # Disposable PostgreSQL schema only. Real three member access/grant/trust and
    # request/ack/preparation/transition/decision reader. External inventory and
    # typed evidence are fixed test fixtures; public signed receipts use fixture keys.
    import time

    from app.bootstrap import runtime_decision_operator as decision
    from app.infrastructure_automation import remote_activation_request as activation
    from app.infrastructure_automation import remote_runtime_measurement as measurement
    from app.models.audit import AuditEvent
    from scripts.devcontainer.worker_authority_principals import authority_policy, role_statement
    from tests.unit.test_worker_authority_principals_6460 import fixture

    actor, requester, intent = activation_store
    AuditEvent.__table__.create(db.engine, checkfirst=True)
    monkeypatch.setenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW', '1')
    native_hosts = __import__('json').loads(os.environ.get('KAORI_QA_NATIVE_PUBLIC_HOSTS', '[]'))
    native_parent = os.environ.get('KAORI_QA_REAL_PARENT_PIPE') == '1'
    if native_parent:
        assert len(native_hosts) == 3
        host_keys = [row['host_key'] for row in native_hosts]
    else:
        host_keys = [
            Ed25519PrivateKey.generate()
            .public_key()
            .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
            .decode('ascii')
            for _ in range(3)
        ]

    def digest(k):
        return 'sha256:' + sha256(base64.b64decode(k.split(' ')[1])).hexdigest()

    actor, requester, first, validity = _credential_request(
        (actor, requester, replace(intent, host_key_digest=digest(host_keys[0])))
    )
    reqs = [first]
    for i, key in enumerate(host_keys[1:], 2):
        if native_parent:
            row = native_hosts[i - 1]
            assert row['alias'] == f'kaori-{i}' and row['role'] == 'worker'
            host = AutomationHostAsset(
                id=row['asset_id'], name=f'node-{i}', environment='laboratory', address=row['address'], ssh_port=2222
            )
        else:
            host = AutomationHostAsset(name=f'node-{i}', environment='laboratory', address=f'10.0.0.{i}')
        assignment = AutomationInventoryAssignment(
            integration_instance_id=intent.connection_id, host=host, role='worker', enabled=True
        )
        db.session.add(assignment)
        db.session.commit()
        service.record_host_access_reference(
            actor_id=actor,
            intent=replace(
                intent, host_id=host.id, expected_host_revision=host_revision(assignment), host_key_digest=digest(key)
            ),
        )
        assignment_id, host_id = assignment.id, assignment.host_id
        db.session.remove()
        binding = AutomationHostAccessBinding.query.filter_by(assignment_id=assignment_id).one()
        reqs.append(
            credential_grants.CredentialGrantIntent(
                connection_id=intent.connection_id,
                host_id=host_id,
                expected_host_revision=binding.host_revision,
                expected_reference_fingerprint=binding.reference_fingerprint,
            )
        )
        db.session.remove()
    role = db.session.get(User, actor).role_record
    checker = User(
        username='projection-checker', email='projection-checker@test.invalid', role_id=role.id, is_super_admin=True
    )
    db.session.add(checker)
    db.session.flush()
    checker_id = checker.id
    db.session.commit()
    db.session.remove()
    local_ids = []
    for req in reqs:
        local_ids.append(
            credential_grants.request_automation_credential_grant(
                actor_user_id=requester,
                principal_user_id=actor,
                intent=req,
                validity=validity,
                reason_code='operational_access',
            ).id
        )
        db.session.remove()
    _disable_preparation_connection(local_ids[0])
    real_public_proofs = os.environ.get('KAORI_QA_REAL_PUBLIC_PROOFS') == '1'
    issuer_files = exact_issuer_scope = issuer_public_key = None
    if real_public_proofs:
        assert native_parent and os.environ.get('KAORI_QA_FULL_ROLE_TRANSPORT') == '1'
        from tests.integrations.native_fixture_issuer_5562 import seed_fixture_typed_evidence

        issuer_files, exact_issuer_scope, issuer_public_key, proof = seed_fixture_typed_evidence(
            local_ids[0],
            owner_id=actor,
            checker_id=checker_id,
            expires_at=validity.effective_until,
            monkeypatch=monkeypatch,
            history_count=12 if os.environ.get('KAORI_QA_OBSERVED_HEADROOM_STRESS') == '1' else 0,
        )
        print(
            'ACTUAL_FIXTURE_TYPED_CREDENTIAL_PROOF=PASS; real persisted issuer metadata and signed public receipt',
            flush=True,
        )
    else:
        proof = TypedCredentialEvidence('a' * 64, datetime.now(UTC) - timedelta(seconds=1), validity.effective_until)
        monkeypatch.setattr(
            credential_evidence, '_resolve_qualified_credential_evidence', lambda *args, **kwargs: proof
        )
    root = Ed25519PrivateKey.generate()
    files = {'root.pub': root.public_key().public_bytes_raw().hex().encode('ascii')}
    for pid, key, req in zip(local_ids, host_keys, reqs, strict=True):
        target = db.session.get(AutomationCredentialScopeTarget, pid)
        assignment = db.session.get(AutomationInventoryAssignment, target.assignment_id)
        binding = db.session.get(AutomationHostAccessBinding, assignment.id)
        selected = ssh_trust_authority.console_target(
            assignment, binding, revision_number=1, requester_id=requester, verifier_id=checker_id
        )
        assert selected is not None
        now = datetime.now(UTC)
        payload = {
            'schema': 'kaori.automation.ssh_console_evidence.v1',
            'state': 'active',
            'target': asdict(selected),
            'source_kind': 'independent_console',
            'console_asset_ref': 'c' * 64,
            'public_key': key,
            'verified_at': now.isoformat(),
            'expires_at': validity.effective_until.isoformat(),
        }
        files[ssh_trust_authority.console_evidence_name(selected)] = canonical_statement(
            {'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()}
        )
        db.session.remove()
        monkeypatch.setattr(ssh_trust_authority, '_read_console_file', files.get)
        assert (
            ssh_trust_lifecycle.record_source_only_console_trust(
                policy_id=pid, requester_id=requester, verifier_id=checker_id, expected_revision=0
            )
            == 1
        )
        db.session.remove()
        credential_grants.request_remote_credential_grant_draft(
            actor_user_id=requester,
            principal_user_id=actor,
            intent=req,
            validity=validity,
            reason_code='operational_access',
            allow_source_only_preparation=True,
        )
        db.session.remove()
        assert (
            credential_grants.approve_source_only_credential_grant(
                policy_id=pid, approver_user_id=checker_id, expected_revision=1
            )
            == 2
        )
        db.session.remove()
    # The native full-chain harness uses its original zero-history case;
    # expanded history runs are read-only projection qualification only.
    if native_parent and historical_count and os.environ.get('KAORI_QA_RENEWAL_STRESS') != '1':
        pytest.skip('Expanded cohort scenarios do not start native fixture hosts.')
    _seed_expired_credential_history(intent.connection_id, historical_count, defect=history_defect)
    if real_public_proofs:
        from tests.integrations.native_fixture_inventory_5562 import seed_fixture_inventory_receipt

        def native_parser(document):
            print('FIXTURE_INVENTORY_PARSER_REQUEST=' + canonical_statement(document).decode('ascii'), flush=True)
            reply = __import__('json').loads(input())
            assert set(reply) == {'fingerprint'}
            return reply['fingerprint']

        assert exact_issuer_scope is not None
        receipt = seed_fixture_inventory_receipt(intent.connection_id, exact_issuer_scope.instance_id, native_parser)
        print('ACTUAL_FIXTURE_INVENTORY_RECEIPT=PASS; native parser and exact committed receipt rederived', flush=True)
    else:
        receipt = InventoryReceiptReview(
            'historical_aligned', 'Fixture historical evidence', fingerprint='a' * 64, parser_verified=True
        )
        monkeypatch.setattr(remote_preflight_target, 'committed_inventory_receipt_review', lambda connection: receipt)
    if history_defect is not None:
        with db.session.begin():
            assert any(
                review_source_only_access_preparation(
                    actor_user_id=actor,
                    connection_id=intent.connection_id,
                    assignment_id=target.id,
                    now=datetime.now(UTC),
                )
                is None
                for target in AutomationInventoryAssignment.query.filter_by(
                    integration_instance_id=intent.connection_id
                ).all()
            )
        return
    with db.session.begin():
        for target in AutomationInventoryAssignment.query.filter_by(integration_instance_id=intent.connection_id).all():
            assert (
                review_source_only_access_preparation(
                    actor_user_id=actor,
                    connection_id=intent.connection_id,
                    assignment_id=target.id,
                    now=datetime.now(UTC),
                )
                is not None
            )
    db.session.remove()
    req = activation.request_remote_runtime_activation(connection_id=intent.connection_id, actor_id=actor)
    db.session.remove()
    ack = activation.acknowledge_remote_activation_request(
        connection_id=intent.connection_id,
        maker_id=actor,
        checker_id=checker_id,
        request_fingerprint=req['request_fingerprint'],
    )
    db.session.remove()
    p, keys = fixture()
    native_metadata = __import__('json').loads(os.environ.get('KAORI_QA_NATIVE_UPSTREAM', 'null'))
    bridge = None
    if native_metadata is not None:
        from tests.integrations.native_persisted_authority_parent_5562 import NativeParentBridge

        assert native_parent
        mkey = None
        if os.environ.get('KAORI_QA_NATIVE_SUPERVISOR') == '1':
            from pathlib import Path

            for role in ('reviewer', 'observer', 'provenance'):
                keys[role] = serialization.load_pem_private_key(
                    Path('/fixture-supervisor-keys', role + '.pem').read_bytes(), password=None
                )
            p = replace(
                p,
                source_revision=os.environ['KAORI_QA_FIXTURE_HEAD'],
                reviewer_key=keys['reviewer'].public_key().public_bytes_raw(),
                observer_key=keys['observer'].public_key().public_bytes_raw(),
                provenance_key=keys['provenance'].public_key().public_bytes_raw(),
            )
        p = replace(
            p,
            connection_id=intent.connection_id,
            project=native_metadata['project'],
            cluster=native_metadata['cluster'],
            review_root=bytes.fromhex(native_metadata['pins']['review']),
            runtime_root=bytes.fromhex(native_metadata['pins']['measurement']),
            review_identity_ref=native_metadata['workload_pins']['review'],
            measurement_identity_ref=native_metadata['workload_pins']['measurement'],
        )
        bridge = NativeParentBridge(p, keys, native_metadata, monkeypatch)
        if os.environ.get('KAORI_QA_NATIVE_SUPERVISOR') == '1':
            owner_public = None
            if os.environ.get('KAORI_QA_FULL_ROLE_TRANSPORT') == '1':
                from app.models.scope_access import ScopeAccessPolicy
                from app.models.secrets_pki import SecretProviderRepresentation
                from tests.integrations.native_fixture_issuer_5562 import signed_fixture_issuer

                with db.session.begin():
                    schema = db.session.execute(text('SELECT current_schema()')).scalar_one()
                    local_target = db.session.get(AutomationCredentialScopeTarget, local_ids[0])
                    local_policy = db.session.get(ScopeAccessPolicy, local_ids[0])
                    rep = db.session.get(SecretProviderRepresentation, local_target.secret_representation_id)
                    assert (
                        rep.provider_key == 'vault'
                        and local_policy.integration_instance_id == rep.integration_instance_id
                    )
                    if not real_public_proofs:
                        issuer_files, exact_issuer_scope, issuer_public_key = signed_fixture_issuer(
                            instance_id=rep.integration_instance_id,
                            namespace=rep.provider_namespace,
                            mount=rep.mount,
                            owner_id=actor,
                            checker_id=checker_id,
                            now=datetime.now(UTC),
                        )
                owner_public = {
                    'schema': 'kaori.qa.disposable_owner_public.v1',
                    'connection_id': p.connection_id,
                    'db_schema': schema,
                    'typed_proof': {
                        'evidence_ref': proof.evidence_ref,
                        'issued_at': proof.issued_at.isoformat(),
                        'expires_at': proof.expires_at.isoformat(),
                    },
                    'console_files': {k: v.hex() for k, v in files.items()},
                    'inventory_receipt': asdict(receipt),
                    'issuer_files': {k: v.hex() for k, v in issuer_files.items()},
                    'issuer_scope': asdict(exact_issuer_scope),
                    'issuer_public_key': issuer_public_key.hex(),
                    'real_public_proofs': real_public_proofs,
                }
            bridge.prepare_supervisor(owner_public)
    else:
        mkey = Ed25519PrivateKey.generate()
        p = replace(p, connection_id=intent.connection_id, runtime_root=mkey.public_key().public_bytes_raw())
    monkeypatch.setattr(decision, 'read_protected_appointment', lambda **kw: p)
    args = {
        'connection_id': intent.connection_id,
        'maker_id': actor,
        'checker_id': checker_id,
        'request_fingerprint': req['request_fingerprint'],
        'worker_identity': 'automation@fixture',
        'runtime_identity': 'd' * 64,
    }
    if os.environ.get('KAORI_QA_NATIVE_SUPERVISOR') == '1':
        assert bridge is not None
        args.update(bridge.observed)
    selector = measurement._selector(req, ack, **args)
    assert selector is not None
    if os.environ.get('KAORI_QA_DEFERRED_GATE') == '1':
        import sys

        print('FIXTURE_GATE_PREPARE', flush=True)
        assert sys.stdin.readline().strip() == 'FIXTURE_GATE_PREPARED'
    measured = datetime.now(UTC)
    expires = min(measured + timedelta(seconds=60), datetime.fromisoformat(ack['expires_at']))
    payload = {
        'schema': measurement._SCHEMA,
        'state': 'active',
        'selector': selector,
        'measured_image_digest': selector['execution_environment_digest'],
        'measurement_evidence_ref': '1' * 64,
        'provenance_evidence_ref': '2' * 64,
        'target_authority_ref': '3' * 64,
        'measurer_id': authority_policy(p).observer_id,
        'measured_at': measured.isoformat(),
        'issued_at': measured.isoformat(),
        'expires_at': expires.isoformat(),
    }
    if os.environ.get('KAORI_QA_FULL_SUPERVISOR_MEASUREMENT') == '1':
        assert bridge is not None
        name, wire, payload = bridge.measure_supervisor()
        assert payload['selector'] == selector
        expires = datetime.fromisoformat(payload['expires_at'])
        measured = datetime.fromisoformat(payload['measured_at'])
        assert (
            measured < expires <= measured + timedelta(seconds=60) and measurement._read_measurement_file(name) == wire
        )
    elif bridge is not None:
        name, wire = bridge.measurement(payload)
        assert measurement._read_measurement_file(name) == wire
    else:
        wire = canonical_statement({'payload': payload, 'signature': mkey.sign(canonical_statement(payload)).hex()})
        mfiles = {
            'runtime-root.pub': p.runtime_root.hex().encode('ascii'),
            'measurement-' + sha256(canonical_statement(selector)).hexdigest() + '.json': wire,
        }
        monkeypatch.setattr(measurement, '_read_measurement_file', mfiles.get)
    if os.environ.get('KAORI_QA_RENEWAL_STRESS') == '1':
        assert native_parent and bridge is not None and historical_count in (16, 32)
        # Match the failed live receipt's actual remaining original freshness,
        # after actual native measurement write. Never extend it.
        remaining = (expires - datetime.now(UTC)).total_seconds()
        assert remaining > 0
        if (
            os.environ.get('KAORI_QA_FULL_SUPERVISOR_MEASUREMENT') != '1'
            or os.environ.get('KAORI_QA_OBSERVED_HEADROOM_STRESS') == '1'
        ):
            time.sleep(max(0, remaining - 27.721))
            if os.environ.get('KAORI_QA_OBSERVED_HEADROOM_STRESS') == '1':
                print(
                    'ACTUAL_FIXTURE_OBSERVED_HEADROOM_STRESS=12 expired typed generations; original signed deadline unchanged',
                    flush=True,
                )
        else:
            print('ACTUAL_MEASUREMENT_NO_ARTIFICIAL_CLAMP', flush=True)
        print(
            f'RENEWAL_STRESS_HISTORY_PER_HOST={2 * historical_count + 2}; freshness_remaining='
            + str(round((expires - datetime.now(UTC)).total_seconds(), 3)),
            flush=True,
        )
    if os.environ.get('KAORI_QA_AGED_MEASUREMENT') == '1':
        assert native_parent
        # Real wall clock, no reset/refresh: deliberately spend 30 seconds
        # of this exact original signed measurement before projection.
        age_seconds = int(os.environ.get('KAORI_QA_AGED_SECONDS', '30'))
        assert 15 <= age_seconds <= 30
        time.sleep(age_seconds)
        assert datetime.now(UTC) < expires
    scope = {k: args[k] for k in ('worker_identity', 'runtime_identity', 'request_fingerprint')}
    scope['measurement_fingerprint'] = sha256(wire).hexdigest()
    nonce = '7' * 64
    now = datetime.now(UTC)
    statement = role_statement(
        p,
        role='reviewer',
        operation='read-decisions',
        content_ref=decision.decision_read_ref(p, scope),
        nonce=nonce,
        issued_at=now,
        expires_at=now + timedelta(seconds=30),
    )
    native = (p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root)
    spans = {}
    for name in ('_read_preparation_pass', '_review_prepared_replacement_pass'):
        original = getattr(decision, name)

        def wrap(original=original, name=name):
            def traced(*a, **kw):
                start = time.monotonic()
                result = original(*a, **kw)
                spans.setdefault(name, []).append((time.monotonic() - start, result is not None))
                return result

            return traced

        monkeypatch.setattr(decision, name, wrap())
    evaluations = []
    scope_snapshots = []
    original_scope = activation._review_source_only_runtime_scope

    def observe_scope(*a, **kw):
        value = original_scope(*a, **kw)
        evaluations.append(value is not None)
        scope_snapshots.append(value)
        return value

    monkeypatch.setattr(activation, '_review_source_only_runtime_scope', observe_scope)
    from app.infrastructure_automation import credential_grants as grants_module

    evidence_calls = []
    original_evidence = grants_module.resolve_source_only_credential_evidence

    def counted_evidence(*a, **kw):
        evidence_calls.append(kw['remote_candidate'])
        return original_evidence(*a, **kw)

    monkeypatch.setattr(grants_module, 'resolve_source_only_credential_evidence', counted_evidence)
    start = time.monotonic()
    supervised = os.environ.get('KAORI_QA_NATIVE_SUPERVISOR') == '1'
    if supervised:
        assert bridge is not None
        raw, nonce, reads = bridge.supervise_decisions(payload, wire)
    else:
        reads = 1
        raw = decision.read_bound_decisions(
            p=p,
            verified_native=native,
            scope=scope,
            nonce=nonce,
            statement=statement,
            signature=keys['reviewer'].sign(statement),
        )
    elapsed = time.monotonic() - start
    print(
        'PERSISTED_REAL_PROJECTION',
        round(elapsed, 3),
        spans,
        'remaining',
        round((expires - datetime.now(UTC)).total_seconds(), 3),
        flush=True,
    )
    assert raw is not None
    assert decision.decode_projection(raw, p, scope, nonce=nonce, now=datetime.now(UTC)) is not None
    print('FULL_LOCKED_SCOPE_EVALUATIONS', len(evaluations), flush=True)
    if os.environ.get('KAORI_QA_FULL_ROLE_TRANSPORT') == '1':
        assert bridge is not None and bridge.role_launch is not None and reads >= 4
        assert not evaluations and not evidence_calls
        print('ACTUAL_SEPARATE_OWNER_PROJECTIONS=' + str(reads) + '; no parent local projection bypass', flush=True)
    else:
        assert evaluations == [True] * (2 * reads), 'two independent complete locked passes per fresh projection'
        print('PROJECTION_EXACT_CREDENTIAL_PROOF_EVALUATIONS', len(evidence_calls), flush=True)
        assert len(evidence_calls) == 12 * reads, (
            'one exact local and remote proof for each of three hosts in each independent pass'
        )
    assert not db.session().in_transaction()
    with db.session.begin():
        if scope_snapshots:
            assert not scope_snapshots[-1]._same_transaction(), 'prior rolled-back transaction must not convey access'
        assert db.session.get(IntegrationInstance, intent.connection_id).enabled is False

    if os.getenv('KAORI_QA_COMPOSE_REAL_TRANSITION') == '1':
        from app.infrastructure_automation import remote_credential_admission as transition
        from app.infrastructure_automation import remote_facts_attempt_state as state_service
        from app.infrastructure_automation import remote_paired_activation as paired
        from app.infrastructure_automation import remote_runtime_admission as admission
        from app.infrastructure_automation.remote_preflight_source import review_remote_source_candidate
        from app.infrastructure_automation.security_review import begin_security_review_transaction
        from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
        from scripts.devcontainer.runtime_decision_delivery import decision_candidates

        # Compose actual projection into independent, signed test-only admission
        # and transition envelopes. Both canonical readers and the paired DB
        # transaction remain real. Only reviewed external source and fixture key
        # material are substituted; no host, OpenBao or live application access.
        projection = decision.decode_projection(raw, p, scope, nonce=nonce, now=datetime.now(UTC))
        assert projection is not None
        if bridge is not None:
            pins = RuntimeAuthorityPins(
                p.project,
                p.cluster,
                p.source_revision,
                'sha256:' + 'e' * 64,
                '1' * 64,
                '2' * 64,
                bytes.fromhex(native_metadata['pins']['admission']),
                bytes.fromhex(native_metadata['pins']['transition']),
                native_metadata['workload_pins']['admission'],
                native_metadata['workload_pins']['transition'],
            )
        else:
            akey, tkey = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
            pins = RuntimeAuthorityPins(
                p.project,
                p.cluster,
                p.source_revision,
                'sha256:' + 'e' * 64,
                '1' * 64,
                '2' * 64,
                akey.public_key().public_bytes_raw(),
                tkey.public_key().public_bytes_raw(),
                '8' * 64,
                '9' * 64,
            )
        source = review_remote_source_candidate('/fixture-source')
        assert source.revision == REMOTE_CANDIDATE_SHA and not source.execution_authorized
        issued = datetime.now(UTC)
        if supervised:
            import json as fixture_json

            name = (
                'runtime-admission-' + sha256(canonical_statement(projection.admission_selector)).hexdigest() + '.json'
            )
            receipt_raw = admission.read_authority_file(admission._AUTHORITY_DIR, name)
            assert receipt_raw is not None
            issued = datetime.fromisoformat(fixture_json.loads(receipt_raw)['payload']['issued_at'])
        candidates = decision_candidates(p, pins, projection, source, issued=issued, now=datetime.now(UTC))
        assert candidates is not None
        if bridge is not None:
            if supervised:
                signatures = tuple(
                    bytes.fromhex(
                        __import__('json').loads(
                            admission.read_authority_file(admission._AUTHORITY_DIR, candidate.name)
                        )['signature']
                    )
                    for candidate in candidates
                )
            else:
                signatures = bridge.decisions(projection, candidates)
            for candidate, signature in zip(candidates, signatures, strict=True):
                expected = canonical_statement(
                    {'payload': __import__('json').loads(candidate.statement), 'signature': signature.hex()}
                )
                assert admission.read_authority_file(admission._AUTHORITY_DIR, candidate.name) == expected
        else:
            roots = {
                'runtime-root.pub': p.runtime_root.hex().encode('ascii'),
                'runtime-admission-root.pub': pins.admission_root.hex().encode('ascii'),
                'transition-root.pub': pins.transition_root.hex().encode('ascii'),
            }
            for candidate, key in zip(candidates, (akey, tkey), strict=True):
                roots[candidate.name] = canonical_statement(
                    {
                        'payload': __import__('json').loads(candidate.statement),
                        'signature': key.sign(candidate.statement).hex(),
                    }
                )
            monkeypatch.setattr(admission, 'read_authority_file', lambda _dir, name: roots.get(name))
            monkeypatch.setattr(transition, 'read_authority_file', lambda _dir, name: roots.get(name))
        if not real_public_proofs:
            monkeypatch.setattr(paired, 'committed_inventory_receipt_review', lambda connection: receipt)
        if native_parent:
            # Actual protected owner and canonical DB context, not synthetic
            # replacement/attempt/currentness. External typed inventory/provider
            # proof, appointment and role secrets remain fixture-only.
            from tests.integrations.result_parent_postgres_fixture_5562 import exercise_real_persisted_parent

            exercise_real_persisted_parent(
                p, keys, mkey, projection, args, native, native_hosts, expires, monkeypatch, native_bridge=bridge
            )
            return
        before = len(evaluations)
        with db.session.begin():
            checked = admission.read_current_remote_runtime_admission(**args)
            assert checked is not None
        used = len(evaluations) - before
        print('ADMISSION_FULL_LOCKED_SCOPE_EVALS', used, flush=True)
        assert used == 2, 'admission must independently evaluate two complete passes, not nested duplicate pairs'
        from app.infrastructure_automation import remote_facts_job_admission as job_stage

        phases = {}
        for mod, names in [
            (
                paired,
                (
                    '_stage_remote_facts_preparation',
                    '_read_paired_predecessors',
                    '_stage_replacement_revisions_and_audit',
                    '_review_replacement_readback',
                    '_review_replaced_target',
                ),
            ),
            (
                state_service,
                (
                    '_authority',
                    '_stage_remote_facts_job',
                    '_stage_remote_facts_worker_claim',
                    '_stage_remote_facts_attempt',
                ),
            ),
            (job_stage, ('_stage_runtime_admission_use', 'stage_job_execution')),
        ]:
            for name in names:
                original = getattr(mod, name)

                def trace(original=original, name=name):
                    def wrapped(*a, **kw):
                        start = time.monotonic()
                        try:
                            value = original(*a, **kw)
                            phases.setdefault(name, []).append((round(time.monotonic() - start, 3), value is not None))
                            return value
                        except Exception:
                            phases.setdefault(name, []).append((round(time.monotonic() - start, 3), False))
                            raise

                    return wrapped

                monkeypatch.setattr(mod, name, trace())
        db.session.remove()
        begin_security_review_transaction()
        try:
            start = time.monotonic()
            before_paired = len(evaluations)

            # A real signed decision projection is matched inside the same
            # paired transaction (the production owner uses this same check).
            def validate(predecessors):
                return (
                    predecessors.admission.target_authority_ref == projection.target_authority_ref
                    and decision.project_current_decisions(
                        p,
                        predecessors.ledger,
                        predecessors.preparation,
                        predecessors.review,
                        scope,
                        nonce=projection.nonce,
                        now=datetime.now(UTC),
                    )
                    == projection
                )

            staged = paired._stage_paired_runtime_activation(
                source_path='/fixture-source', _validate_predecessors=validate, **args
            )
            print(
                'REAL_PAIRED_ACTIVATION',
                round(time.monotonic() - start, 3),
                'success',
                staged is not None,
                'remaining',
                round((expires - datetime.now(UTC)).total_seconds(), 3),
                'phases',
                phases,
                flush=True,
            )
            assert staged is not None
            print('PAIRED_FULL_LOCKED_SCOPE_EVALS', len(evaluations) - before_paired, flush=True)
            assert len(evaluations) - before_paired <= 8, 'paired predecessors must share complete independent passes'
            assert db.session.query(JobExecution).count() == 1
            job = db.session.query(JobExecution).one()
            record = (
                db.session.query(AuditEvent)
                .filter_by(target_type=paired._TARGET, target_id=req['request_fingerprint'])
                .one()
                .metadata_json
            )
            assert job.expires_at == staged.expires_at
            lease = record['attempt_authority']
            assert datetime.fromisoformat(lease['freshness_expires_at']) == expires
            assert measured <= datetime.fromisoformat(lease['consumed_at']) < expires
            assert datetime.fromisoformat(lease['expires_at']) == job.expires_at
            assert expires < job.expires_at <= expires + timedelta(seconds=90)
            assert job.expires_at <= datetime.fromisoformat(lease['consumed_at']) + timedelta(seconds=90)
            assert lease['execution_authorized'] is False and lease['mutation_authorized'] is False
            print('SEPARATE_ATTEMPT_STAGED', round((job.expires_at - expires).total_seconds(), 3), flush=True)
            assert db.session.get(IntegrationInstance, intent.connection_id).enabled is False
            assert staged.execution_authorized is False
        finally:
            db.session.rollback()
        with db.session.begin():
            assert db.session.query(JobExecution).count() == 0

        with db.session.begin():
            assert (
                paired._stage_paired_runtime_activation(
                    source_path='/fixture-source', _validate_predecessors=lambda _: False, **args
                )
                is None
            )
            assert db.session.query(JobExecution).count() == 0
        original_read = paired._read_preparation_pass
        passes = 0

        def drift(*a, **kw):
            nonlocal passes
            passes += 1
            result = original_read(*a, **kw)
            return result if passes == 1 else None

        monkeypatch.setattr(paired, '_read_preparation_pass', drift)
        with db.session.begin():
            assert paired._stage_paired_runtime_activation(source_path='/fixture-source', **args) is None
            assert passes == 2 and db.session.query(JobExecution).count() == 0
        print('PAIRED_PROJECTION_AND_SECOND_PASS_DENIAL=PASS', flush=True)


def test_fixture_source_metadata_binds_exact_selected_ee_in_supervised_mode(monkeypatch):
    from scripts.devcontainer.worker_authority_observation import selected_ee_release

    ordinary = _source_metadata()
    monkeypatch.setenv('KAORI_QA_NATIVE_SUPERVISOR', '1')
    assert _source_metadata()['execution_environment_digest'] == selected_ee_release().manifest_digest
    monkeypatch.delenv('KAORI_QA_NATIVE_SUPERVISOR')
    assert _source_metadata() == ordinary


@pytest.mark.parametrize('old_window', ['elapsed', 'overlap', 'current', 'future'])
def test_source_only_remote_renewal_retains_expired_active_history(activation_store, monkeypatch, old_window):
    """Real locked PostgreSQL history: only nonoverlapping elapsed authority is historical."""
    from types import SimpleNamespace

    actor, checker, intent, validity = _credential_request(activation_store)
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    db.session.commit()
    db.session.remove()
    draft = credential_grants.request_remote_credential_grant_draft(
        actor_user_id=checker,
        principal_user_id=actor,
        intent=intent,
        validity=validity,
        reason_code='operational_access',
        allow_source_only_preparation=True,
    )
    target = db.session.get(AutomationCredentialScopeTarget, draft.id)
    fresh = ScopeAccessPolicyRevision.query.filter_by(policy_id=draft.id, revision_number=1).one()
    now = datetime.now(UTC)
    start = fresh.effective_from
    end = start - timedelta(seconds=1)
    if old_window == 'overlap':
        end = now - timedelta(microseconds=1)
        assert start < end <= now
    elif old_window == 'current':
        end = now + timedelta(minutes=1)
    elif old_window == 'future':
        end = now + timedelta(minutes=20)
    old_start = start - timedelta(minutes=20) if old_window != 'future' else now + timedelta(minutes=10)

    def fields(row, excluded):
        return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in excluded}

    historical = ScopeAccessPolicy(**fields(draft, {'id', 'created_at', 'updated_at', 'current_revision'}))
    historical.current_revision = 2
    db.session.add(historical)
    db.session.flush()
    db.session.add(AutomationCredentialScopeTarget(policy_id=historical.id, **fields(target, {'policy_id'})))
    common = dict(
        policy_id=historical.id,
        effective_from=old_start,
        effective_until=end,
        requested_by_user_id=checker,
        change_reason='operational_access',
    )
    db.session.add(ScopeAccessPolicyRevision(revision_number=1, lifecycle_status='draft', **common))
    db.session.add(
        ScopeAccessPolicyRevision(
            revision_number=2,
            lifecycle_status='active',
            approved_by_user_id=actor,
            approved_at=old_start,
            credential_evidence_ref='a' * 64,
            **common,
        )
    )
    previous_id, fresh_id, assignment, fresh_until = (
        historical.id,
        draft.id,
        target.assignment_id,
        fresh.effective_until,
    )
    db.session.commit()
    db.session.remove()
    proof = SimpleNamespace(issued_at=start - timedelta(minutes=1), expires_at=fresh_until + timedelta(minutes=1))
    monkeypatch.setattr(credential_grants, 'resolve_source_only_credential_evidence', lambda *a, **k: proof)
    kwargs = dict(actor_user_id=actor, connection_id=intent.connection_id, assignment_id=assignment, now=now)
    with db.session.begin():
        result = credential_grants.review_source_only_remote_credential_draft(**kwargs)
        if old_window == 'elapsed':
            assert result is not None and result.policy_id == fresh_id and result.execution_authorized is False
        else:
            assert result is None
        assert credential_grants.review_remote_credential_draft(**kwargs) is None
        assert db.session.get(ScopeAccessPolicy, previous_id).current_revision == 2
        assert db.session.get(ScopeAccessPolicy, fresh_id).current_revision == 1
        assert (
            ScopeAccessPolicyRevision.query.filter_by(policy_id=previous_id, revision_number=2).one().lifecycle_status
            == 'active'
        )


def test_access_confirmation_ref_binds_actor_source_and_current_queue(activation_store, monkeypatch):
    from app.infrastructure_automation import access_review_inbox

    actor, maker, checker, policy_id, _ = _activation_draft(activation_store)
    _disable_preparation_connection(policy_id)
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    connection_id = target.ansible_connection_id
    checker_user = db.session.get(User, checker)
    assert checker_user.is_super_admin
    assert security_review.is_local_super_checker(checker_user)
    assert len(access_review_inbox.checker_candidates(connection_id, checker)) == 1
    ref = access_review_inbox.access_confirmation_ref(connection_id, checker_user)
    assert ref and len(ref) == 64
    assert ref == access_review_inbox.access_confirmation_ref(connection_id, checker_user)
    assert access_review_inbox.access_confirmation_ref(connection_id + 999, checker_user) is None
    assert access_review_inbox.access_confirmation_ref(connection_id, db.session.get(User, maker)) != ref
    connection = db.session.get(IntegrationInstance, connection_id)
    original_metadata = dict(connection.metadata_json)
    connection.metadata_json = dict(original_metadata, source_validation={'changed': True})
    db.session.commit()
    assert access_review_inbox.access_confirmation_ref(connection_id, checker_user) != ref
    connection.metadata_json = original_metadata
    db.session.commit()
    assert access_review_inbox.access_confirmation_ref(connection_id, checker_user) == ref
    policy = db.session.get(ScopeAccessPolicy, policy_id)
    assignment = db.session.get(AutomationInventoryAssignment, target.assignment_id)
    assignment.enabled = False
    db.session.commit()
    assert access_review_inbox.access_confirmation_ref(connection_id, checker_user) != ref
    assert policy.current_revision == 1 and connection.enabled is False
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '0')
    assert access_review_inbox.access_confirmation_ref(connection_id, checker_user) is None


def test_access_confirmation_ref_changes_at_trust_expiry_with_current_credential(activation_store, monkeypatch):
    from app.infrastructure_automation import access_review_inbox

    _, _, checker, assignment_id, connection_id = _expired_console_renewal_fixture(activation_store)
    target = AutomationCredentialScopeTarget.query.filter_by(assignment_id=assignment_id).one()
    revision = ScopeAccessPolicyRevision.query.filter_by(policy_id=target.policy_id).one()
    # Synthetic persisted current row; no native credential grant or host access.
    now = datetime.now(UTC)
    revision.lifecycle_status = 'active'
    revision.approved_by_user_id = checker
    revision.approved_at = now
    trust = AutomationHostTrustRevision.query.filter_by(assignment_id=assignment_id).one()
    trust.effective_until = now + timedelta(seconds=2)
    db.session.commit()
    checker_user = db.session.get(User, checker)
    assert len(access_review_inbox.checker_candidates(connection_id, checker)) == 1

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp.astimezone(tz)

    stamp = now
    monkeypatch.setattr(access_review_inbox, 'datetime', Clock)
    before = access_review_inbox.access_confirmation_ref(connection_id, checker_user)
    stamp = now + timedelta(seconds=3)
    after = access_review_inbox.access_confirmation_ref(connection_id, checker_user)
    assert before and after and before != after
    assert ScopeAccessPolicyRevision.query.filter_by(policy_id=target.policy_id).count() == 1
    assert AutomationHostTrustRevision.query.filter_by(assignment_id=assignment_id).count() == 1


def test_runtime_identity_guard_exact_review_transition_in_postgresql(activation_store, monkeypatch):
    """Real scoped transactions/audit, synthetic target intent and no host access."""
    from app.infrastructure_automation import remote_activation_request as runtime
    from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent

    _, maker, checker, policy_id, _ = _activation_draft(activation_store)
    _disable_preparation_connection(policy_id)
    target = db.session.get(AutomationCredentialScopeTarget, policy_id)
    connection_id = target.ansible_connection_id
    maker_user = db.session.get(User, maker)
    checker_user = db.session.get(User, checker)
    monkeypatch.setenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW', '1')
    intent = SourceOnlyActivationIntent(
        connection_id,
        maker,
        SOURCE_CANDIDATE_SHA,
        'sha256:' + 'b' * 64,
        'c' * 64,
        'd' * 64,
        'e' * 64,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    monkeypatch.setattr(
        runtime,
        'review_source_only_activation_intent',
        lambda **kw: intent if kw['connection_id'] == connection_id and kw['actor_id'] == maker else None,
    )
    before = AuditEvent.query.count()
    maker_ref = runtime.runtime_confirmation_ref(connection_id, maker_user)
    assert maker_ref and maker_ref == runtime.runtime_confirmation_ref(connection_id, maker_user)
    assert runtime.runtime_confirmation_ref(connection_id, checker_user) is None
    assert runtime.runtime_confirmation_ref(connection_id + 999, maker_user) is None
    assert AuditEvent.query.count() == before
    # Pending authentication or other local writes must not get rolled back
    # by a read-only review guard. Assert the actual session state is retained.
    maker_user.email = 'synthetic-pending@test.invalid'
    assert runtime.runtime_confirmation_ref(connection_id, maker_user) is None
    assert maker_user in db.session.dirty and maker_user.email == 'synthetic-pending@test.invalid'
    db.session.rollback()
    request = runtime.request_remote_runtime_activation(connection_id=connection_id, actor_id=maker)
    assert request['execution_authorized'] is False
    assert runtime.runtime_confirmation_ref(connection_id, maker_user) is None
    checker_ref = runtime.runtime_confirmation_ref(connection_id, checker_user)
    assert checker_ref and checker_ref != maker_ref
    assert AuditEvent.query.count() == before + 1
    db.session.rollback()
    ack = runtime.acknowledge_remote_activation_request(
        connection_id=connection_id,
        maker_id=maker,
        checker_id=checker,
        request_fingerprint=request['request_fingerprint'],
    )
    assert ack['execution_authorized'] is False
    withdrawal_ref = runtime.runtime_confirmation_ref(connection_id, checker_user)
    maker_withdrawal = runtime.runtime_confirmation_ref(connection_id, maker_user)
    assert withdrawal_ref and withdrawal_ref != checker_ref and maker_withdrawal != withdrawal_ref
    assert AuditEvent.query.count() == before + 2
    assert db.session.get(IntegrationInstance, connection_id).enabled is False
    monkeypatch.setenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW', '0')
    assert runtime.runtime_confirmation_ref(connection_id, checker_user) is None
    assert AuditEvent.query.count() == before + 2


def test_reference_confirmation_guard_exact_host_in_postgresql(activation_store):
    actor_id, checker_id, intent = activation_store
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = {**connection.metadata_json, 'execution_enabled': False, 'mutation_authorized': False}
    db.session.commit()
    actor = db.session.get(User, actor_id)
    checker = db.session.get(User, checker_id)
    first = service.reference_confirmation_ref(connection.id, intent.host_id, actor)
    assert first is not None and len(first) == 64
    assert service.reference_confirmation_ref(connection.id, intent.host_id, checker) != first
    assert service.reference_confirmation_ref(connection.id, str(uuid4()), actor) is None
    assert service.reference_confirmation_ref(connection.id + 100, intent.host_id, actor) is None
    host = db.session.get(AutomationHostAsset, intent.host_id)
    host.name = 'changed-name'
    assert service.reference_confirmation_ref(connection.id, intent.host_id, actor) is None
    assert host in db.session.dirty
    db.session.commit()
    assert service.reference_confirmation_ref(connection.id, intent.host_id, actor) != first
    connection.enabled = True
    db.session.commit()
    assert service.reference_confirmation_ref(connection.id, intent.host_id, actor) is None
    _assert_no_writes()


def test_stale_reference_actions_no_writer_and_exact_return_in_postgresql(activation_store, monkeypatch):
    from inspect import unwrap
    from uuid import UUID

    from flask import session
    from flask_wtf.csrf import generate_csrf
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import host_routes

    actor_id, _, intent = activation_store
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled = False
    connection.readiness_status = 'validation_required'
    connection.metadata_json = dict(connection.metadata_json, execution_enabled=False, mutation_authorized=False)
    db.session.commit()
    actor = db.session.get(User, actor_id)
    host_id = UUID(intent.host_id)
    monkeypatch.setattr(host_routes, 'current_user', actor)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: False)
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **_: None)
    monkeypatch.setattr(host_routes, 'url_for', lambda endpoint, **kw: f'/plans?host={kw["access_reference_host"]}')
    with current_app.test_request_context():
        csrf = generate_csrf()
        csrf_raw = session['csrf_token']
    for writer in (
        'record_host_access_reference',
        'request_kubespray_metadata_grant',
        'request_import_review',
        'available_host_access_references',
        '_metadata_provider_id',
    ):
        monkeypatch.setattr(
            host_routes,
            writer,
            lambda *a, **kw: pytest.fail('Stale action reached external writer or credential lookup'),
        )
    link = unwrap(host_routes.link_access_reference)
    meta = unwrap(host_routes.request_metadata_review)
    imp = unwrap(host_routes.ssh_import_request)
    fields = {
        'csrf_token': csrf,
        'host_revision': intent.expected_host_revision,
        'scope_ref': intent.scope_ref,
        'secret_identity_id': intent.secret_identity_id,
        'secret_version': str(intent.expected_secret_version),
        'host_key_digest': intent.host_key_digest,
    }
    key = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    for handler, data in (
        (link, fields),
        (meta, {'csrf_token': csrf}),
        (imp, {'csrf_token': csrf, 'public_key': key}),
    ):
        with current_app.test_request_context('/ref', method='POST', data=data):
            session['csrf_token'] = csrf_raw
            response = handler(intent.connection_id, host_id)
            assert response.status_code == 303 and response.location == '/plans?host=' + intent.host_id
        with current_app.test_request_context('/ref', method='POST', data=data, headers={'HX-Request': 'true'}):
            session['csrf_token'] = csrf_raw
            body, code, headers = handler(intent.connection_id, host_id)
            assert (body, code, headers['HX-Redirect']) == ('', 204, '/plans?host=' + intent.host_id)

    def reject(handler, data, code, host=host_id):
        with current_app.test_request_context('/ref', method='POST', data=data):
            session['csrf_token'] = csrf_raw
            with pytest.raises(HTTPException) as refusal:
                handler(intent.connection_id, host)
            assert refusal.value.code == code

    reject(link, {**fields, 'host_revision': 'f' * 64}, 409)
    reject(link, {**fields, 'scope_ref': 'invalid'}, 400)
    reject(link, fields, 404, UUID(str(uuid4())))
    reject(imp, {'csrf_token': csrf, 'public_key': 'invalid'}, 400)
    reject(link, {**fields, 'csrf_token': 'invalid'}, 400)
    _assert_no_writes()
    assert AuditEvent.query.count() == 0


def test_combined_review_confirmation_exact_scope_in_postgresql(activation_store, monkeypatch):
    """Current real role locks, canonical request + independent decision; no actual host access."""
    from inspect import unwrap

    from flask import session
    from flask_wtf.csrf import generate_csrf
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import host_routes
    from app.infrastructure_automation import remote_combined_technical_request as ledger
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui
    from app.infrastructure_automation.remote_combined_technical_context import (
        CombinedTechnicalContextSnapshot,
        combined_target_authority_ref,
    )
    from app.infrastructure_automation.remote_combined_technical_source import (
        TECHNICAL_CANDIDATE_SHA,
        CombinedTechnicalSourceReview,
        combined_technical_source_fingerprint,
        combined_technical_source_policy_blobs,
    )
    from tests.integrations.test_remote_technical_context_summary_4800 import _context
    from tests.integrations.test_remote_technical_signed_handoff_4800 import _TARGETS

    _, maker, checker, policy_id, _ = _activation_draft(activation_store)
    _disable_preparation_connection(policy_id)
    connection_id = db.session.get(AutomationCredentialScopeTarget, policy_id).ansible_connection_id
    db.session.get(IntegrationInstance, connection_id).environment = 'development'
    maker_user, checker_user = db.session.get(User, maker), db.session.get(User, checker)
    role = maker_user.role_record
    permission = Permission(key='jobs.view', module='jobs', action='view')
    db.session.add(permission)
    db.session.flush()
    db.session.add(RolePermission(role_id=role.id, permission_id=permission.id))
    db.session.commit()
    monkeypatch.setenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW', '1')
    profile, policy = combined_technical_source_policy_blobs()
    source = CombinedTechnicalSourceReview(
        TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
    )
    ee = 'sha256:' + 'b' * 64
    context = replace(_context(), connection_id=connection_id)
    context = replace(
        context,
        target_authority_ref=combined_target_authority_ref(
            actor_id=maker,
            connection_id=connection_id,
            source_review_fingerprint=source.fingerprint,
            inventory_source_revision='a' * 40,
            inventory_store_binding=context.inventory_store_binding,
            host_registry_fingerprint=context.host_registry_fingerprint,
            access_prerequisite_fingerprint=context.host_access_fingerprint,
            targets=_TARGETS,
            execution_environment_digest=ee,
        ),
    )
    target = CombinedTechnicalContextSnapshot(
        context,
        _TARGETS,
        context.fingerprint(_TARGETS),
        source.revision,
        'a' * 40,
        ee,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    monkeypatch.setattr(
        ledger, 'read_combined_technical_context', lambda **kw: target if kw['actor_id'] == maker else None
    )
    monkeypatch.setattr(ui, 'read_combined_review_source', lambda: source)

    before = AuditEvent.query.count()
    maker_ref = ui.combined_confirmation_ref(connection_id, maker_user)
    assert maker_ref and maker_ref != target.context_fingerprint
    assert ui.combined_confirmation_ref(connection_id, maker_user) == maker_ref
    assert ui.combined_confirmation_ref(connection_id, checker_user) is None
    assert ui.combined_confirmation_ref(connection_id + 999, maker_user) is None

    maker_user.email = 'pending-technical@test.invalid'
    assert ui.combined_confirmation_ref(connection_id, maker_user) is None
    assert maker_user in db.session.dirty and maker_user.email == 'pending-technical@test.invalid'
    db.session.rollback()

    # Valid but stale request action must redirect, never call the writer.
    monkeypatch.setattr(host_routes, 'current_user', maker_user)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: False)
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **_: None)
    monkeypatch.setattr(host_routes, 'url_for', lambda *a, **kw: '/plans?technical_review=1')
    original_stage = ui.stage_review_action
    monkeypatch.setattr(ui, 'stage_review_action', lambda **_: pytest.fail('Stale review reached writer'))
    with current_app.test_request_context():
        csrf = generate_csrf()
        csrf_raw = session['csrf_token']

    handler = unwrap(host_routes.combined_technical_review)
    fields = {'csrf_token': csrf, 'operation': 'request', 'guard': target.context_fingerprint}
    for headers in ({}, {'HX-Request': 'true', 'HX-Target': 'automation-combined-review-slot'}):
        with current_app.test_request_context('/review', method='POST', data=fields, headers=headers):
            session['csrf_token'] = csrf_raw
            response = handler(connection_id)
            if headers:
                assert response[1] == 204 and response[2]['HX-Redirect'] == '/plans?technical_review=1'
            else:
                assert response.status_code == 303 and response.location == '/plans?technical_review=1'
    for bad, code in [({'guard': '0' * 64}, 409), ({'operation': 'withdraw'}, 409), ({'csrf_token': 'invalid'}, 400)]:
        with current_app.test_request_context('/review', method='POST', data=dict(fields, **bad)):
            session['csrf_token'] = csrf_raw
            with pytest.raises(HTTPException) as e:
                handler(connection_id)
            assert e.value.code == code
    assert AuditEvent.query.count() == before
    db.session.rollback()
    monkeypatch.setattr(ui, 'stage_review_action', original_stage)
    security_review.begin_security_review_transaction()
    request = ledger.stage_combined_request(
        source=source,
        actor_id=maker,
        connection_id=connection_id,
        now=datetime.now(UTC),
        expected_target_fingerprint=target.context_fingerprint,
    )
    assert request is not None
    db.session.commit()
    assert ui.combined_confirmation_ref(connection_id, maker_user) is None
    checker_ref = ui.combined_confirmation_ref(connection_id, checker_user)
    assert checker_ref and checker_ref != request.request_fingerprint and checker_ref != maker_ref
    assert AuditEvent.query.count() == before + 1

    # Each stale operation is only a return, not an implicit decision.
    def stale_action(actor, operation):
        monkeypatch.setattr(host_routes, 'current_user', actor)
        monkeypatch.setattr(ui, 'stage_review_action', lambda **_: pytest.fail('Stale decision reached writer'))
        with current_app.test_request_context(
            '/review',
            method='POST',
            data={'csrf_token': csrf, 'operation': operation, 'guard': request.request_fingerprint},
        ):
            session['csrf_token'] = csrf_raw
            response = handler(connection_id)
            assert response.status_code == 303
        monkeypatch.setattr(ui, 'stage_review_action', original_stage)

    stale_action(checker_user, 'acknowledge')
    assert AuditEvent.query.count() == before + 1
    db.session.rollback()
    security_review.begin_security_review_transaction()
    ack = ledger.stage_combined_acknowledgement(
        source=source,
        actor_id=maker,
        checker_id=checker,
        connection_id=connection_id,
        expected_request_fingerprint=request.request_fingerprint,
        now=datetime.now(UTC),
    )
    assert ack is not None
    db.session.commit()
    checker_withdrawal = ui.combined_confirmation_ref(connection_id, checker_user)
    maker_withdrawal = ui.combined_confirmation_ref(connection_id, maker_user)
    assert checker_withdrawal and maker_withdrawal and checker_withdrawal != maker_withdrawal
    assert checker_withdrawal != checker_ref
    stale_action(maker_user, 'withdraw')
    stale_action(checker_user, 'withdraw')
    assert AuditEvent.query.count() == before + 2
    assert db.session.get(IntegrationInstance, connection_id).enabled is False
    monkeypatch.setenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW', '0')
    assert ui.combined_confirmation_ref(connection_id, checker_user) is None
    assert JobExecution.query.count() == 0


def test_ssh_import_identity_confirmation_exact_pending_event_postgresql(activation_store, monkeypatch):
    """Actual isolated audit, notification, role locks, no OpenBao request."""
    from inspect import unwrap

    from flask import session
    from flask_wtf.csrf import generate_csrf
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import host_routes
    from app.infrastructure_automation import ssh_import_review as review

    actor_id, checker_id, intent = activation_store
    maker = db.session.get(User, actor_id)
    checker = db.session.get(User, checker_id)
    checker.username, checker.is_super_admin = 'super', True
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.environment, connection.enabled, connection.readiness_status = (
        'development',
        False,
        'validation_required',
    )
    connection.metadata_json = {**connection.metadata_json, 'execution_enabled': False, 'mutation_authorized': False}
    provider = IntegrationInstance(
        integration_type='secrets_pki',
        provider_key='openbao',
        adapter_key='openbao_http_v1',
        name='Fixture OpenBao',
        enabled=True,
        lifecycle_status='active',
        readiness_status='ready',
    )
    db.session.add(provider)
    db.session.flush()
    db.session.add(
        OpenBaoInstance(
            integration_instance_id=provider.id,
            ownership='internal',
            internal_slot='bundled',
            endpoint='https://secret-store:8200',
            cluster_id=str(uuid4()),
            auth_mount='approle',
            role_id='synthetic',
            secret_id='test-only',
        )
    )
    db.session.commit()
    monkeypatch.setattr(
        review, 'url_for', lambda _endpoint, connection_id, review_id: f'/review/{connection_id}/{review_id}'
    )
    public = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    connection_id = intent.connection_id
    db.session.rollback()
    review.request_import_review(connection_id, actor_id=actor_id, public_key=public)
    event = AuditEvent.query.filter_by(
        target_type='automation_ssh_import_review', action='automation.ssh_import.requested'
    ).one()
    review_id = event.id
    ref = review.import_confirmation_ref(connection_id, review_id, checker)
    assert ref and ref == review.import_confirmation_ref(connection_id, review_id, checker)
    assert review.import_confirmation_ref(connection_id, review_id + 1, checker) is None
    assert review.import_confirmation_ref(connection_id + 99, review_id, checker) is None
    assert review.import_confirmation_ref(connection_id, review_id, maker) is None
    # Immutable event drift and expiry refuse the old confirmation context.
    event = db.session.get(AuditEvent, review_id)
    prior = dict(event.metadata_json)
    event.metadata_json = dict(prior, fingerprint='SHA256:' + base64.b64encode(bytes(range(32))).decode().rstrip('='))
    db.session.commit()
    changed_ref = review.import_confirmation_ref(connection_id, review_id, checker)
    assert changed_ref and changed_ref != ref
    event = db.session.get(AuditEvent, review_id)
    event.metadata_json = dict(prior, fingerprint='SHA256:' + 'b' * 43)
    db.session.commit()
    assert review.import_confirmation_ref(connection_id, review_id, checker) is None
    event = db.session.get(AuditEvent, review_id)
    event.metadata_json = dict(prior, expires=(datetime.now(UTC) - timedelta(seconds=1)).isoformat())
    db.session.commit()
    assert review.import_confirmation_ref(connection_id, review_id, checker) is None
    event = db.session.get(AuditEvent, review_id)
    event.metadata_json = prior
    db.session.commit()
    assert review.import_confirmation_ref(connection_id, review_id, checker) == ref
    checker.email = 'pending-import@test.invalid'
    assert review.import_confirmation_ref(connection_id, review_id, checker) is None
    assert checker in db.session.dirty
    db.session.rollback()
    assert ref == review.import_confirmation_ref(connection_id, review_id, checker)

    monkeypatch.setattr(host_routes, 'current_user', checker)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: False)
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **_: None)
    monkeypatch.setattr(
        host_routes, 'url_for', lambda *a, **kw: '/plans?ssh_import_event=' + str(kw.get('ssh_import_event'))
    )
    monkeypatch.setattr(
        host_routes, 'review_import', lambda *a, **kw: pytest.fail('Stale review reached approval writer')
    )
    with current_app.test_request_context():
        csrf = generate_csrf()
        csrf_raw = session['csrf_token']
    handler = unwrap(host_routes.ssh_import_review)
    data = {'csrf_token': csrf, 'guard': ref}
    for headers in ({}, {'HX-Request': 'true', 'HX-Target': f'automation-ssh-import-review-content-{connection_id}'}):
        with current_app.test_request_context('/review', method='POST', data=data, headers=headers):
            session['csrf_token'] = csrf_raw
            response = handler(connection_id, review_id)
            if headers:
                assert (
                    response.status_code == 204
                    and response.headers['HX-Redirect'] == f'/plans?ssh_import_event={review_id}'
                )
            else:
                assert response.status_code == 303 and response.location == f'/plans?ssh_import_event={review_id}'
    for bad, code in [({'guard': '0' * 64}, 409), ({'csrf_token': 'invalid'}, 400)]:
        with current_app.test_request_context('/review', method='POST', data=dict(data, **bad)):
            session['csrf_token'] = csrf_raw
            with pytest.raises(HTTPException) as e:
                handler(connection_id, review_id)
            assert e.value.code == code
    assert AuditEvent.query.filter_by(target_type='automation_ssh_import_review').count() == 1
    db.session.rollback()
    with pytest.raises(review.ImportReviewDenied):
        review.review_import(connection_id, review_id, actor_id=checker_id, approve=True, expected_guard='0' * 64)
    db.session.rollback()
    review.review_import(connection_id, review_id, actor_id=checker_id, approve=True, expected_guard=ref)
    decision = AuditEvent.query.filter_by(
        target_type='automation_ssh_import_review', action='automation.ssh_import.approved'
    ).one()
    assert decision.metadata_json['provider_write'] is False
    assert review.import_confirmation_ref(connection_id, review_id, checker) is None
    assert AuditEvent.query.filter_by(target_type='automation_ssh_import_review').count() == 2
    assert JobExecution.query.count() == 0


def test_prerequisite_confirmation_uses_exact_metadata_without_diagnostic_or_queue(activation_store, monkeypatch):
    """Real local identity/role locks, selected source/host scope, no provider I/O."""
    from inspect import unwrap

    from flask import session
    from flask_wtf.csrf import generate_csrf
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import plan_routes
    from app.infrastructure_automation import preflight_identity as preflight

    _, maker, checker, policy_id, _ = _activation_draft(activation_store)
    _disable_preparation_connection(policy_id)
    connection_id = db.session.get(AutomationCredentialScopeTarget, policy_id).ansible_connection_id
    maker_user = db.session.get(User, maker)
    monkeypatch.setenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW', '1')
    before = AuditEvent.query.count()
    first = preflight.read_preflight_confirmation(connection_id, maker_user)
    assert first is not None and first.can_review is False
    assert first == preflight.read_preflight_confirmation(connection_id, maker_user)
    assert preflight.read_preflight_confirmation(connection_id + 99, maker_user) is None
    assert preflight.prerequisite_confirmation_ref(connection_id, db.session.get(User, checker)) != first.ref
    maker_user.email = 'pending-diagnostic@test.invalid'
    assert preflight.read_preflight_confirmation(connection_id, maker_user) is None
    assert maker_user in db.session.dirty
    db.session.rollback()
    connection = db.session.get(IntegrationInstance, connection_id)
    original = dict(connection.metadata_json)
    connection.metadata_json = dict(original, execution_environment_digest='sha256:' + 'f' * 64)
    db.session.commit()
    assert preflight.prerequisite_confirmation_ref(connection_id, maker_user) != first.ref
    connection.metadata_json = original
    db.session.commit()
    assert preflight.prerequisite_confirmation_ref(connection_id, maker_user) == first.ref
    host = db.session.query(AutomationHostAsset).first()
    old_name = host.name
    host.name = 'fixture-changed'
    db.session.commit()
    changed = preflight.prerequisite_confirmation_ref(connection_id, maker_user)
    assert changed and changed != first.ref
    # Preserve actual updated-at revision, never force an old fingerprint to match.
    host.name = old_name
    db.session.commit()
    final = preflight.read_preflight_confirmation(connection_id, maker_user)
    assert final is not None and final.can_review is False
    monkeypatch.setattr(plan_routes, 'current_user', maker_user)
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: False)
    monkeypatch.setattr(plan_routes, 'queue_transient_feedback', lambda **_: None)
    monkeypatch.setattr(plan_routes, 'url_for', lambda *a, **kw: '/plans?preflight_ref=' + str(kw.get('preflight_ref')))
    monkeypatch.setattr(
        plan_routes, '_check_preflight_from_ui', lambda *a, **kw: pytest.fail('Stale form reached diagnostic')
    )
    monkeypatch.setattr(
        plan_routes, 'dispatch_remote_preflight_review', lambda *a, **kw: pytest.fail('Stale form queued job')
    )
    with current_app.test_request_context():
        csrf = generate_csrf()
        csrf_raw = session['csrf_token']
    handler = unwrap(plan_routes.preflight_review)
    with current_app.test_request_context('/review', method='POST', data={'csrf_token': csrf, 'action': 'check'}):
        session['csrf_token'] = csrf_raw
        response = handler(connection_id)
        assert response.status_code == 303 and response.location == '/plans?preflight_ref=' + final.ref
    with current_app.test_request_context('/review', method='POST', data={'csrf_token': csrf, 'action': 'review'}):
        session['csrf_token'] = csrf_raw
        with pytest.raises(HTTPException) as e:
            handler(connection_id)
        assert e.value.code == 409
    with current_app.test_request_context('/review', method='POST', data={'csrf_token': 'invalid', 'action': 'check'}):
        session['csrf_token'] = csrf_raw
        with pytest.raises(HTTPException) as e:
            handler(connection_id)
        assert e.value.code == 400
    assert AuditEvent.query.count() == before and JobExecution.query.count() == 0
    monkeypatch.setenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW', '0')
    assert preflight.read_preflight_confirmation(connection_id, maker_user) is None


def test_verified_inventory_snapshot_does_not_require_review_renewal_after_expiry(activation_store, monkeypatch):
    """Real PostgreSQL audit + exact persisted OpenBao receipt projection; no provider publication."""
    from app.infrastructure_automation.kubernetes import inventory_publication_audit as reviews
    from app.infrastructure_automation.kubernetes.inventory_document import build_inventory_document
    from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied
    from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent, plan_inventory_store

    maker_id, checker_id, intent = activation_store
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled, connection.readiness_status = False, 'validation_required'
    connection.metadata_json = {**connection.metadata_json, 'execution_enabled': False, 'mutation_authorized': False}
    db.session.get(User, checker_id).is_super_admin = True
    for i in (2, 3):
        host = AutomationHostAsset(name=f'fixture-worker-{i}', environment='laboratory', address=f'10.0.0.{i}')
        db.session.add(
            AutomationInventoryAssignment(integration_instance_id=connection.id, host=host, role='worker', enabled=True)
        )
    provider = IntegrationInstance(
        integration_type='secrets_pki',
        provider_key='openbao',
        adapter_key='openbao_http_v1',
        name='Fixture OpenBao',
        enabled=True,
        lifecycle_status='active',
        readiness_status='ready',
    )
    db.session.add(provider)
    db.session.flush()
    cluster = str(uuid4())
    db.session.add(
        OpenBaoInstance(
            integration_instance_id=provider.id,
            ownership='internal',
            internal_slot='bundled',
            endpoint='https://secret-store:8200',
            cluster_id=cluster,
            auth_mount='approle',
            role_id='synthetic',
            secret_id='test-only',
        )
    )
    connection_id, provider_id = connection.id, provider.id
    db.session.commit()
    import certifi

    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'openbao')
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT', 'https://secret-store:8200')
    monkeypatch.setenv('INTEGRATION_OPENBAO_ALLOWED_ORIGINS', 'https://secret-store:8200')
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', certifi.where())
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_PROVIDER_ID', str(provider_id))
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_KV_MOUNT', 'kaori-automation')
    request_intent = LocalInventoryStoreIntent(
        connection_id, provider_id, cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18'
    )
    db.session.rollback()
    snapshot = plan_inventory_store(request_intent)
    monkeypatch.setattr(reviews, 'url_for', lambda *a, **kw: '/inventory')
    pending = reviews.record_inventory_review_request(
        request_intent, actor_id=maker_id, expected_snapshot=snapshot.fingerprint
    )
    reviews.record_inventory_review_decision(
        request_intent, actor_id=checker_id, expected_request=pending['request_fingerprint']
    )
    connection = db.session.get(IntegrationInstance, connection_id)
    assignments = AutomationInventoryAssignment.query.filter_by(
        integration_instance_id=connection_id, enabled=True
    ).all()
    document = build_inventory_document(
        connection,
        assignments,
        pod_cidr=request_intent.pod_cidr,
        service_cidr=request_intent.service_cidr,
        allow_source_only_preparation=True,
    )
    # Simulated already-committed historical readback, verified by the actual unchanged receipt validator.
    receipt = {
        'schema_version': 1,
        'provider_origin_sha256': sha256(b'https://secret-store:8200').hexdigest(),
        'source_repository': document['source_repository'],
        'source_sha': document['source_sha'],
        'pod_cidr': request_intent.pod_cidr,
        'service_cidr': request_intent.service_cidr,
        'provider_id': provider_id,
        'provider_key': 'openbao',
        'cluster_id': cluster,
        'mount': 'kaori-automation',
        'fingerprint': snapshot.fingerprint,
        'host_registry_fingerprint': document['host_registry_fingerprint'],
        'version': 1,
        'observed_at': datetime.now(UTC).isoformat(),
        'execution_authorized': False,
        'ansible_inventory_parser': 'verified',
        'ansible_core_version': ANSIBLE_CORE_VERSION,
    }
    connection.metadata_json = {**connection.metadata_json, 'local_inventory_store_receipt': receipt}
    db.session.commit()
    assert committed_inventory_receipt_review(connection).state == 'historical_aligned'
    count = AuditEvent.query.filter_by(target_type=reviews._TARGET).count()
    assert count == 2
    db.session.rollback()
    assert reviews.inventory_review_status(request_intent, viewer_id=maker_id) == 'verified'
    db.session.rollback()
    real_clock = reviews.datetime
    monkeypatch.setattr(
        reviews,
        'datetime',
        type('Later', (real_clock,), {'now': staticmethod(lambda tz: real_clock.now(tz) + timedelta(minutes=20))}),
    )
    assert reviews.inventory_review_status(request_intent, viewer_id=maker_id) == 'verified'
    db.session.rollback()
    with pytest.raises(InventoryPublicationReviewDenied):
        reviews.record_inventory_review_request(
            request_intent, actor_id=maker_id, expected_snapshot=snapshot.fingerprint
        )
    assert AuditEvent.query.filter_by(target_type=reviews._TARGET).count() == count
    db.session.rollback()
    changed = replace(request_intent, pod_cidr='10.234.64.0/18')
    different = plan_inventory_store(changed)
    assert different.fingerprint != snapshot.fingerprint
    assert reviews.inventory_review_status(changed, viewer_id=maker_id) == 'expired'
    db.session.rollback()
    new = reviews.record_inventory_review_request(changed, actor_id=maker_id, expected_snapshot=different.fingerprint)
    assert new['inventory_fingerprint'] == different.fingerprint and new['publication_authorized'] is False
    assert AuditEvent.query.filter_by(target_type=reviews._TARGET).count() == count + 1


def test_inventory_maker_confirmation_preserves_exact_preview_only(activation_store, monkeypatch):
    from inspect import unwrap

    from flask import session
    from flask_wtf.csrf import generate_csrf
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import inventory_maker_identity as identity
    from app.infrastructure_automation import plan_routes
    from app.infrastructure_automation.kubernetes import inventory_publication_audit as reviews
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent, plan_inventory_store

    maker_id, checker_id, intent = activation_store
    connection = db.session.get(IntegrationInstance, intent.connection_id)
    connection.enabled, connection.readiness_status = False, 'validation_required'
    connection.metadata_json = {**connection.metadata_json, 'execution_enabled': False, 'mutation_authorized': False}
    db.session.get(User, checker_id).is_super_admin = True
    for i in (2, 3):
        host = AutomationHostAsset(name=f'fixture-worker-{i}', environment='laboratory', address=f'10.0.0.{i}')
        db.session.add(
            AutomationInventoryAssignment(integration_instance_id=connection.id, host=host, role='worker', enabled=True)
        )
    provider = IntegrationInstance(
        integration_type='secrets_pki',
        provider_key='openbao',
        adapter_key='openbao_http_v1',
        name='Fixture OpenBao',
        enabled=True,
        lifecycle_status='active',
        readiness_status='ready',
    )
    db.session.add(provider)
    db.session.flush()
    cluster = str(uuid4())
    db.session.add(
        OpenBaoInstance(
            integration_instance_id=provider.id,
            ownership='internal',
            internal_slot='bundled',
            endpoint='https://secret-store:8200',
            cluster_id=cluster,
            auth_mount='approle',
            role_id='synthetic',
            secret_id='test-only',
        )
    )
    connection_id, provider_id = connection.id, provider.id
    db.session.commit()
    import certifi

    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'openbao')
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT', 'https://secret-store:8200')
    monkeypatch.setenv('INTEGRATION_OPENBAO_ALLOWED_ORIGINS', 'https://secret-store:8200')
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', certifi.where())
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_PROVIDER_ID', str(provider_id))
    monkeypatch.setenv('KAORI_LOCAL_INVENTORY_KV_MOUNT', 'kaori-automation')
    request_intent = LocalInventoryStoreIntent(
        connection_id, provider_id, cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18'
    )
    db.session.rollback()
    snapshot = plan_inventory_store(request_intent)

    maker = db.session.get(User, maker_id)
    generation = maker.auth_session_version
    assert generation > 0
    before = AuditEvent.query.count()
    monkeypatch.setattr(plan_routes, 'current_user', maker)
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: False)
    monkeypatch.setattr(plan_routes, 'queue_transient_feedback', lambda **kw: None)
    monkeypatch.setattr(
        plan_routes, 'url_for', lambda *a, **kw: '/inventory?inventory_confirm_ref=' + kw['inventory_confirm_ref']
    )
    monkeypatch.setattr(
        plan_routes, 'record_inventory_review_request', lambda *a, **kw: pytest.fail('Stale request reached writer')
    )
    handler = unwrap(plan_routes.inventory_publication_review)
    with current_app.test_request_context('/review', method='POST'):
        csrf = generate_csrf()
        csrf_raw = session['csrf_token']
    data = {
        'csrf_token': csrf,
        'action': 'request',
        'pod_cidr': request_intent.pod_cidr,
        'service_cidr': request_intent.service_cidr,
        'snapshot': snapshot.fingerprint,
    }
    with current_app.test_request_context('/review', method='POST', data=data):
        session['_user_id'] = f'{maker_id}:{generation}'
        session['csrf_token'] = csrf_raw
        response = handler(connection_id)
        assert response.status_code == 303
        draft = session[identity.DRAFT_KEY]
        ref = draft['ref']
        assert response.location == '/inventory?inventory_confirm_ref=' + ref
        assert identity.confirmation_matches(connection_id, ref, maker)
        assert not identity.confirmation_matches(connection_id + 1, ref, maker)
        assert not identity.confirmation_matches(connection_id, ref, db.session.get(User, checker_id))
        session['unrelated_old_token'] = 'must-not-survive'
        saved = identity.capture_for_rotation(
            {'purpose': 'inventory_snapshot_review', 'connection_id': connection_id, 'fingerprint': ref}, maker_id
        )
        assert saved == draft
        session.clear()
        session['_user_id'] = f'{maker_id}:{generation + 1}'
        identity.restore_after_rotation(saved, maker_id, generation + 1)
        assert session[identity.DRAFT_KEY]['generation'] == generation + 1
        assert 'csrf_token' not in session and 'unrelated_old_token' not in session
        assert identity.capture_for_rotation({'purpose': 'runtime_preparation_review'}, maker_id) is None
        assert not identity.confirmation_matches(connection_id, ref, maker)  # DB generation did not rotate
        maker.auth_session_version = generation + 1
        db.session.commit()
        assert identity.confirmation_matches(connection_id, ref, maker)
        restored = identity.preview_for_return(connection_id, ref, maker, fresh=True)
        assert restored['pod_cidr'] == request_intent.pod_cidr
        assert restored['review_snapshot'] == snapshot.fingerprint
        assert restored['review_sign_in_required'] is False
        assert restored['preview'] == {'control_planes': 1, 'workers': 2}
        session[identity.DRAFT_KEY] = {**saved, 'generation': generation + 1, 'expires_at': 1}
        assert not identity.confirmation_matches(connection_id, ref, maker)
    with current_app.test_request_context('/review', method='POST', data={**data, 'snapshot': '0' * 64}):
        session['_user_id'] = f'{maker_id}:{generation + 1}'
        session['csrf_token'] = csrf_raw
        with pytest.raises(HTTPException) as e:
            handler(connection_id)
        assert e.value.code == 409
        assert identity.DRAFT_KEY not in session
    with current_app.test_request_context(
        '/review',
        method='POST',
        data=data,
        headers={'HX-Request': 'true', 'HX-Target': 'automation-inventory-request-' + str(connection_id)},
    ):
        session['_user_id'] = f'{maker_id}:{generation + 1}'
        session['csrf_token'] = csrf_raw
        body, status, headers = handler(connection_id)
        assert status == 204 and body == ''
        current_ref = session[identity.DRAFT_KEY]['ref']
        assert headers['HX-Redirect'] == '/inventory?inventory_confirm_ref=' + current_ref
        assert '10.233' not in headers['HX-Redirect']
        changed_connection = db.session.get(IntegrationInstance, connection_id)
        original = dict(changed_connection.metadata_json)
        changed_connection.metadata_json = {**original, 'source_sha': 'e' * 40}
        db.session.commit()
        assert not identity.confirmation_matches(connection_id, current_ref, maker)
        assert 'error' in identity.preview_for_return(connection_id, current_ref, maker, fresh=True)
        changed_connection.metadata_json = original
        db.session.commit()
        assert identity.confirmation_matches(connection_id, current_ref, maker)
        dirty = db.session.get(User, maker_id)
        dirty.email = 'pending-change@test.invalid'
        assert not identity.confirmation_matches(connection_id, current_ref, maker)
        assert dirty in db.session.dirty
        db.session.rollback()
    assert AuditEvent.query.count() == before and JobExecution.query.count() == 0
    db.session.rollback()
    monkeypatch.setattr(reviews, 'url_for', lambda *a, **kw: '/inventory')
    reviews.record_inventory_review_request(request_intent, actor_id=maker_id, expected_snapshot=snapshot.fingerprint)
    with current_app.test_request_context():
        session['_user_id'] = f'{maker_id}:{generation + 1}'
        assert (
            identity.stage_preview(
                connection_id, maker, request_intent.pod_cidr, request_intent.service_cidr, snapshot.fingerprint
            )
            is None
        )
    assert AuditEvent.query.count() == before + 1
    assert JobExecution.query.count() == 0


def test_operator_console_modal_request_is_atomic_exact_and_non_authorizing(activation_store):
    from app.infrastructure_automation.operator_console_review import (
        ACTION,
        current_operator_attestation,
        operator_console_projection,
        stage_operator_attestation,
    )

    _, _, checker, assignment_id, connection_id = _expired_console_renewal_fixture(activation_store)
    assert operator_console_projection(connection_id, checker, now=datetime.now(UTC)) is None
    assert (
        ssh_trust_lifecycle.revoke_host_trust(
            actor_id=checker,
            connection_id=connection_id,
            assignment_id=assignment_id,
            expected_revision=1,
            expired_console_renewal=True,
        )
        == 2
    )
    now = datetime.now(UTC)
    projection = operator_console_projection(connection_id, checker, now=now)
    assert projection['state'] == 'ready' and len(projection['rows']) == 1
    prior = AutomationHostTrustRevision.query.filter_by(assignment_id=assignment_id, revision_number=1).one()
    observed = {
        str(assignment_id): 'SHA256:' + base64.b64encode(bytes.fromhex(prior.host_key_digest[7:])).decode().rstrip('=')
    }
    db.session.rollback()
    with pytest.raises(ValueError):
        stage_operator_attestation(
            connection_id,
            checker,
            batch_ref=projection['batch_ref'],
            observed={str(assignment_id): 'SHA256:' + 'A' * 43},
            now=now,
        )
    db.session.rollback()
    assert AuditEvent.query.filter_by(action=ACTION).count() == 0
    ref = stage_operator_attestation(
        connection_id, checker, batch_ref=projection['batch_ref'], observed=observed, now=now
    )
    db.session.commit()
    result = operator_console_projection(connection_id, checker, now=now)
    assert result['state'] == 'awaiting_custody' and result['request_ref'] == ref
    assert current_operator_attestation(connection_id, checker, ref, now=now, initial=True)
    assert current_operator_attestation(connection_id, checker, ref, now=now + timedelta(minutes=10)) is None
    assert (
        operator_console_projection(connection_id, checker, now=now + timedelta(minutes=10))['state']
        == 'review_required'
    )
    with pytest.raises(ValueError):
        stage_operator_attestation(
            connection_id, checker, batch_ref=projection['batch_ref'], observed=observed, now=now
        )
    db.session.rollback()
    assert AuditEvent.query.filter_by(action=ACTION).count() == 1
    assert AutomationHostTrustRevision.query.filter_by(assignment_id=assignment_id).count() == 2


def test_managed_ssh_request_read_uses_maker_view_lock_order(activation_store, monkeypatch):
    # Exercise real PostgreSQL row locks, while isolating the already-qualified
    # selection/field predicates. No provider, material, signer or evidence I/O.
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread

    from app.access.scope_policy import lock_explicit_permissions
    from app.infrastructure_automation import managed_ssh_evidence_request as requests

    actor_id, _, intent = activation_store
    app = current_app._get_current_object()
    required = {'integrations.manage', 'inventory.view', 'secrets_pki.view'}
    record = {'fixture': 'immutable-request'}
    event = AuditEvent(
        actor_user_id=actor_id,
        target_type=requests._TARGET,
        target_id=str(intent.connection_id),
        action=requests._ACTION,
        summary='Fixture owner request, no authority',
        metadata_json=record,
    )
    db.session.add(event)
    db.session.commit()
    event_id = event.id
    db.session.rollback()

    monkeypatch.setattr(requests, '_REQUIRED', required)
    monkeypatch.setattr(requests, '_selection_rows', lambda *_: (None, []))
    monkeypatch.setattr(requests, 'request_matches', lambda r, *args, **kwargs: r == record)
    old_latest = requests._latest
    first_read = Event()
    view_locked = Event()
    main_thread = current_thread()

    def latest(connection_id, *, lock):
        result = old_latest(connection_id, lock=lock)
        if current_thread() != main_thread and not first_read.is_set():
            first_read.set()
            assert view_locked.wait(10)
        return result

    monkeypatch.setattr(requests, '_latest', latest)

    def observe():
        with app.app_context():
            return requests.current_managed_request(
                connection_id=intent.connection_id,
                plan_ref='a' * 64,
                install_ref='b' * 64,
                now=datetime.now(UTC),
            )

    # The actual UI locks actor/role/permissions, and then reads the latest
    # event FOR UPDATE. A controller holding the event first deadlocks here.
    assert lock_explicit_permissions(actor_id, required)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(observe)
        assert first_read.wait(10)
        view_locked.set()
        ui_event = None
        try:
            db.session.execute(text("SET LOCAL lock_timeout = '3s'"))
            ui_event = old_latest(intent.connection_id, lock=True).id
        finally:
            db.session.rollback()
        assert future.result(timeout=12) == record
        assert ui_event == event_id


def test_completed_expired_console_observation_can_start_one_fresh_generation(activation_store, monkeypatch):
    import json

    from app.infrastructure_automation.operator_console_review import (
        ACTION,
        current_operator_attestation,
        operator_console_projection,
        stage_operator_attestation,
    )

    _, _, checker, assignment_id, connection_id = _expired_console_renewal_fixture(activation_store)
    assert (
        ssh_trust_lifecycle.revoke_host_trust(
            actor_id=checker,
            connection_id=connection_id,
            assignment_id=assignment_id,
            expected_revision=1,
            expired_console_renewal=True,
        )
        == 2
    )
    now = datetime.now(UTC)
    projection = operator_console_projection(connection_id, checker, now=now)
    previous = AutomationHostTrustRevision.query.filter_by(assignment_id=assignment_id, revision_number=1).one()
    public_key = previous.public_key
    observed = {
        str(assignment_id): 'SHA256:'
        + base64.b64encode(bytes.fromhex(previous.host_key_digest[7:])).decode().rstrip('=')
    }
    db.session.rollback()
    first_ref = stage_operator_attestation(
        connection_id, checker, batch_ref=projection['batch_ref'], observed=observed, now=now
    )
    db.session.commit()
    first = current_operator_attestation(connection_id, checker, first_ref, now=now)
    target = ssh_trust_authority.ConsoleTarget(**json.loads(first)['targets']['targets'][0]['target'])
    root = Ed25519PrivateKey.generate()
    expires = now + timedelta(hours=1)
    payload = {
        'schema': 'kaori.automation.ssh_console_evidence.v1',
        'state': 'active',
        'target': asdict(target),
        'source_kind': 'independent_console',
        'console_asset_ref': 'c' * 64,
        'public_key': public_key,
        'verified_at': now.isoformat(),
        'expires_at': expires.isoformat(),
    }
    artifact = canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})
    files = {
        'root.pub': root.public_key().public_bytes_raw().hex().encode(),
        ssh_trust_authority.console_evidence_name(target): artifact,
    }
    monkeypatch.setattr(ssh_trust_authority, '_read_console_file', files.get)
    assert operator_console_projection(connection_id, checker, now=now)['state'] == 'evidence_available'
    renewed = operator_console_projection(connection_id, checker, now=expires)
    assert renewed['state'] == 'renewable'
    assert renewed['batch_ref'] != projection['batch_ref']
    with pytest.raises(ValueError):
        stage_operator_attestation(
            connection_id, checker, batch_ref=projection['batch_ref'], observed=observed, now=expires
        )
    db.session.rollback()
    ref = stage_operator_attestation(
        connection_id, checker, batch_ref=renewed['batch_ref'], observed=observed, now=expires
    )
    db.session.commit()
    assert ref != first_ref
    assert current_operator_attestation(connection_id, checker, first_ref, now=expires, initial=True) is None
    current = json.loads(current_operator_attestation(connection_id, checker, ref, now=expires, initial=True))
    assert current['attestation']['previous_refs'] == {str(assignment_id): 'sha256:' + sha256(artifact).hexdigest()}
    assert operator_console_projection(connection_id, checker, now=expires)['state'] == 'awaiting_custody'
    assert (
        operator_console_projection(connection_id, checker, now=expires + timedelta(minutes=10))['state']
        == 'review_required'
    )
    with pytest.raises(ValueError):
        stage_operator_attestation(
            connection_id, checker, batch_ref=renewed['batch_ref'], observed=observed, now=expires
        )
    db.session.rollback()
    assert AuditEvent.query.filter_by(action=ACTION).count() == 2
    assert AutomationHostTrustRevision.query.filter_by(assignment_id=assignment_id).count() == 2
