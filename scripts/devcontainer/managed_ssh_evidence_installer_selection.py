"""Protected installer-only enrollment metadata, independent of six drafts.

This does not create any draft, authorize proof or read a provider value. A
separately signed issuer installation and exact enrolled public receipt are
required. Runtime still requires the canonical six committed drafts and the
explicit owner request.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import select

from app.common.credential_version_proof import canonical_statement, provider_credential_version_statement
from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import qualify_credential_metadata_selection
from app.infrastructure_automation.host_access_reference import (
    _current_collection,
    _current_secret_version,
    _matching_provider_source,
    _qualified_secret_representation,
)
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    resolve_local_inventory_scope,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import (
    EnrolledSSHVersion,
    require_enrolled_scope,
)
from app.models.integration import IntegrationInstance
from app.models.secrets_pki import (
    SecretIdentity,
    SecretInventoryCollectionState,
    SecretProviderRepresentation,
    SecretVersionObservation,
)
from app.secrets_pki.issuer_authority import _read_authority_file
from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from scripts.devcontainer.managed_issuer_host_controller import verify_install_permit


def _deny():
    return ValueError('Managed SSH installer enrollment selection refused.')


def qualify_installer_selection(*, raw_issuer_install, project, source, receipt, now: datetime):
    """Rollback-only exact committed enrolled version before any access drafts."""
    try:
        if (
            not local_security_review_enabled()
            or type(receipt) is not EnrolledSSHVersion
            or now.utcoffset() != timedelta(0)
        ):
            raise _deny()
        pin = _read_authority_file('root.pub')
        permit = verify_install_permit(
            raw_issuer_install, bytes.fromhex(pin.decode('ascii').strip()), project=project, source=source, now=now
        )
        connection = db.session.get(
            IntegrationInstance, permit.connection_id, populate_existing=True, with_for_update=True
        )
        provider = db.session.get(
            IntegrationInstance, permit.issuer_instance_id, populate_existing=True, with_for_update=True
        )
        if (
            connection is None
            or provider is None
            or connection.environment != 'development'
            or connection.enabled is not False
            or connection.integration_type != 'configuration_automation'
            or connection.provider_key != 'ansible'
            or connection.lifecycle_status != 'active'
            or not is_source_only_inventory_preparation(connection)
            or provider.provider_key != 'openbao'
            or receipt.cluster_id != permit.cluster_id
        ):
            raise _deny()
        scope = resolve_local_inventory_scope(permit.issuer_instance_id, 'kaori-automation')
        require_enrolled_scope(scope, receipt)
        collection = db.session.scalar(
            select(SecretInventoryCollectionState)
            .where(
                SecretInventoryCollectionState.integration_instance_id == provider.id,
                SecretInventoryCollectionState.provider_namespace == '',
                SecretInventoryCollectionState.mount == 'kaori-automation',
            )
            .with_for_update(of=SecretInventoryCollectionState)
            .execution_options(populate_existing=True)
        )
        rows = (
            db.session.execute(
                select(SecretProviderRepresentation)
                .where(
                    SecretProviderRepresentation.integration_instance_id == provider.id,
                    SecretProviderRepresentation.provider_namespace == '',
                    SecretProviderRepresentation.mount == 'kaori-automation',
                    SecretProviderRepresentation.provider_key == 'openbao',
                    SecretProviderRepresentation.representation_role == 'material_authority',
                    SecretProviderRepresentation.observation_status == 'observed',
                )
                .order_by(SecretProviderRepresentation.id)
                .limit(201)
                .with_for_update(of=SecretProviderRepresentation)
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        records = [row for row in rows if row.path == 'ssh-enrollment/' + receipt.record_id]
        if (
            collection is None
            or len(rows) != collection.observed_count
            or not 0 < len(rows) <= 200
            or any(row.last_observed_at != collection.last_observed_at for row in rows)
            or len(records) != 1
        ):
            raise _deny()
        representation = records[0]
        identity = db.session.get(
            SecretIdentity, representation.secret_identity_id, populate_existing=True, with_for_update=True
        )
        version = db.session.scalar(
            select(SecretVersionObservation)
            .where(
                SecretVersionObservation.representation_id == representation.id,
                SecretVersionObservation.version == 1,
            )
            .with_for_update(of=SecretVersionObservation)
            .execution_options(populate_existing=True)
        )
        if (
            identity is None
            or version is None
            or not _qualified_secret_representation(identity, representation)
            or not _matching_provider_source(connection, provider, representation)
            or not _current_collection(representation, collection, now)
            or not _current_secret_version(representation, version, now)
            or representation.current_version != 1
            or datetime.fromisoformat(version.provider_created_time) != receipt.created_at
        ):
            raise _deny()
        qualified = qualify_credential_metadata_selection(
            integration_instance_id=provider.id,
            representation_id=representation.id,
            secret_identity_id=identity.id,
            secret_version=1,
            provider_namespace='',
            mount='kaori-automation',
            now=now,
        )
        if qualified is None or qualified.approved_at is None or not qualified.approved_at <= now:
            raise _deny()
        deployment = qualified.deployment
        if (
            deployment.scope.deployment_ref != permit.deployment_ref
            or deployment.transit.cluster_id != permit.cluster_id
            or deployment.transit.key_sha256 != permit.key_sha256
            or deployment.source_owner_id != permit.source_owner_id
            or deployment.checker_id != permit.checker_id
        ):
            raise _deny()
        expires = min(now + timedelta(hours=1), qualified.effective_until, deployment.expires_at, permit.expires_at)
        if (
            not now + timedelta(seconds=300) < expires
            or provider_credential_version_statement(qualified.selector, issued_at=now, expires_at=expires) is None
        ):
            raise _deny()
        native = NativeCredentialSelection(qualified.selector, deployment, representation.path)
        _paths(native)
        # Deliberately distinct installer-only cohort marker: this never
        # equals a committed draft cohort or authorizes a runtime attempt.
        reference = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.local.managed_ssh_installer_scope.v1',
                    'issuer_install_ref': permit.evidence_ref,
                    'connection_id': permit.connection_id,
                    'record': receipt.record_id,
                    'representation_id': representation.id,
                    'version': 1,
                    'created_at': receipt.created_at.isoformat(),
                }
            )
        ).hexdigest()
        from scripts.devcontainer.managed_ssh_receipt_lineage import bind_managed_receipt_lineage

        selection = PublicationSelection(
            native,
            now,
            expires,
            reference,
            qualified.issuer_evidence_ref,
            qualified.verification_key.public_bytes_raw().hex(),
        )
        return bind_managed_receipt_lineage(selection, now=now)
    except Exception:
        raise _deny() from None
    finally:
        db.session.rollback()
