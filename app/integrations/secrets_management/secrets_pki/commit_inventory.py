"""Atomic KV v2 metadata reconciliation into provider-neutral Secret evidence.

Only admitted inventory workers or the explicitly scoped local operator
may invoke this service. It exposes no HTTP route and stores no raw responses.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.commit_transaction import rollback_incomplete_evidence_commit
from app.integrations.secrets_management.secrets_pki.providers.kv2_metadata import (
    KV2CollectionEvidence,
    KV2SecretEvidence,
    parse_approved_kv2_mounts,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    LocalOpenBaoInventoryScope,
    require_local_inventory_source,
)
from app.models.integration import IntegrationInstance
from app.models.secrets_pki import (
    SecretIdentity,
    SecretInventoryCollectionState,
    SecretProviderRepresentation,
    SecretVersionObservation,
)
from app.models.vault import VaultInstance
from app.platform_operations.notifications.service import stage_operational_activity


@dataclass(frozen=True, slots=True)
class KV2CommitSummary:
    integration_instance_id: int
    observed_secret_count: int
    observed_version_count: int
    not_observed_count: int
    committed_at: datetime


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _validate_kv2_collection_evidence(evidence: KV2CollectionEvidence) -> None:
    if not evidence.complete:
        raise ValueError('Incomplete KV v2 evidence cannot be committed.')
    if evidence.observed_at.tzinfo is None:
        raise ValueError('KV v2 observed time must be timezone-aware.')
    if not evidence.mount or len(evidence.mount) > 160:
        raise ValueError('KV v2 mount is invalid for committed inventory.')
    if len(evidence.records) > 200:
        raise ValueError('KV v2 inventory exceeds the commit bound.')
    if len({row.path for row in evidence.records}) != len(evidence.records):
        raise ValueError('KV v2 metadata contains duplicate path identities.')


def _is_eligible_kv2_source(
    identity: IntegrationInstance,
    instance: VaultInstance,
    mount: str,
) -> bool:
    """Qualify the locked Vault source and currently approved KV v2 mount."""
    return (
        identity.integration_type == 'secrets_pki'
        and identity.provider_key == 'vault'
        and identity.lifecycle_status == 'active'
        and identity.enabled
        and identity.readiness_status == 'ready'
        and mount in parse_approved_kv2_mounts(','.join(instance.kv2_mounts or ()))
    )


def commit_kv2_inventory(
    integration_instance_id: int,
    evidence: KV2CollectionEvidence,
) -> KV2CommitSummary:
    """Commit one complete, bounded mount scan; never infer provider deletion.

    The *caller* is responsible for canonical JobExecution admission, scoped
    authorization, and provider access. This function enforces a second source
    eligibility boundary, a per-mount database lock and all-or-nothing commit.
    """
    return _commit_inventory(integration_instance_id, evidence)


def commit_local_openbao_inventory(
    scope: LocalOpenBaoInventoryScope, evidence: KV2CollectionEvidence
) -> KV2CommitSummary:
    """Local operator-only metadata observation; never operational credential authority."""
    if scope.mount != evidence.mount:
        raise ValueError('OpenBao collection scope mismatch.')
    return _commit_inventory(scope.instance_id, evidence, openbao_scope=scope)


def _reconcile_version_observations(
    representation: SecretProviderRepresentation, record: KV2SecretEvidence, observed_at: datetime
) -> int:
    versions_count = 0
    known_versions = {row.version: row for row in representation.versions}
    for observed_version in record.versions:
        version = known_versions.get(observed_version.version)
        if version is None:
            version = SecretVersionObservation()
            version.version = observed_version.version
            representation.versions.append(version)
        elif version.destroyed and not observed_version.destroyed:
            raise ValueError('KV v2 destroyed-version evidence cannot reverse.')
        version.provider_created_time = observed_version.created_time
        version.provider_deletion_time = observed_version.deletion_time
        version.destroyed = observed_version.destroyed
        version.last_observed_at = observed_at
        versions_count += 1
    return versions_count


def _commit_inventory(
    integration_instance_id: int,
    evidence: KV2CollectionEvidence,
    *,
    openbao_scope: LocalOpenBaoInventoryScope | None = None,
) -> KV2CommitSummary:
    _validate_kv2_collection_evidence(evidence)

    # Serialize provider configuration admission with concurrent Vault edits:
    # integration identity is locked before provider row, then mount state.
    # An approved mount revoked while the worker was reading cannot be
    # committed under a stale pre-collection authorization decision.
    with rollback_incomplete_evidence_commit():
        identity = db.session.execute(
            select(IntegrationInstance)
            .where(IntegrationInstance.id == integration_instance_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        ).scalar_one_or_none()
        if identity is None:
            raise ValueError('The canonical provider is unavailable.')
        if openbao_scope is None:
            instance = db.session.execute(
                select(VaultInstance)
                .where(VaultInstance.integration_instance_id == integration_instance_id)
                .with_for_update(of=VaultInstance)
            ).scalar_one_or_none()
            if instance is None or not _is_eligible_kv2_source(identity, instance, evidence.mount):
                raise ValueError('The Vault provider and metadata mount are not eligible for committed reconciliation.')
            namespace = instance.namespace or ''
        else:
            require_local_inventory_source(openbao_scope, identity=identity, lock=True)
            namespace = ''
        provider_key = identity.provider_key
        if len(namespace) > 255 or any(len(row.path) > 1024 or row.mount != evidence.mount for row in evidence.records):
            raise ValueError('KV v2 representation scope exceeds supported bounds.')

        state = SecretInventoryCollectionState.query.filter_by(
            integration_instance_id=integration_instance_id,
            provider_namespace=namespace,
            mount=evidence.mount,
        ).first()
        if state is None:
            state = SecretInventoryCollectionState()
            state.integration_instance_id = integration_instance_id
            state.provider_namespace = namespace
            state.mount = evidence.mount
            state.status = 'not_collected'
            db.session.add(state)
            db.session.flush()

        db.session.execute(
            select(SecretInventoryCollectionState.id)
            .where(SecretInventoryCollectionState.id == state.id)
            .with_for_update()
        ).scalar_one()

        if state.last_observed_at is not None and evidence.observed_at <= _aware(state.last_observed_at):
            raise ValueError('KV v2 evidence is older than the existing committed generation.')

        existing_rows = (
            SecretProviderRepresentation.query.options(
                selectinload(SecretProviderRepresentation.versions),
            )
            .filter_by(
                integration_instance_id=integration_instance_id,
                provider_namespace=namespace,
                mount=evidence.mount,
            )
            .all()
        )
        if any(row.provider_key != provider_key for row in existing_rows):
            raise ValueError('Committed representation provider identity differs.')
        existing = {row.path: row for row in existing_rows}
        digests = {row.path_sha256: row.path for row in existing_rows}
        if existing_rows and not evidence.records:
            raise ValueError('An unexpectedly empty KV v2 collection cannot replace prior committed evidence.')

        versions_count = 0
        for record in evidence.records:
            path_fingerprint = sha256(record.path.encode('utf-8')).hexdigest()
            conflicting_path = digests.get(path_fingerprint)
            if conflicting_path is not None and conflicting_path != record.path:
                raise ValueError('Conflicting KV v2 path identity evidence.')
            digests[path_fingerprint] = record.path
            representation = existing.pop(record.path, None)
            if representation is None:
                secret_identity = SecretIdentity()
                secret_identity.lifecycle_status = 'discovered'
                representation = SecretProviderRepresentation()
                representation.secret_identity = secret_identity
                representation.integration_instance_id = integration_instance_id
                representation.provider_key = provider_key
                representation.provider_namespace = namespace
                representation.mount = evidence.mount
                representation.path = record.path
                representation.path_sha256 = path_fingerprint
                representation.representation_role = 'material_authority'
                db.session.add(representation)
            if representation.current_version is not None and representation.current_version > record.current_version:
                raise ValueError('KV v2 current version regressed; source identity requires review.')
            representation.observation_status = 'observed'
            representation.current_version = record.current_version
            representation.oldest_version = record.oldest_version
            representation.max_versions = record.max_versions
            representation.cas_required = record.cas_required
            representation.last_observed_at = evidence.observed_at

            versions_count += _reconcile_version_observations(representation, record, evidence.observed_at)

        # Absence from a successful complete scan is not proof of deletion,
        # revocation, compromise or material retirement. Preserve history.
        for missing in existing.values():
            missing.observation_status = 'not_observed'

        committed = datetime.now(UTC)
        state.status = 'ready'
        state.observed_count = len(evidence.records)
        state.last_observed_at = evidence.observed_at
        state.last_committed_at = committed
        state.last_error = None
        if openbao_scope is not None:
            stage_operational_activity(
                user_id=None,
                event_type='openbao_local_inventory_observed',
                status='success',
                title='OpenBao metadata inventory observed',
                message='Local metadata-only inventory generation committed; credential use remains blocked.',
                metadata={'integration_instance_id': integration_instance_id, 'observed_count': len(evidence.records)},
                delivery_policy='audit_only',
            )
        db.session.commit()

    return KV2CommitSummary(
        integration_instance_id=integration_instance_id,
        observed_secret_count=len(evidence.records),
        observed_version_count=versions_count,
        not_observed_count=len(existing),
        committed_at=committed,
    )


def mark_kv2_inventory_failed(integration_instance_id: int, mount: str) -> None:
    """Persist a sanitized, scope-specific failure without erasing the last commit."""
    try:
        instance = VaultInstance.query.filter_by(integration_instance_id=integration_instance_id).first()
        if instance is None or mount not in parse_approved_kv2_mounts(','.join(instance.kv2_mounts or ())):
            return
        state = SecretInventoryCollectionState.query.filter_by(
            integration_instance_id=integration_instance_id,
            provider_namespace=instance.namespace or '',
            mount=mount,
        ).first()
        if state is None:
            state = SecretInventoryCollectionState()
            state.integration_instance_id = integration_instance_id
            state.provider_namespace = instance.namespace or ''
            state.mount = mount
            db.session.add(state)
        state.status = 'stale' if state.last_committed_at else 'failed'
        state.last_error = 'Provider KV v2 metadata collection failed; previous committed evidence retained.'
        db.session.commit()
    except Exception:
        db.session.rollback()
        # Never hide original collection failure with diagnostics containing Vault data.
