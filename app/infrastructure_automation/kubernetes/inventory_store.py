"""Local migration orchestration; no provider writes from web or worker."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import joinedload, load_only

from app.common.kubespray_inventory_contracts import InventoryProviderHandle
from app.common.local_provider_policy import require_local_inventory_provider_scope
from app.common.secret_provider_contracts import SecretProviderError
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.inventory_document import (
    build_inventory_document,
    digest,
    is_source_only_inventory_preparation,
)
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference, stored_document
from app.infrastructure_automation.kubernetes.inventory_parser import verify_ansible_inventory
from app.infrastructure_automation.kubernetes.source_policy import ANSIBLE_CORE_VERSION
from app.infrastructure_automation.provider_operations import require_automation_provider_operations
from app.models.automation import AutomationHostAsset, AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.platform_operations.notifications.service import stage_operational_activity
from app.security.inventory_reviewer_locks import reviewer_lock_source, uses_reviewer_lock_boundary


@dataclass(frozen=True, slots=True)
class LocalInventoryStoreIntent:
    connection_id: int
    provider_id: int
    cluster_id: str
    mount: str
    pod_cidr: str
    service_cidr: str


def _require_scope(intent: LocalInventoryStoreIntent) -> None:
    if type(intent.connection_id) is not int or intent.connection_id < 1:
        raise SecretProviderError('Explicit independently approved local inventory store scope is required.')
    require_local_inventory_provider_scope(intent.provider_id, cluster_id=intent.cluster_id, mount=intent.mount)


def _source(intent: LocalInventoryStoreIntent, *, lock: bool = False) -> tuple[IntegrationInstance, dict[str, Any]]:
    if lock and uses_reviewer_lock_boundary():
        if not reviewer_lock_source(intent.connection_id):
            raise SecretProviderError('Ansible connection is unavailable.')
        lock = False  # The fixed SQL boundary already holds the same canonical row lock.
    connection = db.session.get(IntegrationInstance, intent.connection_id, populate_existing=True, with_for_update=lock)
    if connection is None:
        raise SecretProviderError('Ansible connection is unavailable.')
    assignments = (
        AutomationInventoryAssignment.query.options(joinedload(AutomationInventoryAssignment.host))
        .filter_by(integration_instance_id=connection.id, enabled=True)
        .populate_existing()
        .limit(257)
        .all()
    )
    return connection, build_inventory_document(
        connection,
        assignments,
        pod_cidr=intent.pod_cidr,
        service_cidr=intent.service_cidr,
        allow_source_only_preparation=True,
    )


def _provider(intent: LocalInventoryStoreIntent) -> InventoryProviderHandle:
    return require_automation_provider_operations().resolve_inventory_provider(
        intent.provider_id, cluster_id=intent.cluster_id, mount=intent.mount
    )


def _reference(
    intent: LocalInventoryStoreIntent, provider_key: str, inventory: dict[str, Any]
) -> InventoryStoreReference:
    candidate = InventoryStoreReference(
        intent.provider_id, provider_key, intent.cluster_id, intent.mount, intent.connection_id, ''
    )
    return InventoryStoreReference(
        candidate.provider_id,
        candidate.provider_key,
        candidate.cluster_id,
        candidate.mount,
        candidate.connection_id,
        digest(stored_document(candidate, inventory)),
    )


def _commit_receipt(
    intent: LocalInventoryStoreIntent,
    reference: InventoryStoreReference,
    endpoint: str,
    *,
    publish: bool,
    parser_verified: bool = False,
) -> dict[str, Any]:
    _require_scope(intent)
    # Existing host enrollment/source writers serialize on the canonical connection row.
    connection, current = _source(intent, lock=True)
    provider = _provider(intent)
    if _reference(intent, provider.provider_key, current) != reference or provider.endpoint != endpoint:
        raise SecretProviderError('Source or provider changed during readback; no receipt was committed.')
    return _persist_locked_receipt(
        connection, current, reference, endpoint, publish=publish, parser_verified=parser_verified
    )


def _persist_locked_receipt(
    connection: IntegrationInstance,
    current: dict[str, Any],
    reference: InventoryStoreReference,
    endpoint: str,
    *,
    publish: bool,
    parser_verified: bool = False,
) -> dict[str, Any]:
    """Store verified readback while the caller owns the canonical connection lock."""
    receipt = {
        'schema_version': 1,
        'provider_origin_sha256': hashlib.sha256(endpoint.encode('utf-8')).hexdigest(),
        'source_repository': current['source_repository'],
        'source_sha': current['source_sha'],
        'pod_cidr': current['config']['pod_cidr'],
        'service_cidr': current['config']['service_cidr'],
        'provider_id': reference.provider_id,
        'provider_key': reference.provider_key,
        'cluster_id': reference.cluster_id,
        'mount': reference.mount,
        'fingerprint': reference.fingerprint,
        'host_registry_fingerprint': current['host_registry_fingerprint'],
        'version': 1,
        'observed_at': datetime.now(UTC).isoformat(),
        'execution_authorized': False,
        'ansible_inventory_parser': 'verified' if parser_verified else 'not_checked',
        'ansible_core_version': ANSIBLE_CORE_VERSION if parser_verified else None,
    }
    # This is historical readback evidence, not a lease or currentness grant.
    connection.metadata_json = {**(connection.metadata_json or {}), 'local_inventory_store_receipt': receipt}
    stage_operational_activity(
        user_id=None,
        event_type='automation_local_inventory_store_observed',
        status='success',
        title='Local inventory store observed',
        message='Exact immutable KV v2 configuration and inventory readback observed.',
        metadata={
            'integration_instance_id': connection.id,
            'provider_id': reference.provider_id,
            'fingerprint': reference.fingerprint,
            'version': 1,
            'publish_requested': publish,
        },
        delivery_policy='audit_only',
    )
    db.session.commit()
    return receipt


def preview_inventory_configuration(
    *, connection: IntegrationInstance, pod_cidr: str, service_cidr: str
) -> dict[str, int]:
    """Check committed source and inventory shape; never open a provider or host connection."""
    if not is_source_only_inventory_preparation(connection):
        raise ValueError('An active source-only lab connection is required.')
    assignments = (
        AutomationInventoryAssignment.query.options(joinedload(AutomationInventoryAssignment.host))
        .filter_by(integration_instance_id=connection.id, enabled=True)
        .limit(4)
        .all()
    )
    document = build_inventory_document(
        connection,
        assignments,
        pod_cidr=pod_cidr,
        service_cidr=service_cidr,
        allow_source_only_preparation=True,
    )
    return {
        'control_planes': sum(host['role'] == 'control_plane' for host in document['hosts']),
        'workers': sum(host['role'] == 'worker' for host in document['hosts']),
    }


def _review_reference_and_document(intent: LocalInventoryStoreIntent) -> tuple[InventoryStoreReference, dict[str, Any]]:
    """Re-derive the source-only inventory once under the caller's review transaction."""
    _require_scope(intent)
    connection, inventory = _source(intent, lock=True)
    if not is_source_only_inventory_preparation(connection):
        raise ValueError('An active source-only lab connection is required.')
    provider = _provider(intent)
    return _reference(intent, provider.provider_key, inventory), inventory


