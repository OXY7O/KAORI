"""Internal, non-authorizing pilot access currentness correlation (#5163)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy.orm import joinedload, load_only

from app.extensions.db import db
from app.infrastructure_automation.host_access_reference import (
    HostAccessReferenceEvidence,
    assess_bound_host_access_references,
)
from app.infrastructure_automation.provider_operations import local_inventory_deployment_ref
from app.models.automation import AutomationHostAccessBinding, AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.secrets_pki import (
    SecretInventoryCollectionState,
    SecretProviderRepresentation,
    SecretVersionObservation,
)


def _member_reference(
    connection: IntegrationInstance, assignment: AutomationInventoryAssignment, now: datetime
) -> tuple[str, str, str, str] | None:
    binding = db.session.get(AutomationHostAccessBinding, assignment.id, populate_existing=True)
    if binding is None:
        return None
    representation = db.session.get(
        SecretProviderRepresentation,
        binding.secret_representation_id,
        populate_existing=True,
        options=[
            load_only(
                SecretProviderRepresentation.id,
                SecretProviderRepresentation.secret_identity_id,
                SecretProviderRepresentation.integration_instance_id,
                SecretProviderRepresentation.provider_key,
                SecretProviderRepresentation.provider_namespace,
                SecretProviderRepresentation.mount,
                SecretProviderRepresentation.path_sha256,
                SecretProviderRepresentation.representation_role,
                SecretProviderRepresentation.observation_status,
                SecretProviderRepresentation.current_version,
                SecretProviderRepresentation.last_observed_at,
            ),
            joinedload(SecretProviderRepresentation.secret_identity),
        ],
    )
    if representation is None:
        return None
    provider = db.session.get(IntegrationInstance, representation.integration_instance_id, populate_existing=True)
    collection = (
        SecretInventoryCollectionState.query.filter_by(
            integration_instance_id=representation.integration_instance_id,
            provider_namespace=representation.provider_namespace,
            mount=representation.mount,
        )
        .populate_existing()
        .one_or_none()
    )
    version = (
        SecretVersionObservation.query.filter_by(representation_id=representation.id, version=binding.secret_version)
        .populate_existing()
        .one_or_none()
    )
    if provider is None or collection is None or version is None:
        return None
    deployment_ref = None
    if representation.provider_key == 'openbao':
        deployment_ref = local_inventory_deployment_ref(
            provider,
            namespace=representation.provider_namespace,
            mount=representation.mount,
            environment=connection.environment,
            lock=False,
        )
        if deployment_ref is None:
            return None
    review = assess_bound_host_access_references(
        binding=binding,
        evidence=HostAccessReferenceEvidence(
            connection=connection,
            assignment=assignment,
            provider=provider,
            representation=representation,
            collection=collection,
            version=version,
            now=now,
            provider_deployment_ref=deployment_ref,
        ),
    )
    generation = collection.last_committed_at
    if review.state != 'references_recorded' or review.fingerprint is None or generation is None:
        return None
    # Match the committed metadata UTC convention for SQLite round trips.
    generation = generation.replace(tzinfo=UTC) if generation.tzinfo is None else generation.astimezone(UTC)
    return (
        assignment.host_id,
        binding.host_revision,
        review.fingerprint,
        generation.isoformat(),
    )


_MemberReference = tuple[str, str, str, str]
_AccessSnapshot = tuple[tuple[int, _MemberReference], ...]


def _committed_access_snapshot(
    connection: IntegrationInstance, assignments: list[AutomationInventoryAssignment], *, now: datetime
) -> _AccessSnapshot | None:
    if len(assignments) != 3 or now.tzinfo is None:
        return None
    members: list[tuple[int, _MemberReference]] = []
    for assignment in assignments:
        if (
            assignment.integration_instance_id != connection.id
            or assignment.enabled is not True
            or type(assignment.id) is not int
            or assignment.id <= 0
        ):
            return None
        reference = _member_reference(connection, assignment, now)
        if reference is None or reference[0] != assignment.host_id:
            return None
        members.append((assignment.id, reference))
    if len({item[0] for item in members}) != 3 or len({item[1][0] for item in members}) != 3:
        return None
    return tuple(members)


def _access_fingerprint(connection_id: int, snapshot: _AccessSnapshot) -> str:
    material = {'schema_version': 1, 'connection_id': connection_id, 'members': sorted(row for _, row in snapshot)}
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def committed_pilot_access_fingerprint(
    connection: IntegrationInstance, assignments: list[AutomationInventoryAssignment], *, now: datetime
) -> str | None:
    """Hash exact committed metadata only, never grant credential use or SSH trust."""
    snapshot = _committed_access_snapshot(connection, assignments, now=now)
    return _access_fingerprint(connection.id, snapshot) if snapshot is not None else None


def _match_committed_pilot_access_references(
    connection: IntegrationInstance,
    assignments: list[AutomationInventoryAssignment],
    *,
    expected_fingerprint: str,
    now: datetime,
) -> tuple[tuple[int, str], ...] | None:
    """Return only assignment/reference digests from the Plan-matched read.

    Caller owns canonical connection and target locks. This is metadata only:
    it neither acquires credential authority nor permits SSH or provisioning.
    """
    snapshot = _committed_access_snapshot(connection, assignments, now=now)
    if snapshot is None or _access_fingerprint(connection.id, snapshot) != expected_fingerprint:
        return None
    return tuple(sorted((assignment_id, reference[2]) for assignment_id, reference in snapshot))
