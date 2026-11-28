"""Transaction-owned partial verification candidate staging; never Run acceptance (#5483)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from app.access.scope_policy import lock_explicit_permissions
from app.extensions.db import db
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.inventory_document import digest
from app.infrastructure_automation.kubernetes.run_recovery import _lock_adopted_run, _uuid
from app.infrastructure_automation.kubernetes.run_reservation import _reservation_rows
from app.infrastructure_automation.kubernetes.verification import (
    ExpectedPilotNode,
    PilotReadback,
    PilotVerificationIntent,
    verification_intent_fingerprint,
)
from app.infrastructure_automation.kubernetes.verification_target import canonical_pilot_target
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.infrastructure_automation.target_claims import connection_resource, endpoint_resource, host_resource
from app.models.audit import AuditEvent
from app.models.automation import AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.kubernetes import KubernetesConnection
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_HEX = re.compile(r'[a-f0-9]{64}')
_PERMISSIONS = {'integrations.manage', 'inventory.view', 'jobs.execute'}
_SLOT = 'independent_verification_review'
_ACTION = 'automation.kubespray.partial_verification_staged'


class VerificationEvidenceDenied(ValueError):
    """Sanitized rejection of unqualified verification correlation."""


def _deny() -> VerificationEvidenceDenied:
    return VerificationEvidenceDenied('Partial verification evidence is unavailable or unqualified.')


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def _digest(value: object) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


def _qualify_observation(
    readback: PilotReadback, intent: PilotVerificationIntent, *, started_at: datetime, now: datetime,
    target: tuple[int, int, int],
) -> dict[str, Any]:
    """Correlate typed bounded observation; this is not attestation verification."""
    if (
        type(readback) is not PilotReadback
        or type(intent) is not PilotVerificationIntent
        or not _aware(started_at)
        or not _aware(readback.observed_at)
        or not _aware(now)
        or not started_at <= readback.observed_at <= now
        or now - readback.observed_at > timedelta(minutes=2)
        or readback.plan_fingerprint != intent.plan_fingerprint
        or readback.intent_fingerprint != verification_intent_fingerprint(intent)
        or readback.cluster_identity_fingerprint != digest({
            'schema': 'kaori.kubespray.native_cluster_identity.v2',
            'cluster_id': intent.cluster_id,
            'namespace_uid': intent.namespace_uid,
            'kubernetes_connection_id': target[0],
            'integration_instance_id': target[1],
            'primary_binding_id': target[2],
        })
        or not all(_digest(value) for value in (
            readback.node_identity_fingerprint, readback.node_runtime_fingerprint, readback.dns_endpoint_fingerprint,
        ))
        or type(readback.node_count) is not int or readback.node_count != 3
        or type(readback.control_plane_count) is not int or readback.control_plane_count != 1
        or type(readback.worker_count) is not int or readback.worker_count != 2
        or any(value is not True for value in (
            readback.api_ready, readback.api_etcd_ready, readback.core_components_ready, readback.dns_deployment_ready,
        ))
        or readback.provisioning_verified is not False
        or readback.mutation_authorized is not False
    ):
        raise _deny()
    return readback.committed_summary()


def stage_partial_verification_evidence(
    *,
    reservation_id: str,
    actor_id: int,
    ansible: IntegrationInstance,
    assignments: list[AutomationInventoryAssignment],
    kubernetes: KubernetesConnection,
    intent: PilotVerificationIntent,
    readback: PilotReadback,
) -> dict[str, Any]:
    """Stage a candidate in the existing local security review transaction.

    An independently admitted internal caller must own authenticated locked
    canonical selections, independent namespace pin and direct observer
    provenance. Typed objects and hashes are not access authority. Caller
    must roll back on any failure. No public or worker caller exists.
    """
    if (
        not local_security_review_enabled()
        or not _uuid(reservation_id)
        or type(actor_id) is not int or actor_id <= 0
        or not lock_explicit_permissions(actor_id, _PERMISSIONS)
    ):
        raise _deny()
    plan, run, fingerprint = _lock_adopted_run(reservation_id, actor_id)
    previous = run.result_summary_json
    if (
        run.status != 'running'
        or type(run.attempt_count) is not int or run.attempt_count != 1
        or run.cancel_requested_at is not None
        or run.started_at is None
        or not _aware(run.started_at)
        or (previous is not None and (
            not isinstance(previous, dict) or _SLOT in previous or 'recovery_hold' in previous
        ))
        or type(intent) is not PilotVerificationIntent
        or fingerprint != intent.plan_fingerprint
        or ansible.id != plan.integration_instance_id
        or ansible.enabled is not True
        or ansible.environment not in ('development', 'testing', 'laboratory', 'sandbox')
        or len(assignments) != 3
        or any(item.host is None for item in assignments)
    ):
        raise _deny()
    registry = preview_inventory_intent(ansible, assignments)
    plan_summary = plan.result_summary_json
    if (
        not isinstance(plan_summary, dict)
        or not _digest(registry.inventory_fingerprint)
        or registry.host_count != 3
        or registry.inventory_fingerprint != plan_summary.get('host_registry_fingerprint')
    ):
        raise _deny()
    expected = tuple(
        ExpectedPilotNode(item.host.id, item.host.name, item.host.address, item.role)
        for item in assignments
    )
    if set(expected) != set(intent.nodes):
        raise _deny()
    keys = {connection_resource(ansible.id)}
    for node in expected:
        keys.update((host_resource(node.asset_id), endpoint_resource(node.address)))
    claims = _reservation_rows(reservation_id)
    if len(keys) != 7 or len(claims) != 7 or {row.resource_key for row in claims} != keys:
        raise _deny()
    target = canonical_pilot_target(kubernetes, cluster_id=intent.cluster_id)
    if (
        target is None
        or kubernetes.cluster is None
        or kubernetes.cluster.environment != ansible.environment
        or kubernetes.verify_ssl is not True
        or kubernetes.allow_weak_tls is not False
        or not isinstance(kubernetes.server, str)
        or not kubernetes.server.startswith('https://')
    ):
        raise _deny()
    now = datetime.now(UTC)
    summary = _qualify_observation(readback, intent, started_at=run.started_at, now=now, target=target)
    evidence = {
        'schema_version': 1,
        'status': 'partial_observation_candidate',
        'reservation_id': reservation_id,
        'plan_job_public_id': plan.public_id,
        'run_job_public_id': run.public_id,
        'plan_fingerprint': fingerprint,
        'observer_user_id': actor_id,
        'recorded_at': now.isoformat(),
        'readback': summary,
        'worker_stopped_verified': False,
        'provisioning_verified': False,
        'reservation_released': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    record = {**evidence, 'evidence_fingerprint': payload_fingerprint(evidence)}
    run.result_summary_json = {**(previous or {}), _SLOT: record}
    db.session.add(AuditEvent(
        actor_user_id=actor_id,
        target_type='job_execution',
        target_id=run.public_id,
        action=_ACTION,
        summary='Partial Kubernetes verification candidate staged; Run and targets remain unresolved.',
        metadata_json=record,
    ))
    db.session.flush()
    return record
