"""Transaction-owned partial verification candidate staging; never Run acceptance (#5483)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from app.access.scope_policy import lock_explicit_permissions
from app.common.job_execution_contract import KUBESPRAY_APPLY_OPERATION
from app.extensions.db import db
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.inventory_document import digest, network_intent_fingerprint
from app.infrastructure_automation.kubernetes.run_recovery import _lock_adopted_run, _uuid
from app.infrastructure_automation.kubernetes.run_reservation import _reservation_rows
from app.infrastructure_automation.kubernetes.verification import (
    ExpectedPilotNode,
    PilotReadback,
    PilotVerificationDenied,
    PilotVerificationIntent,
    verification_intent_fingerprint,
)
from app.infrastructure_automation.kubernetes.verification_target import canonical_pilot_target
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.infrastructure_automation.target_claims import connection_resource, endpoint_resource, host_resource
from app.models.audit import AuditEvent
from app.models.automation import AutomationInventoryAssignment
from app.models.cluster import Cluster
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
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


def stage_preregistration_consumption_audit(
    *, run_public_id: str, actor_id: int, receipt_fingerprint: str, cluster_id: str
) -> None:
    """Stage an audit alongside caller-owned canonical rows, not an authorization.

    The internal caller owns independent receipt, actor, and cluster provenance.
    No caller is enabled. No provider I/O, Run status change, or commit occurs here.
    """
    if (
        not _uuid(run_public_id)
        or not _uuid(cluster_id)
        or type(actor_id) is not int
        or actor_id <= 0
        or not _digest(receipt_fingerprint)
    ):
        raise _deny()
    session = db.session()
    if (
        not session.in_transaction()
        or session.get_bind().dialect.name != 'postgresql'
        or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
    ):
        raise _deny()
    run = session.scalar(
        select(JobExecution)
        .where(JobExecution.public_id == run_public_id, JobExecution.operation == KUBESPRAY_APPLY_OPERATION)
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    if (
        run is None
        or run.status != 'running'
        or run.started_at is None
        or run.completed_at is not None
        or run.cancel_requested_at is not None
        or run.attempt_count != 1
        or run.requested_by_user_id == actor_id
        or (run.expires_at is not None and (not _aware(run.expires_at) or now >= run.expires_at))
    ):
        raise _deny()
    cluster = session.get(Cluster, cluster_id)
    if cluster is None or canonical_pilot_target(cluster.kubernetes_connection, cluster_id=cluster_id) is None:
        raise _deny()
    action = 'kubespray_preregistration_receipt_consumed'
    already_recorded = session.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.target_type == 'job_execution',
            AuditEvent.target_id == run_public_id,
            AuditEvent.action == action,
        )
        .limit(1)
    )
    if already_recorded is not None:
        raise _deny()
    session.add(
        AuditEvent(
            actor_user_id=actor_id,
            target_type='job_execution',
            target_id=run_public_id,
            action=action,
            summary='Preregistration receipt audit staged with canonical cluster rows.',
            metadata_json={
                'receipt_fingerprint': receipt_fingerprint,
                'cluster_id': cluster_id,
                'provisioning_verified': False,
                'mutation_authorized': False,
            },
        )
    )
    session.flush()


def _qualify_observation(
    readback: PilotReadback,
    intent: PilotVerificationIntent,
    *,
    started_at: datetime,
    now: datetime,
    target: tuple[int, int, int],
) -> dict[str, Any]:
    """Correlate typed bounded observation; this is not attestation verification."""
    if (
        type(readback) is not PilotReadback
        or type(intent) is not PilotVerificationIntent
        or not _aware(started_at)
        or not _aware(readback.observed_at)
        or readback.observed_at.utcoffset() != timedelta(0)
        or not _aware(now)
        or not started_at <= readback.observed_at <= now
        or now - readback.observed_at > timedelta(minutes=2)
        or readback.plan_fingerprint != intent.plan_fingerprint
        or readback.intent_fingerprint != verification_intent_fingerprint(intent)
        or readback.cluster_identity_fingerprint
        != digest(
            {
                'schema': 'kaori.kubespray.native_cluster_identity.v2',
                'cluster_id': intent.cluster_id,
                'namespace_uid': intent.namespace_uid,
                'kubernetes_connection_id': target[0],
                'integration_instance_id': target[1],
                'primary_binding_id': target[2],
            }
        )
        or not all(
            _digest(value)
            for value in (
                readback.node_identity_fingerprint,
                readback.node_runtime_fingerprint,
                readback.dns_endpoint_fingerprint,
            )
        )
        or type(readback.node_count) is not int
        or readback.node_count != 3
        or type(readback.control_plane_count) is not int
        or readback.control_plane_count != 1
        or type(readback.worker_count) is not int
        or readback.worker_count != 2
        or any(
            value is not True
            for value in (
                readback.api_ready,
                readback.api_etcd_ready,
                readback.core_components_ready,
                readback.dns_deployment_ready,
            )
        )
        or readback.provisioning_verified is not False
        or readback.mutation_authorized is not False
    ):
        raise _deny()
    return readback.committed_summary()


def _require_verification_run_scope(
    plan: JobExecution,
    run: JobExecution,
    fingerprint: str,
    ansible: IntegrationInstance,
    assignments: list[AutomationInventoryAssignment],
    intent: PilotVerificationIntent,
) -> None:
    previous = run.result_summary_json
    if (
        run.status != 'running'
        or type(run.attempt_count) is not int
        or run.attempt_count != 1
        or run.cancel_requested_at is not None
        or run.started_at is None
        or not _aware(run.started_at)
        or (previous is not None and (not isinstance(previous, dict) or 'recovery_hold' in previous))
        or type(intent) is not PilotVerificationIntent
        or fingerprint != intent.plan_fingerprint
        or ansible.id != plan.integration_instance_id
        or ansible.enabled is not True
        or ansible.environment not in ('development', 'testing', 'laboratory', 'sandbox')
        or len(assignments) != 3
        or any(item.host is None for item in assignments)
    ):
        raise _deny()


def _lock_verification_context(
    *,
    reservation_id: str,
    actor_id: int,
    ansible: IntegrationInstance,
    assignments: list[AutomationInventoryAssignment],
    kubernetes: KubernetesConnection,
    intent: PilotVerificationIntent,
) -> tuple[JobExecution, JobExecution, str, tuple[int, int, int]]:
    """Shared context for staging and review; canonical selection is caller-owned."""
    if (
        not local_security_review_enabled()
        or not _uuid(reservation_id)
        or type(actor_id) is not int
        or actor_id <= 0
        or not lock_explicit_permissions(actor_id, _PERMISSIONS)
    ):
        raise _deny()
    plan, run, fingerprint = _lock_adopted_run(reservation_id, actor_id)
    _require_verification_run_scope(plan, run, fingerprint, ansible, assignments, intent)
    registry = preview_inventory_intent(ansible, assignments)
    plan_summary = plan.result_summary_json
    try:
        network_fingerprint = network_intent_fingerprint(intent.pod_cidr, intent.service_cidr)
    except ValueError:
        raise _deny() from None
    if (
        not isinstance(plan_summary, dict)
        or not _digest(registry.inventory_fingerprint)
        or registry.host_count != 3
        or registry.inventory_fingerprint != plan_summary.get('host_registry_fingerprint')
        or plan_summary.get('network_intent_fingerprint') != network_fingerprint
    ):
        raise _deny()
    expected = tuple(
        ExpectedPilotNode(item.host.id, item.host.name, item.host.address, item.role) for item in assignments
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
    return plan, run, fingerprint, target


def _candidate_record(
    *,
    reservation_id: str,
    actor_id: int,
    plan: JobExecution,
    run: JobExecution,
    fingerprint: str,
    summary: dict[str, Any],
    recorded_at: datetime,
) -> dict[str, Any]:
    evidence = {
        'schema_version': 1,
        'status': 'partial_observation_candidate',
        'reservation_id': reservation_id,
        'plan_job_public_id': plan.public_id,
        'run_job_public_id': run.public_id,
        'plan_fingerprint': fingerprint,
        'observer_user_id': actor_id,
        'recorded_at': recorded_at.isoformat(),
        'readback': summary,
        'worker_stopped_verified': False,
        'provisioning_verified': False,
        'reservation_released': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    return {**evidence, 'evidence_fingerprint': payload_fingerprint(evidence)}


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
    """Stage only in caller-owned local review transaction; rollback on any failure.

    Authenticated locked selections, independent namespace pin and direct
    observer provenance remain separate obligations. No enabled caller exists.
    """
    plan, run, fingerprint, target = _lock_verification_context(
        reservation_id=reservation_id,
        actor_id=actor_id,
        ansible=ansible,
        assignments=assignments,
        kubernetes=kubernetes,
        intent=intent,
    )
    previous = run.result_summary_json
    if (previous is not None and _SLOT in previous) or _candidate_audits(run.public_id):
        raise _deny()
    if run.started_at is None:
        raise _deny()
    now = datetime.now(UTC)
    summary = _qualify_observation(readback, intent, started_at=run.started_at, now=now, target=target)
    record = _candidate_record(
        reservation_id=reservation_id,
        actor_id=actor_id,
        plan=plan,
        run=run,
        fingerprint=fingerprint,
        summary=summary,
        recorded_at=now,
    )
    run.result_summary_json = {**(previous or {}), _SLOT: record}
    db.session.add(
        AuditEvent(
            actor_user_id=actor_id,
            target_type='job_execution',
            target_id=run.public_id,
            action=_ACTION,
            summary='Partial Kubernetes verification candidate staged; Run and targets remain unresolved.',
            metadata_json=record,
        )
    )
    db.session.flush()
    return record


def _utc_time(value: object) -> datetime:
    if type(value) is not str or len(value) > 40:
        raise _deny()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise _deny() from None
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise _deny()
    return parsed


def _restore_readback(summary: object) -> PilotReadback:
    if type(summary) is not dict:
        raise _deny()
    try:
        return PilotReadback(
            cluster_identity_fingerprint=summary['cluster_identity_fingerprint'],
            node_identity_fingerprint=summary['node_identity_fingerprint'],
            plan_fingerprint=summary['plan_fingerprint'],
            observed_at=_utc_time(summary['observed_at']),
            node_runtime_fingerprint=summary['node_runtime_fingerprint'],
            dns_endpoint_fingerprint=summary['dns_endpoint_fingerprint'],
            intent_fingerprint=summary['intent_fingerprint'],
            node_count=summary['node_count'],
            control_plane_count=summary['control_plane_count'],
            worker_count=summary['worker_count'],
            api_ready=summary['api_ready'],
            api_etcd_ready=summary['api_etcd_ready'],
            core_components_ready=summary['core_components_ready'],
            dns_deployment_ready=summary['dns_deployment_ready'],
            provisioning_verified=summary['provisioning_verified'],
            mutation_authorized=summary['mutation_authorized'],
        )
    except KeyError:
        raise _deny() from None


def _candidate_audits(run_public_id: str) -> list[AuditEvent]:
    return list(
        AuditEvent.query.filter_by(
            target_type='job_execution',
            target_id=run_public_id,
            action=_ACTION,
        )
        .order_by(AuditEvent.id)
        .limit(2)
        .populate_existing()
        .all()
    )


def review_current_partial_verification_evidence(
    *,
    reservation_id: str,
    actor_id: int,
    ansible: IntegrationInstance,
    assignments: list[AutomationInventoryAssignment],
    kubernetes: KubernetesConnection,
    intent: PilotVerificationIntent,
) -> dict[str, Any]:
    """Requalify a candidate and its exact audit mirror; never a completion permit.

    The original independent observer must still be permitted. Caller owns
    the transaction and authenticated, locked canonical selection. This
    checks consistency, not a cryptographic attestation or live API state.
    No database writes, provider access, commit or reservation release.
    """
    plan, run, fingerprint, target = _lock_verification_context(
        reservation_id=reservation_id,
        actor_id=actor_id,
        ansible=ansible,
        assignments=assignments,
        kubernetes=kubernetes,
        intent=intent,
    )
    previous = run.result_summary_json
    record = previous.get(_SLOT) if isinstance(previous, dict) else None
    if type(record) is not dict or run.started_at is None:
        raise _deny()
    now = datetime.now(UTC)
    recorded_at = _utc_time(record.get('recorded_at'))
    readback = _restore_readback(record.get('readback'))
    if not readback.observed_at <= recorded_at <= now:
        raise _deny()
    try:
        summary = _qualify_observation(readback, intent, started_at=run.started_at, now=now, target=target)
    except PilotVerificationDenied:
        raise _deny() from None
    expected = _candidate_record(
        reservation_id=reservation_id,
        actor_id=actor_id,
        plan=plan,
        run=run,
        fingerprint=fingerprint,
        summary=summary,
        recorded_at=recorded_at,
    )
    # Compare canonical JSON fingerprints rather than Python equality (True == 1).
    if payload_fingerprint(record) != payload_fingerprint(expected):
        raise _deny()
    rows = _candidate_audits(run.public_id)
    if (
        len(rows) != 1
        or rows[0].actor_user_id != actor_id
        or not isinstance(rows[0].metadata_json, dict)
        or payload_fingerprint(rows[0].metadata_json) != payload_fingerprint(expected)
    ):
        raise _deny()
    return expected