def reference_for_inventory_review(intent: LocalInventoryStoreIntent) -> InventoryStoreReference:
    """Re-derive exact source-only inventory under the caller's review transaction."""
    return _review_reference_and_document(intent)[0]


def reference_and_topology_for_inventory_review(
    intent: LocalInventoryStoreIntent,
) -> tuple[InventoryStoreReference, int, int]:
    """Return only the topology counts from the exact fingerprinted review document."""
    reference, inventory = _review_reference_and_document(intent)
    hosts = inventory['hosts']
    return (
        reference,
        sum(host['role'] == 'control_plane' for host in hosts),
        sum(host['role'] == 'worker' for host in hosts),
    )


def reference_for_inventory_observation(intent: LocalInventoryStoreIntent) -> InventoryStoreReference:
    """Recompute the exact reference inside a receiver-owned read-only snapshot.

    The provider resolver qualifies metadata only. Do not observe the provider,
    reserve publication, or use this result instead of the writer's locks.
    """
    _require_scope(intent)
    instance = IntegrationInstance
    connection = db.session.get(
        instance,
        intent.connection_id,
        populate_existing=True,
        options=(
            load_only(
                instance.id,
                instance.enabled,
                instance.integration_type,
                instance.provider_key,
                instance.environment,
                instance.lifecycle_status,
                instance.readiness_status,
                instance.metadata_json,
                raiseload=True,
            ),
        ),
    )
    if connection is None or not is_source_only_inventory_preparation(connection):
        raise ValueError('An active source-only lab connection is required.')
    assignment = AutomationInventoryAssignment
    host = AutomationHostAsset
    assignments = (
        assignment.query.options(
            load_only(
                assignment.id,
                assignment.integration_instance_id,
                assignment.enabled,
                assignment.host_id,
                assignment.role,
                raiseload=True,
            ),
            joinedload(assignment.host).load_only(
                host.id, host.name, host.environment, host.address, host.ssh_port, host.lifecycle_status, raiseload=True
            ),
        )
        .filter_by(integration_instance_id=connection.id, enabled=True)
        .populate_existing()
        .limit(257)
        .all()
    )
    inventory = build_inventory_document(
        connection,
        assignments,
        pod_cidr=intent.pod_cidr,
        service_cidr=intent.service_cidr,
        allow_source_only_preparation=True,
    )
    provider = _provider(intent)
    return _reference(intent, provider.provider_key, inventory)


def plan_inventory_store(intent: LocalInventoryStoreIntent) -> InventoryStoreReference:
    """Derive the exact local ACL path without provider I/O or a committed receipt."""
    try:
        _require_scope(intent)
        _connection, inventory = _source(intent)
        provider = _provider(intent)
        return _reference(intent, provider.provider_key, inventory)
    finally:
        db.session.rollback()


def observe_inventory_store(
    intent: LocalInventoryStoreIntent, *, token: str, publish: bool = False, check_ansible: bool = False
) -> dict[str, Any]:
    _require_scope(intent)
    if publish and check_ansible:
        raise SecretProviderError('Inventory parser verification is read-only; publish first.')
    if (
        not isinstance(token, str)
        or not 1 <= len(token) <= 4096
        or not token.isascii()
        or any(not 33 <= ord(char) <= 126 for char in token)
    ):
        raise SecretProviderError('A transient scoped operator token is required.')
    receipt_committed = False
    try:
        _connection, inventory = _source(intent)
        provider = _provider(intent)
        reference = _reference(intent, provider.provider_key, inventory)
        db.session.rollback()
        provider.observe(
            reference.connection_id,
            reference.fingerprint,
            stored_document(reference, inventory),
            token=token,
            publish=publish,
        )
        if check_ansible:
            verify_ansible_inventory(inventory)
        receipt = _commit_receipt(intent, reference, provider.endpoint, publish=publish, parser_verified=check_ansible)
        receipt_committed = True
        return receipt
    finally:
        if not receipt_committed:
            # Release pending database work only; do not replay or compensate
            # an observation that may already have reached the provider.
            db.session.rollback()
