"""Durable target exclusion for a current acknowledged pilot Plan (#4801).

This reserves review targets only. No execution permit or Run is created.
An eventual execution writer must atomically adopt these claims and define
its own terminal reconciliation before dispatch can be enabled.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.access.scope_policy import lock_explicit_permissions
from app.common.job_execution_contract import KUBESPRAY_APPLY_OPERATION
from app.extensions.db import db
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.plan_approval import review_current_plan_acknowledgement
from app.infrastructure_automation.kubernetes.plan_review import PLAN_OPERATION
from app.infrastructure_automation.kubernetes.run_envelope import matches_review_run_envelope
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.infrastructure_automation.target_claims import connection_resource, endpoint_resource, host_resource
from app.models.audit import AuditEvent
from app.models.automation import (
    AutomationInventoryAssignment,
    AutomationRunReservationAdoption,
    AutomationRunTargetClaim,
)
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.service import JobCreationSpec, acquire_resource_admission_locks, stage_job_execution

_PERMISSIONS = {'integrations.manage', 'inventory.view', 'jobs.execute'}
_TARGET = 'automation_kubespray_target_reservation'
_RESERVED = 'automation.kubespray.targets_reserved'
_RELEASED = 'automation.kubespray.targets_released'
_ADOPTED = 'automation.kubespray.reservation_adopted'
RUN_OPERATION = KUBESPRAY_APPLY_OPERATION


class TargetReservationDenied(ValueError):
    """Sanitized rejection of conflicting or unqualified pilot reservations."""


def _deny() -> TargetReservationDenied:
    return TargetReservationDenied('Kubespray target reservation is unavailable or conflicts with existing evidence.')


def _resource_keys(connection_id: int, assignments: list[AutomationInventoryAssignment]) -> tuple[str, ...]:
    if len(assignments) != 3 or len({item.host_id for item in assignments}) != 3:
        raise _deny()
    keys = [connection_resource(connection_id)]
    try:
        for item in assignments:
            if item.integration_instance_id != connection_id or not item.enabled or item.host is None:
                raise _deny()
            keys.extend(
                (
                    host_resource(item.host_id),
                    endpoint_resource(item.host.address),
                )
            )
    except ValueError:
        raise _deny() from None
    if len(set(keys)) != 7:
        raise _deny()
    return tuple(sorted(keys))


def _plan_targets(connection_id: int, approval: dict) -> tuple[JobExecution, tuple[str, ...]]:
    connection = db.session.get(IntegrationInstance, connection_id, with_for_update=True, populate_existing=True)
    if connection is None:
        raise _deny()
    assignments = list(
        db.session.execute(
            select(AutomationInventoryAssignment)
            .where(
                AutomationInventoryAssignment.integration_instance_id == connection_id,
                AutomationInventoryAssignment.enabled.is_(True),
            )
            .order_by(AutomationInventoryAssignment.host_id)
            .limit(4)
            .with_for_update(of=AutomationInventoryAssignment)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    for item in assignments:
        db.session.refresh(item.host, with_for_update=True)
    registry = preview_inventory_intent(connection, assignments)
    if registry.inventory_fingerprint != approval.get('host_registry_fingerprint') or registry.host_count != 3:
        raise _deny()
    keys = _resource_keys(connection_id, assignments)
    acquire_resource_admission_locks(*keys)
    job = db.session.execute(
        select(JobExecution)
        .where(
            JobExecution.integration_instance_id == connection_id,
            JobExecution.public_id == approval.get('plan_job_public_id'),
            JobExecution.operation == PLAN_OPERATION,
        )
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if job is None or job.status != 'succeeded' or job.requested_by_user_id != approval.get('requested_by'):
        raise _deny()
    return job, keys


def reserve_review_targets(*, connection_id: int, plan_fingerprint: str, actor_id: int) -> str:
    """Persist all seven exclusions atomically, with no time-based unlock.

    Endpoint digests are deliberately global, conservative even for separate
    environments. Same Plan cannot be reserved twice, including after release.
    """
    committed = False
    try:
        begin_security_review_transaction()
        if type(actor_id) is not int or actor_id <= 0:
            raise _deny()
        approval = review_current_plan_acknowledgement(
            connection_id=connection_id, plan_fingerprint=plan_fingerprint, now=datetime.now(UTC)
        )
        if approval is None or approval.get('requested_by') != actor_id:
            raise _deny()
        job, keys = _plan_targets(connection_id, approval)
        existing = db.session.execute(
            select(AutomationRunTargetClaim.id)
            .where(
                (AutomationRunTargetClaim.active_resource_key.in_(keys))
                | (AutomationRunTargetClaim.plan_job_id == job.id)
            )
            .limit(1)
        ).scalar_one_or_none()
        if existing is not None:
            raise _deny()
        now = datetime.now(UTC)
        current = review_current_plan_acknowledgement(
            connection_id=connection_id, plan_fingerprint=plan_fingerprint, now=now
        )
        if current != approval:
            raise _deny()
        reservation_id = str(uuid4())
        claims: list[AutomationRunTargetClaim] = []
        for key in keys:
            claim = AutomationRunTargetClaim()
            claim.reservation_id = reservation_id
            claim.plan_job_id = job.id
            claim.resource_key = key
            claim.active_resource_key = key
            claim.plan_fingerprint = plan_fingerprint
            claim.reserved_by_user_id = actor_id
            claim.reserved_at = now
            claims.append(claim)
        db.session.add_all(claims)
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=reservation_id,
                action=_RESERVED,
                summary='Persistent pilot review target reservation; Run remains blocked.',
                metadata_json={
                    'connection_id': connection_id,
                    'plan_job_public_id': job.public_id,
                    'plan_fingerprint': plan_fingerprint,
                    'resource_count': len(keys),
                    'execution_authorized': False,
                },
            )
        )
        db.session.commit()
        committed = True
        return reservation_id
    except IntegrityError:
        raise _deny() from None
    finally:
        if not committed:
            db.session.rollback()


def _require_reservation_id(reservation_id: str) -> None:
    try:
        if (
            not isinstance(reservation_id, str)
            or len(reservation_id) != 36
            or str(UUID(reservation_id)) != reservation_id
        ):
            raise _deny()
    except ValueError:
        raise _deny() from None


def _reservation_rows(reservation_id: str) -> list[AutomationRunTargetClaim]:
    _require_reservation_id(reservation_id)
    return list(
        db.session.execute(
            select(AutomationRunTargetClaim)
            .where(AutomationRunTargetClaim.reservation_id == reservation_id)
            .order_by(AutomationRunTargetClaim.resource_key)
            .limit(8)
            .with_for_update(of=AutomationRunTargetClaim)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )


def _existing_adoption(reservation_id: str, plan_job_id: int) -> bool:
    return (
        db.session.execute(
            select(AutomationRunReservationAdoption.id)
            .where(
                or_(
                    AutomationRunReservationAdoption.reservation_id == reservation_id,
                    AutomationRunReservationAdoption.plan_job_id == plan_job_id,
                )
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def lock_reserved_plan(
    *, reservation_id: str, connection_id: int, plan_fingerprint: str, actor_id: int
) -> JobExecution:
    """Lock and qualify the exact review reservation before staging a child.

    Caller owns the transaction; review acknowledgement is never mutation
    authority. No job, adoption, audit or dispatch is created by this helper.
    """
    _require_reservation_id(reservation_id)
    approval = review_current_plan_acknowledgement(
        connection_id=connection_id, plan_fingerprint=plan_fingerprint, now=datetime.now(UTC)
    )
    if type(actor_id) is not int or actor_id <= 0 or approval is None or approval.get('requested_by') != actor_id:
        raise _deny()
    plan, keys = _plan_targets(connection_id, approval)
    rows = _reservation_rows(reservation_id)
    if (
        len(rows) != 7
        or tuple(row.resource_key for row in rows) != keys
        or any(
            row.plan_job_id != plan.id
            or row.plan_fingerprint != plan_fingerprint
            or row.reserved_by_user_id != actor_id
            or row.released_at is not None
            or row.active_resource_key != row.resource_key
            for row in rows
        )
        or _existing_adoption(reservation_id, plan.id)
    ):
        raise _deny()
    if (
        review_current_plan_acknowledgement(
            connection_id=connection_id, plan_fingerprint=plan_fingerprint, now=datetime.now(UTC)
        )
        != approval
    ):
        raise _deny()
    return plan


def _require_staged_child(
    child: JobExecution | None, plan: JobExecution, *, reservation_id: str, plan_fingerprint: str, actor_id: int
) -> None:
    if (
        child is None
        or child.id == plan.id
        or child.parent_job_id != plan.id
        or child.operation != RUN_OPERATION
        or child.job_type != 'infrastructure_automation'
        or child.queue_name != 'automation'
        or child.workload_class != 'validation'
        or child.resource_group is not None
        or child.integration_type != 'configuration_automation'
        or child.integration_instance_id != plan.integration_instance_id
        or child.scope_type != 'ansible_source_connection'
        or child.scope_key != str(plan.integration_instance_id)
        or child.requested_by_user_id != actor_id
        or child.status != 'queued'
        or child.max_attempts != 1
        or child.attempt_count != 0
        or child.started_at is not None
        or child.completed_at is not None
        or child.cancel_requested_at is not None
        or not child.celery_task_id
        or not child.active_deduplication_key
    ):
        raise _deny()
    payload = child.payload_json
    if (
        not isinstance(payload, dict)
        or not matches_review_run_envelope(
            payload,
            reservation_id=reservation_id,
            plan_job_public_id=plan.public_id,
            plan_fingerprint=plan_fingerprint,
        )
        or payload_fingerprint(payload) != child.parameter_fingerprint
    ):
        raise _deny()


def _require_run_spec(
    spec: JobCreationSpec, plan: JobExecution, *, reservation_id: str, plan_fingerprint: str, actor_id: int
) -> None:
    if (
        not isinstance(spec, JobCreationSpec)
        or spec.parent_job_id != plan.id
        or spec.operation != RUN_OPERATION
        or spec.job_type != 'infrastructure_automation'
        or spec.queue_name != 'automation'
        or spec.workload_class != 'validation'
        or spec.resource_group is not None
        or spec.deduplication_key is not None
        or spec.priority is not None
        or spec.integration_type != 'configuration_automation'
        or spec.integration_instance_id != plan.integration_instance_id
        or spec.scope_type != 'ansible_source_connection'
        or spec.scope_key != str(plan.integration_instance_id)
        or spec.requested_by_user_id != actor_id
        or type(spec.max_attempts) is not int
        or spec.max_attempts != 1
        or spec.celery_task_id is not None
        or not matches_review_run_envelope(
            spec.parameters,
            reservation_id=reservation_id,
            plan_job_public_id=plan.public_id,
            plan_fingerprint=plan_fingerprint,
        )
        or (
            spec.payload is not None
            and not matches_review_run_envelope(
                spec.payload,
                reservation_id=reservation_id,
                plan_job_public_id=plan.public_id,
                plan_fingerprint=plan_fingerprint,
            )
        )
    ):
        raise _deny()


def stage_run_reservation_adoption(
    *,
    reservation_id: str,
    connection_id: int,
    plan_fingerprint: str,
    actor_id: int,
    run_spec: JobCreationSpec | None = None,
) -> JobExecution:
    """Stage a NEW child, its subscriber, adoption and audit together.

    Only a future domain writer with independent operation-specific authority
    may call this internal primitive. No existing child identity is accepted.
    The caller owns commit/rollback; no execution authority or dispatch
    follows from staging. A competing or previously committed child denies.
    """
    plan = lock_reserved_plan(
        reservation_id=reservation_id,
        connection_id=connection_id,
        plan_fingerprint=plan_fingerprint,
        actor_id=actor_id,
    )
    if run_spec is None:
        run_spec = JobCreationSpec(
            job_type='infrastructure_automation',
            operation=RUN_OPERATION,
            queue_name='automation',
            workload_class='validation',
            requested_by_user_id=actor_id,
            integration_type='configuration_automation',
            integration_instance_id=connection_id,
            scope_type='ansible_source_connection',
            scope_key=str(connection_id),
            parent_job_id=plan.id,
            parameters={
                'reservation_id': reservation_id,
                'plan_job_public_id': plan.public_id,
                'plan_fingerprint': plan_fingerprint,
            },
            max_attempts=1,
        )
    _require_run_spec(
        run_spec, plan, reservation_id=reservation_id, plan_fingerprint=plan_fingerprint, actor_id=actor_id
    )
    other = db.session.execute(
        select(JobExecution.id).where(JobExecution.parent_job_id == plan.id).limit(1)
    ).scalar_one_or_none()
    if other is not None:
        raise _deny()
    child, created = stage_job_execution(run_spec)
    if not created:
        raise _deny()
    _require_staged_child(
        child, plan, reservation_id=reservation_id, plan_fingerprint=plan_fingerprint, actor_id=actor_id
    )
    adoption = AutomationRunReservationAdoption()
    adoption.reservation_id = reservation_id
    adoption.plan_job_id = plan.id
    adoption.run_job_id = child.id
    adoption.adopted_by_user_id = actor_id
    adoption.adopted_at = datetime.now(UTC)
    db.session.add(adoption)
    db.session.add(
        AuditEvent(
            actor_user_id=actor_id,
            target_type=_TARGET,
            target_id=reservation_id,
            action=_ADOPTED,
            summary='Pilot reservation correlated with canonical child execution; not an execution permit.',
            metadata_json={
                'connection_id': connection_id,
                'plan_job_public_id': plan.public_id,
                'run_job_public_id': child.public_id,
                'plan_fingerprint': plan_fingerprint,
                'resource_count': 7,
                'execution_authorized': False,
            },
        )
    )
    db.session.flush()
    return child


def commit_approved_apply_run(
    *,
    reservation_id: str,
    connection_id: int,
    plan_fingerprint: str,
    actor_id: int,
) -> str | None:
    """Create the one canonical queued Run for the current approved Plan.

    The existing Super Admin Plan acknowledgement and held target reservation
    are requalified by the adoption writer. No caller-selected JobSpec, task
    identity, credentials or playbook is accepted. This private source candidate
    commits only the Run/adoption/audit, not a broker message or Apply permit.
    An ambiguous commit is never retried or released here.
    """
    session = db.session()
    if (
        session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or session.get_bind().dialect.name != 'postgresql'
    ):
        return None
    try:
        with session.begin():
            if session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed':
                raise _deny()
            child = stage_run_reservation_adoption(
                reservation_id=reservation_id,
                connection_id=connection_id,
                plan_fingerprint=plan_fingerprint,
                actor_id=actor_id,
            )
            public_id = child.public_id
        return public_id
    except (TargetReservationDenied, SQLAlchemyError):
        return None


def release_review_targets(*, reservation_id: str, actor_id: int) -> None:
    """Explicit release of a never-dispatched review reservation by its maker.

    Not a recovery or cancellation API. A durable adoption or any child
    execution blocks this path regardless of terminal state.
    """
    committed = False
    try:
        begin_security_review_transaction()
        _require_reservation_id(reservation_id)
        if type(actor_id) is not int or actor_id <= 0 or not lock_explicit_permissions(actor_id, _PERMISSIONS):
            raise _deny()
        # Match adoption's Plan-before-claim lock order. Resolve the identity
        # first, then revalidate the entire group under the locked Plan.
        plan_ids = (
            db.session.execute(
                select(AutomationRunTargetClaim.plan_job_id)
                .where(AutomationRunTargetClaim.reservation_id == reservation_id)
                .distinct()
                .limit(2)
            )
            .scalars()
            .all()
        )
        if len(plan_ids) != 1:
            raise _deny()
        job = db.session.get(JobExecution, plan_ids[0], with_for_update=True, populate_existing=True)
        if job is None or job.operation != PLAN_OPERATION or job.requested_by_user_id != actor_id:
            raise _deny()
        rows = _reservation_rows(reservation_id)
        if (
            len(rows) != 7
            or {row.plan_job_id for row in rows} != {job.id}
            or len({row.plan_fingerprint for row in rows}) != 1
            or any(
                row.reserved_by_user_id != actor_id
                or row.released_at is not None
                or row.active_resource_key != row.resource_key
                for row in rows
            )
        ):
            raise _deny()
        if _existing_adoption(reservation_id, job.id):
            raise _deny()
        # Future child Run attempts, even terminal or unknown, must be
        # reconciled explicitly; this review-only release cannot clear them.
        child = db.session.execute(
            select(JobExecution.id).where(JobExecution.parent_job_id == job.id).limit(1)
        ).scalar_one_or_none()
        if child is not None:
            raise _deny()
        now = datetime.now(UTC)
        for row in rows:
            row.active_resource_key = None
            row.released_at = now
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=reservation_id,
                action=_RELEASED,
                summary='Released never-dispatched pilot review targets.',
                metadata_json={
                    'plan_job_public_id': job.public_id,
                    'plan_fingerprint': rows[0].plan_fingerprint,
                    'resource_count': len(rows),
                    'execution_authorized': False,
                },
            )
        )
        db.session.commit()
        committed = True
    finally:
        if not committed:
            db.session.rollback()
