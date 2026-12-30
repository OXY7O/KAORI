"""Disposable native TLS + PostgreSQL fixtures for managed SSH publication.

The synthetic root and installer mounts belong only to an isolated fixture.
No external service, real host, user accounts, or current project data.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import text

from app.common.credential_version_proof import canonical_statement
from app.common.kubespray_contracts import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    KUBESPRAY_RELEASE,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
)
from app.extensions.db import db
from app.infrastructure_automation import managed_ssh_evidence_status
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION, READ_ONLY_FACTS_OPERATION
from app.infrastructure_automation.host_access_reference import (
    HostAccessReferenceEvidence,
    assess_scoped_host_access_references,
)
from app.infrastructure_automation.host_enrollment import host_revision
from app.infrastructure_automation.provider_operations import (
    AUTOMATION_PROVIDER_OPERATIONS_EXTENSION,
    AutomationProviderOperations,
)
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    local_inventory_deployment_ref,
)
from app.models.audit import AuditEvent
from app.models.automation import AutomationHostAccessBinding, AutomationHostAsset, AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
from app.models.rbac import Permission, RolePermission
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.secrets_pki import (
    SecretCredentialIssuerRevision,
    SecretIdentity,
    SecretInventoryCollectionState,
    SecretProviderRepresentation,
    SecretVersionObservation,
)
from app.secrets_pki import issuer_authority
from scripts.devcontainer.credential_evidence_intake import qualify_current_publication_selection
from tests.integrations.test_issuer_lifecycle_postgresql_5245 import _setup


@contextmanager
def committed_fixture(value, signer):
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_PG_FIXTURE') == '1'
    assert os.geteuid() == 0
    os.environ.update(
        APP_ENV='development',
        KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW='1',
        KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID='1',
        KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT='kaori-automation',
        KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT='development',
        KAORI_INTERNAL_SECRET_STORE_PROVIDER='openbao',
        KAORI_INTERNAL_SECRET_STORE_ENDPOINT='https://secret-store:8200',
    )
    app = Flask(__name__)
    app.config.update(
        APP_ENV='development',
        TESTING=True,
        INTEGRATION_CREDENTIAL_KEY=Fernet.generate_key().decode(),
        SQLALCHEMY_DATABASE_URI='postgresql://postgres:fixture-only@postgres:5432/kaori_fixture',
        SQLALCHEMY_ENGINE_OPTIONS={'isolation_level': 'READ COMMITTED', 'connect_args': {'connect_timeout': 5}},
    )
    db.init_app(app)

    def forbidden(*args, **kwargs):
        raise AssertionError('Unrelated provider operation prohibited in fixture')

    app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION] = AutomationProviderOperations(
        local_inventory_deployment_ref, forbidden, forbidden
    )

    authority = Path('/fixture-authority-write')
    read_only = Path('/fixture-authority-read')
    assert authority.is_dir() and read_only.is_dir()
    assert os.statvfs(read_only).f_flag & os.ST_RDONLY
    assert not os.statvfs(authority).f_flag & os.ST_RDONLY
    previous = issuer_authority._AUTHORITY_DIR
    issuer_authority._AUTHORITY_DIR = read_only
    previous_status = managed_ssh_evidence_status.DIRECTORY
    managed_ssh_evidence_status.DIRECTORY = read_only
    selected = value.native
    deployment = selected.deployment
    scope, binding = deployment.scope, deployment.transit
    now = datetime.now(UTC)
    pin = signer.public_key().public_bytes_raw().hex().encode()
    evidence = dict(
        schema='kaori.secrets.issuer_deployment.v1',
        state='active',
        scope=asdict(scope),
        transit=asdict(binding),
        key_sha256=binding.key_sha256,
        source_owner_id=deployment.source_owner_id,
        checker_id=deployment.checker_id,
        issued_at=(now - timedelta(minutes=2)).isoformat(),
        expires_at=(now + timedelta(hours=3)).isoformat(),
    )
    raw = canonical_statement(dict(payload=evidence, signature=signer.sign(canonical_statement(evidence)).hex()))
    files = [('root.pub', pin), ('deployment-' + scope.deployment_ref + '.json', raw)]
    previous_ref = None
    if os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_ROLLOVER') == '1':
        # Synthetic history only: signed receipt with unchanged authority and expired interval.
        archived_payload = {
            **evidence,
            'issued_at': (now - timedelta(hours=4)).isoformat(),
            'expires_at': (now - timedelta(hours=3)).isoformat(),
        }
        archived = canonical_statement(
            dict(payload=archived_payload, signature=signer.sign(canonical_statement(archived_payload)).hex())
        )
        previous_ref = sha256(archived).hexdigest()
        files.append((f'.expired-deployment-{scope.deployment_ref}.json-{previous_ref}', archived))
        earliest_payload = {
            **archived_payload,
            'issued_at': (now - timedelta(hours=7)).isoformat(),
            'expires_at': (now - timedelta(hours=6)).isoformat(),
        }
        earliest = canonical_statement(
            dict(payload=earliest_payload, signature=signer.sign(canonical_statement(earliest_payload)).hex())
        )
        files.append((f'.expired-deployment-{scope.deployment_ref}.json-{sha256(earliest).hexdigest()}', earliest))
    for filename, data in files:
        path = authority / filename
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o444)
    try:
        with app.app_context():
            assert db.engine.dialect.name == 'postgresql'
            with db.engine.connect() as conn:
                assert conn.scalar(text('SELECT current_database()')) == 'kaori_fixture'
            _setup(db.engine)
            AuditEvent.__table__.create(db.engine)
            extra = (
                AutomationHostAsset,
                AutomationInventoryAssignment,
                SecretIdentity,
                SecretProviderRepresentation,
                SecretVersionObservation,
                SecretInventoryCollectionState,
                AutomationHostAccessBinding,
                AutomationCredentialScopeTarget,
            )
            db.Model.metadata.create_all(bind=db.engine, tables=[model.__table__ for model in extra])
            observed = now - timedelta(seconds=1)
            with db.session.begin():
                row = db.session.query(OpenBaoInstance).one()
                row.ownership = 'internal'
                row.internal_slot = 'bundled'
                row.endpoint = binding.endpoint
                row.cluster_id = binding.cluster_id
                row.tls_ca_pem = None
                connection = IntegrationInstance(
                    id=2,
                    integration_type='configuration_automation',
                    provider_key='ansible',
                    adapter_key='ansible',
                    name='synthetic-source',
                    environment='development',
                    enabled=False,
                    lifecycle_status='active',
                    readiness_status='validation_required',
                    metadata_json=dict(
                        execution_enabled=False,
                        mutation_authorized=False,
                        source_repository=REPOSITORY,
                        source_sha=SOURCE_CANDIDATE_SHA,
                        profile_key=PROFILE_KEY,
                        ansible_core_version=ANSIBLE_CORE_VERSION,
                        ansible_runner_version=ANSIBLE_RUNNER_VERSION,
                        kubespray_release=KUBESPRAY_RELEASE,
                        execution_environment_digest='sha256:' + 'e' * 64,
                        source_validation=dict(
                            status='source_checked',
                            repository=REPOSITORY,
                            revision=SOURCE_CANDIDATE_SHA,
                            profile_key=PROFILE_KEY,
                            checked_files=5,
                            operation_authorized=False,
                        ),
                    ),
                )
                db.session.add(connection)
                db.session.add(
                    Permission(
                        id=7, key=CREDENTIAL_USE_PERMISSION, module='secrets_pki', action='use_automation_credential'
                    )
                )
                for identity, key in enumerate(('integrations.manage', 'inventory.view', 'jobs.execute'), start=8):
                    db.session.add(Permission(id=identity, key=key, module=key.split('.')[0], action=key.split('.')[1]))
                db.session.flush()
                for permission_id in (5, 6, 7, 8, 9, 10):
                    db.session.add(RolePermission(role_id=1, permission_id=permission_id))
                identity = SecretIdentity(id=selected.selector.secret_identity_id, lifecycle_status='discovered')
                db.session.add(identity)
                db.session.flush()
                representation = SecretProviderRepresentation(
                    id=selected.selector.representation_id,
                    secret_identity_id=identity.id,
                    integration_instance_id=1,
                    provider_key='openbao',
                    provider_namespace='',
                    mount='kaori-automation',
                    path=selected.path,
                    path_sha256=selected.selector.credential.path_sha256,
                    current_version=1,
                    oldest_version=1,
                    max_versions=10,
                    cas_required=False,
                    last_observed_at=observed,
                )
                db.session.add(representation)
                db.session.flush()
                db.session.add(
                    SecretVersionObservation(
                        representation_id=representation.id,
                        version=1,
                        provider_created_time=selected.selector.credential.provider_created_time,
                        destroyed=False,
                        last_observed_at=observed,
                    )
                )
                db.session.add(
                    SecretInventoryCollectionState(
                        integration_instance_id=1,
                        provider_namespace='',
                        mount='kaori-automation',
                        status='ready',
                        observed_count=1,
                        last_observed_at=observed,
                        last_committed_at=observed,
                    )
                )
                db.session.add(
                    SecretCredentialIssuerRevision(
                        integration_instance_id=1,
                        provider_key='openbao',
                        provider_namespace='',
                        mount='kaori-automation',
                        revision_number=selected.selector.issuer_revision,
                        lifecycle_status='active',
                        algorithm='ed25519',
                        public_key_hex=value.verification_key_hex,
                        key_sha256=binding.key_sha256,
                        deployment_ref=scope.deployment_ref,
                        evidence_ref=value.issuer_evidence_ref,
                        requested_by_user_id=deployment.source_owner_id,
                        approved_by_user_id=deployment.checker_id,
                        approved_at=observed,
                        effective_from=observed,
                        effective_until=now + timedelta(hours=2),
                        recorded_by_user_id=deployment.checker_id,
                        recorded_at=observed,
                    )
                )
                for i in range(3):
                    host = AutomationHostAsset(
                        id=str(uuid4()),
                        name=f'fixture-host-{i}',
                        environment='development',
                        address=f'192.0.2.{10 + i}',
                        ssh_port=22,
                    )
                    db.session.add(host)
                    db.session.flush()
                    db.session.add(
                        AutomationInventoryAssignment(
                            integration_instance_id=2,
                            host_id=host.id,
                            role='control_plane' if i == 0 else 'worker',
                            enabled=True,
                        )
                    )
            with db.session.begin():
                connection = db.session.get(IntegrationInstance, 2)
                provider = db.session.get(IntegrationInstance, 1)
                representation = db.session.get(SecretProviderRepresentation, selected.selector.representation_id)
                collection = db.session.query(SecretInventoryCollectionState).one()
                version = db.session.query(SecretVersionObservation).one()
                ref = local_inventory_deployment_ref(
                    provider, namespace='', mount='kaori-automation', environment='development', lock=True
                )
                assert ref
                for assignment in db.session.query(AutomationInventoryAssignment).order_by(
                    AutomationInventoryAssignment.id
                ):
                    digest = 'sha256:' + 'f' * 64
                    review = assess_scoped_host_access_references(
                        evidence=HostAccessReferenceEvidence(
                            connection,
                            assignment,
                            provider,
                            representation,
                            collection,
                            version,
                            datetime.now(UTC),
                            ref,
                        ),
                        host_key_digest=digest,
                        allow_source_only_preparation=True,
                    )
                    assert review.state == 'references_recorded', review.reason_code
                    revision = host_revision(assignment)
                    db.session.add(
                        AutomationHostAccessBinding(
                            assignment_id=assignment.id,
                            secret_representation_id=representation.id,
                            secret_version=1,
                            host_revision=revision,
                            reference_fingerprint=review.fingerprint,
                            host_key_digest=digest,
                            recorded_by_user_id=1,
                        )
                    )
                    for operation, source in (
                        (READ_ONLY_FACTS_OPERATION, SOURCE_CANDIDATE_SHA),
                        (REMOTE_PLAYBOOK, REMOTE_CANDIDATE_SHA),
                    ):
                        policy = ScopeAccessPolicy(
                            principal_user_id=1,
                            permission_key=CREDENTIAL_USE_PERMISSION,
                            integration_instance_id=1,
                            scope_level='automation_credential',
                            provider_namespace='',
                            mount='kaori-automation',
                            current_revision=1,
                        )
                        db.session.add(policy)
                        db.session.flush()
                        db.session.add(
                            AutomationCredentialScopeTarget(
                                policy_id=policy.id,
                                ansible_connection_id=2,
                                assignment_id=assignment.id,
                                host_id=assignment.host_id,
                                host_revision=revision,
                                reference_fingerprint=review.fingerprint,
                                secret_identity_id=representation.secret_identity_id,
                                secret_representation_id=representation.id,
                                secret_version=1,
                                source_revision=source,
                                profile_key=PROFILE_KEY,
                                operation_key=operation,
                            )
                        )
                        db.session.add(
                            ScopeAccessPolicyRevision(
                                policy_id=policy.id,
                                revision_number=1,
                                lifecycle_status='draft',
                                requested_by_user_id=1,
                                effective_from=observed,
                                effective_until=now + timedelta(minutes=40),
                                change_reason='operational_access',
                            )
                        )
            original = qualify_current_publication_selection(connection_id=2, now=datetime.now(UTC), managed=True)
            if previous_ref is not None:
                from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, select_role_plan
                from tests.unit.test_managed_ssh_evidence_plan import PROJECT

                # This is a name-only historical counterfactual; no expired receipt is admitted.
                old = replace(
                    original,
                    native=replace(
                        original.native, deployment=replace(original.native.deployment, evidence_ref=previous_ref)
                    ),
                    managed_receipt_lineage=None,
                )
                old_plan = managed_evidence_plan(old, project=PROJECT, connection_id=2, now=datetime.now(UTC))
                assert (
                    managed_evidence_plan(original, project=PROJECT, connection_id=2, now=datetime.now(UTC)) != old_plan
                )
                original = select_role_plan(
                    original, project=PROJECT, connection_id=2, expected=old_plan.fingerprint, now=datetime.now(UTC)
                )
                assert (
                    managed_evidence_plan(original, project=PROJECT, connection_id=2, now=datetime.now(UTC)) == old_plan
                )
                assert len(original.managed_receipt_lineage.history) == 2
                assert original.managed_receipt_lineage.history[0] != previous_ref
                assert original.managed_receipt_lineage.anchor_ref == previous_ref
                assert original.native.deployment.evidence_ref != previous_ref
                print('MANAGED_NATIVE_EXACT_RENEWAL_ROLE_LINEAGE=PASS; old names, current signed receipt', flush=True)
            db.session.rollback()
            assert original.native.selector == selected.selector
            assert original.native.path == selected.path
            print('MANAGED_POSTGRES_COMMITTED_SIX_DRAFTS_QUALIFIED=PASS', flush=True)
            yield original
            db.session.rollback()
    finally:
        issuer_authority._AUTHORITY_DIR = previous
        managed_ssh_evidence_status.DIRECTORY = previous_status
