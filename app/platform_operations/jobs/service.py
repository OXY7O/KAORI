from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from celery.app.task import Task
from celery.exceptions import CeleryError
from flask import current_app
from kombu.exceptions import OperationalError as KombuOperationalError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.common.job_execution_contract import (
    COMBINED_TECHNICAL_PREFLIGHT_OPERATION,
    KUBESPRAY_APPLY_OPERATION,
    REMOTE_PREFLIGHT_FACTS_OPERATION,
    job_operation_label,
)
from app.extensions.db import db
from app.models.audit import AuditEvent
from app.models.job import JobExecution, JobExecutionSubscriber
from app.platform_operations.jobs.audit import is_automatic_execution
from app.platform_operations.jobs.constants import ACTIVE_JOB_STATUSES, DEFAULT_PRIORITIES, HEAVY_WORKLOAD_CLASSES
from app.platform_operations.jobs.fingerprint import build_deduplication_key, payload_fingerprint
from app.platform_operations.jobs.serialization import to_json_compatible


class JobQuotaExceeded(RuntimeError):
    pass


class JobCancellationNotAllowed(RuntimeError):
    pass


class JobDomainReconciliationRequired(RuntimeError):
    """A protected operation must use its owning domain's lifecycle writer."""


def require_generic_job_creation(operation: str) -> None:
    """Reject direct generic creation of a domain-owned execution operation."""
    if operation in (
        KUBESPRAY_APPLY_OPERATION,
        REMOTE_PREFLIGHT_FACTS_OPERATION,
        COMBINED_TECHNICAL_PREFLIGHT_OPERATION,
    ):
        raise JobDomainReconciliationRequired('Infrastructure execution requires domain-owned admission.')


def _requires_domain_reconciliation(job: JobExecution) -> bool:
    # Operation identity, not a caller flag or mutable payload, controls the
    # boundary. The protected pilot has no admitted lifecycle writer yet.
    return getattr(job, 'operation', None) in (
        KUBESPRAY_APPLY_OPERATION,
        REMOTE_PREFLIGHT_FACTS_OPERATION,
        COMBINED_TECHNICAL_PREFLIGHT_OPERATION,
    )


def _require_generic_lifecycle(job: JobExecution) -> None:
    if _requires_domain_reconciliation(job):
        raise JobDomainReconciliationRequired(
            'Infrastructure execution requires domain-owned lifecycle reconciliation.'
        )


def _now() -> datetime:
    return datetime.now(UTC)


def _config_int(name: str, default: int) -> int:
    try:
        return max(int(current_app.config.get(name, default)), 0)
    except (TypeError, ValueError):
        return default


def _active_query():
    return JobExecution.query.filter(JobExecution.status.in_(ACTIVE_JOB_STATUSES))


def _advisory_lock_key(value: str) -> int:
    digest = hashlib.sha256(value.encode('utf-8')).digest()[:8]
    return int.from_bytes(digest, byteorder='big', signed=True)


def _acquire_admission_locks(*values: str | None) -> None:
    """Serialize PostgreSQL admission checks across Flask replicas.

    The unique active deduplication key already protects identical jobs. These
    transaction-scoped advisory locks additionally make per-user and per-resource
    quota checks deterministic when distinct jobs are submitted concurrently.
    Non-PostgreSQL test environments safely skip this database-specific guard.
    """
    bind = db.session.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    for value in sorted({item for item in values if item}):
        db.session.execute(
            text('SELECT pg_advisory_xact_lock(:lock_key)'),
            {'lock_key': _advisory_lock_key(value)},
        )


def acquire_resource_admission_locks(*resource_groups: str | None) -> None:
    """Serialize job admission and destructive resource operations.

    Callers must keep the current database transaction open until the guarded
    operation commits or rolls back. PostgreSQL transaction-scoped advisory
    locks are re-entrant within the same transaction and are skipped in
    non-PostgreSQL test environments.
    """
    _acquire_admission_locks(*(f'job-resource:{group}' for group in resource_groups if group))


def find_active_job(
    *,
    deduplication_key: str | None = None,
    integration_type: str | None = None,
    integration_instance_id: int | None = None,
    operation: str | None = None,
    scope_key: str | None = None,
) -> JobExecution | None:
    query = _active_query()
    if deduplication_key:
        query = query.filter(JobExecution.active_deduplication_key == deduplication_key)
    if integration_type:
        query = query.filter(JobExecution.integration_type == integration_type)
    if integration_instance_id is not None:
        query = query.filter(JobExecution.integration_instance_id == integration_instance_id)
    if operation:
        query = query.filter(JobExecution.operation == operation)
    if scope_key:
        query = query.filter(JobExecution.scope_key == scope_key)
    return query.order_by(JobExecution.created_at.desc()).first()


def attach_job_subscriber(job: JobExecution, user_id: int | None) -> None:
    if user_id is None:
        return
    existing = JobExecutionSubscriber.query.filter_by(
        job_execution_id=job.id,
        user_id=user_id,
    ).first()
    if existing is not None:
        existing.last_seen_at = _now()
        db.session.commit()
        return
    subscriber = JobExecutionSubscriber()
    subscriber.job_execution_id = job.id
    subscriber.user_id = user_id
    subscriber.notify_on_completion = True
    subscriber.last_seen_at = _now()
    db.session.add(subscriber)
    try:
        db.session.commit()
    except IntegrityError:
        # Another web replica may subscribe the same user at the same time.
        db.session.rollback()


def _enforce_quotas(
    *,
    requested_by_user_id: int | None,
    workload_class: str,
    resource_group: str | None,
) -> None:
    if requested_by_user_id is not None:
        max_active = _config_int('JOB_MAX_ACTIVE_PER_USER', 5)
        if (
            max_active
            and _active_query().filter(JobExecution.requested_by_user_id == requested_by_user_id).count() >= max_active
        ):
            raise JobQuotaExceeded('The user already has the maximum number of active jobs.')
        if workload_class in HEAVY_WORKLOAD_CLASSES:
            max_heavy = _config_int('JOB_MAX_HEAVY_PER_USER', 1)
            if (
                max_heavy
                and _active_query()
                .filter(
                    JobExecution.requested_by_user_id == requested_by_user_id,
                    JobExecution.workload_class.in_(HEAVY_WORKLOAD_CLASSES),
                )
                .count()
                >= max_heavy
            ):
                raise JobQuotaExceeded('The user already has an active heavy analytics job.')
    if resource_group:
        max_resource = _config_int('JOB_MAX_ACTIVE_PER_RESOURCE', 2)
        if (
            max_resource
            and _active_query().filter(JobExecution.resource_group == resource_group).count() >= max_resource
        ):
            raise JobQuotaExceeded('The target resource has reached its active job limit.')


@dataclass(frozen=True, slots=True)
class JobCreationSpec:
    """Canonical persistence input; never domain execution authorization."""

    job_type: str
    operation: str
    queue_name: str
    workload_class: str
    requested_by_user_id: int | None
    integration_type: str | None = None
    integration_instance_id: int | None = None
    scope_type: str | None = None
    scope_key: str | None = None
    resource_group: str | None = None
    parameters: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None
    deduplication_key: str | None = None
    priority: int | None = None
    max_attempts: int = 3
    celery_task_id: str | None = None
    parent_job_id: int | None = None

    def resolved_key(self) -> str:
        return self.deduplication_key or build_deduplication_key(
            self.job_type,
            self.operation,
            self.integration_type,
            self.integration_instance_id,
            self.scope_type,
            self.scope_key,
            fingerprint=payload_fingerprint(self.parameters),
        )


def stage_job_execution(spec: JobCreationSpec) -> tuple[JobExecution, bool]:
    """Stage canonical job and initial subscriber without commit or dispatch.

    The transaction owner must provide domain authorization and lock any
    parent/resource invariants before calling. An existing active record
    is returned unchanged; callers requiring exclusive creation must deny
    that outcome. On any failure the caller must roll back, never dispatch.
    """
    key = spec.resolved_key()
    _acquire_admission_locks(
        f'job-dedup:{key}',
        f'job-user:{spec.requested_by_user_id}' if spec.requested_by_user_id is not None else None,
    )
    acquire_resource_admission_locks(spec.resource_group)
    existing = find_active_job(deduplication_key=key)
    if existing is not None:
        return existing, False

    _enforce_quotas(
        requested_by_user_id=spec.requested_by_user_id,
        workload_class=spec.workload_class,
        resource_group=spec.resource_group,
    )
    job = JobExecution()
    job.job_type = spec.job_type
    job.operation = spec.operation
    job.workload_class = spec.workload_class
    job.queue_name = spec.queue_name
    job.priority = spec.priority if spec.priority is not None else DEFAULT_PRIORITIES.get(spec.workload_class, 5)
    job.status = 'queued'
    job.requested_by_user_id = spec.requested_by_user_id
    job.integration_type = spec.integration_type
    job.integration_instance_id = spec.integration_instance_id
    job.scope_type = spec.scope_type
    job.scope_key = spec.scope_key
    job.resource_group = spec.resource_group
    job.deduplication_key = key
    job.active_deduplication_key = key
    job.parameter_fingerprint = payload_fingerprint(spec.parameters)
    job.payload_json = to_json_compatible(spec.payload or spec.parameters or {})
    job.celery_task_id = spec.celery_task_id or str(uuid4())
    job.parent_job_id = spec.parent_job_id
    job.max_attempts = max(spec.max_attempts, 1)
    job.queued_at = _now()
    db.session.add(job)
    db.session.flush()
    if spec.requested_by_user_id is not None:
        subscriber = JobExecutionSubscriber()
        subscriber.job_execution_id = job.id
        subscriber.user_id = spec.requested_by_user_id
        subscriber.notify_on_completion = True
        subscriber.last_seen_at = _now()
        db.session.add(subscriber)
        db.session.flush()
    return job, True


def create_or_attach_job(
    *,
    job_type: str,
    operation: str,
    queue_name: str,
    workload_class: str,
    requested_by_user_id: int | None,
    integration_type: str | None = None,
    integration_instance_id: int | None = None,
    scope_type: str | None = None,
    scope_key: str | None = None,
    resource_group: str | None = None,
    parameters: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    deduplication_key: str | None = None,
    priority: int | None = None,
    max_attempts: int = 3,
    celery_task_id: str | None = None,
    parent_job_id: int | None = None,
) -> tuple[JobExecution, bool]:
    require_generic_job_creation(operation)
    spec = JobCreationSpec(
        job_type=job_type,
        operation=operation,
        queue_name=queue_name,
        workload_class=workload_class,
        requested_by_user_id=requested_by_user_id,
        integration_type=integration_type,
        integration_instance_id=integration_instance_id,
        scope_type=scope_type,
        scope_key=scope_key,
        resource_group=resource_group,
        parameters=parameters,
        payload=payload,
        deduplication_key=deduplication_key,
        priority=priority,
        max_attempts=max_attempts,
        celery_task_id=celery_task_id,
        parent_job_id=parent_job_id,
    )
    try:
        job, created = stage_job_execution(spec)
        if created:
            db.session.commit()
            return job, True
    except IntegrityError:
        db.session.rollback()
        job = find_active_job(deduplication_key=spec.resolved_key())
        if job is None:
            raise
    attach_job_subscriber(job, requested_by_user_id)
    return job, False


def get_job_by_public_id(public_id: str) -> JobExecution | None:
    return JobExecution.query.filter_by(public_id=public_id).first()


def rollback_job_dispatch_transaction() -> None:
    """Reset the current job-dispatch transaction before emitting failure evidence."""
    db.session.rollback()


def get_job_by_task_id(task_id: str) -> JobExecution | None:
    return JobExecution.query.filter_by(celery_task_id=task_id).first()


def _lock_job_by_task_id(task_id: str) -> JobExecution | None:
    """Serialize worker lifecycle writes with concurrent terminal-state changes."""
    return JobExecution.query.filter_by(celery_task_id=task_id).with_for_update().first()


def _terminalize(job: JobExecution, status: str) -> None:
    job.status = status
    job.active_deduplication_key = None
    job.completed_at = _now()
    job.heartbeat_at = job.completed_at


def _clamp_progress_percent(value: int | float | None) -> int:
    try:
        return max(0, min(int(value or 0), 100))
    except (TypeError, ValueError):
        return 0


def _progress_metadata(job: JobExecution) -> dict[str, Any]:
    payload = dict(getattr(job, 'payload_json', None) or {})
    metadata = payload.get('_progress')
    return dict(metadata) if isinstance(metadata, dict) else {}


def _set_progress_metadata(
    job: JobExecution,
    *,
    percent: int | float | None = None,
    stage: str | None = None,
    target: str | None = None,
) -> None:
    payload = dict(getattr(job, 'payload_json', None) or {})
    metadata = _progress_metadata(job)
    if percent is not None:
        metadata['percent'] = _clamp_progress_percent(percent)
    if stage is not None:
        metadata['stage'] = str(stage)[:120]
    if target is not None:
        metadata['target'] = str(target)[:255]
    metadata['updated_at'] = _now().isoformat()
    payload['_progress'] = metadata
    job.payload_json = to_json_compatible(payload)


def _derived_progress_percent(job: JobExecution) -> int:
    if job.progress_total > 0:
        return _clamp_progress_percent((max(job.progress_current, 0) / job.progress_total) * 100)
    return 0


def mark_job_running(
    task_id: str,
    *,
    message: str | None = None,
    total: int | None = None,
    percent: int | None = None,
    stage: str | None = None,
    target: str | None = None,
) -> JobExecution | None:
    job = _lock_job_by_task_id(task_id)
    if job is None:
        return None
    _require_generic_lifecycle(job)
    if job.is_terminal or job.status == 'cancel_requested':
        return job
    now = _now()
    job.status = 'running'
    job.started_at = job.started_at or now
    job.heartbeat_at = now
    job.attempt_count += 1
    if message is not None:
        job.progress_message = message[:255]
    if total is not None:
        job.progress_total = max(total, 0)
    _set_progress_metadata(
        job,
        percent=percent if percent is not None else _derived_progress_percent(job),
        stage=stage,
        target=target,
    )
    db.session.commit()
    return job


def update_job_progress(
    task_id: str,
    *,
    current: int | None = None,
    total: int | None = None,
    message: str | None = None,
    percent: int | None = None,
    stage: str | None = None,
    target: str | None = None,
) -> JobExecution | None:
    job = _lock_job_by_task_id(task_id)
    if job is None:
        return None
    _require_generic_lifecycle(job)
    if job.is_terminal or job.status == 'cancel_requested':
        return job
    if current is not None:
        job.progress_current = max(current, 0)
    if total is not None:
        job.progress_total = max(total, 0)
    if message is not None:
        job.progress_message = message[:255]
    job.heartbeat_at = _now()
    _set_progress_metadata(
        job,
        percent=percent if percent is not None else _derived_progress_percent(job),
        stage=stage,
        target=target,
    )
    db.session.commit()
    return job


def _append_automatic_terminal_audit(job: JobExecution) -> None:
    if not is_automatic_execution(job):
        return
    event = AuditEvent()
    event.actor_user_id = None
    event.target_type = 'job_execution'
    event.target_id = job.public_id
    event.action = f'automatic_job_{job.status}'
    operation_label = job_operation_label(job.operation)
    status_label = job.status.replace('_', ' ').title()
    event.summary = f'Automatic {operation_label} finished with status {status_label}.'[:255]
    event.metadata_json = to_json_compatible(
        {
            'job_execution_id': job.id,
            'job_public_id': job.public_id,
            'job_type': job.job_type,
            'operation': job.operation,
            'queue_name': job.queue_name,
            'status': job.status,
            'result_summary': job.result_summary_json or {},
            'error_code': job.error_code,
        }
    )
    db.session.add(event)


def mark_job_succeeded(
    task_id: str,
    *,
    result_summary: dict[str, Any] | None = None,
    result_type: str | None = None,
    result_reference: str | None = None,
    partial: bool = False,
) -> JobExecution | None:
    job = _lock_job_by_task_id(task_id)
    if job is None:
        return None
    _require_generic_lifecycle(job)
    if job.is_terminal:
        return job
    if job.status == 'cancel_requested':
        _terminalize(job, 'canceled')
        job.progress_message = 'Canceled before completion was committed'
        _append_automatic_terminal_audit(job)
        db.session.commit()
        return job
    _terminalize(job, 'partially_succeeded' if partial else 'succeeded')
    job.result_summary_json = to_json_compatible(result_summary or {})
    job.result_type = result_type
    job.result_reference = result_reference
    if job.progress_total:
        job.progress_current = job.progress_total
    job.progress_message = 'Completed'
    _set_progress_metadata(job, percent=100, stage='Completed', target='')
    _append_automatic_terminal_audit(job)
    db.session.commit()
    return job


def mark_job_failed(task_id: str, *, error: Exception | str, error_code: str | None = None) -> JobExecution | None:
    job = _lock_job_by_task_id(task_id)
    if job is None:
        return None
    _require_generic_lifecycle(job)
    if job.is_terminal:
        return job
    if job.status == 'cancel_requested':
        _terminalize(job, 'canceled')
        job.progress_message = 'Canceled before failure finalization'
        _append_automatic_terminal_audit(job)
        db.session.commit()
        return job
    _terminalize(job, 'failed')
    job.error_code = error_code or (type(error).__name__ if isinstance(error, Exception) else 'job_failed')
    job.error_message = str(error)[:4000]
    job.progress_message = 'Failed'
    _set_progress_metadata(job, stage='Failed')
    _append_automatic_terminal_audit(job)
    db.session.commit()
    # This is an outbound side effect, never a prerequisite for committing job failure.
    # Delivery reads the same committed identity in an independent maintenance task.
    try:
        from app.platform_operations.jobs.notification_delivery_task import dispatch_failed_job_notification

        cast(Task, dispatch_failed_job_notification).apply_async(
            args=[job.id],
            queue=str(current_app.config.get('JOB_MAINTENANCE_CELERY_QUEUE') or 'maintenance'),
        )
    except (CeleryError, KombuOperationalError, OSError, RuntimeError):
        logging.getLogger(__name__).warning(
            'Job failure notification enqueue unavailable for committed JobExecution %s.',
            job.public_id,
        )
    return job


def request_job_cancel(job: JobExecution) -> JobExecution:
    if _requires_domain_reconciliation(job):
        raise JobCancellationNotAllowed(
            'Infrastructure execution requires domain-owned cancellation and reconciliation.'
        )
    if not job.is_active:
        return job
    job.status = 'cancel_requested'
    job.cancel_requested_at = _now()
    # A cancellation request is recorded by the control plane, not the worker.
    # Preserve the last worker heartbeat so an unresponsive task is not made to
    # look healthy and can be escalated after the configured grace period.
    db.session.commit()
    return job


def mark_job_retrying(task_id: str, *, message: str, error: Exception | str | None = None) -> JobExecution | None:
    job = _lock_job_by_task_id(task_id)
    if job is None:
        return None
    _require_generic_lifecycle(job)
    if job.is_terminal or job.status == 'cancel_requested':
        return job
    job.status = 'retrying'
    job.heartbeat_at = _now()
    job.progress_message = message[:255]
    _set_progress_metadata(job, stage='Retrying')
    if error is not None:
        job.error_code = type(error).__name__ if isinstance(error, Exception) else 'retrying'
        job.error_message = str(error)[:4000]
    db.session.commit()
    return job


def mark_job_canceled(task_id: str, *, message: str = 'Canceled') -> JobExecution | None:
    job = _lock_job_by_task_id(task_id)
    if job is None:
        return None
    _require_generic_lifecycle(job)
    if job.is_terminal:
        return job
    _terminalize(job, 'canceled')
    job.progress_message = message[:255]
    _set_progress_metadata(job, stage='Canceled')
    _append_automatic_terminal_audit(job)
    db.session.commit()
    return job


def job_can_cancel(job: JobExecution) -> bool:
    if _requires_domain_reconciliation(job):
        return False
    return bool(
        job.status == 'queued'
        or (job.status in {'running', 'retrying'} and job.workload_class in HEAVY_WORKLOAD_CLASSES)
    )


def cancel_job_execution(job: JobExecution, *, terminate: bool = False) -> JobExecution:
    if _requires_domain_reconciliation(job):
        raise JobCancellationNotAllowed(
            'Infrastructure execution requires domain-owned cancellation and reconciliation.'
        )
    if not job_can_cancel(job):
        raise JobCancellationNotAllowed(
            'Only queued jobs or cooperative analytics and forecasting jobs can be canceled.'
        )
    if job.celery_task_id:
        try:
            current_app.extensions['celery'].control.revoke(
                job.celery_task_id,
                terminate=terminate,
            )
        except (CeleryError, KombuOperationalError, OSError) as exc:
            raise JobCancellationNotAllowed(
                'Celery cancellation could not be confirmed. The execution remains active.'
            ) from exc
    if job.status == 'queued':
        if job.celery_task_id:
            return mark_job_canceled(job.celery_task_id, message='Canceled before worker execution') or job
        _terminalize(job, 'canceled')
        job.progress_message = 'Canceled before worker execution'
        _append_automatic_terminal_audit(job)
        db.session.commit()
        return job
    request_job_cancel(job)
    job.progress_message = 'Cancellation requested; waiting for a worker checkpoint'
    db.session.commit()
    return job


def is_cancel_requested(task_id: str) -> bool:
    job = get_job_by_task_id(task_id)
    return bool(job and job.status == 'cancel_requested')


def subscriber_user_ids(job: JobExecution, *, notify_only: bool = True) -> list[int]:
    query = JobExecutionSubscriber.query.filter_by(job_execution_id=job.id)
    if notify_only:
        query = query.filter_by(notify_on_completion=True)
    return [row.user_id for row in query.order_by(JobExecutionSubscriber.id.asc()).all()]


def job_snapshot(job: JobExecution) -> dict[str, Any]:
    total = max(job.progress_total, 0)
    current = max(job.progress_current, 0)
    percentage = min(int((current / total) * 100), 100) if total else (100 if job.is_terminal else 0)
    return {
        'job_execution_id': job.id,
        'job_public_id': job.public_id,
        'task_id': job.celery_task_id,
        'job_type': job.job_type,
        'operation': job.operation,
        'workload_class': job.workload_class,
        'queue_name': job.queue_name,
        'priority': job.priority,
        'status': job.status,
        'integration_type': job.integration_type,
        'integration_instance_id': job.integration_instance_id,
        'scope_type': job.scope_type,
        'scope_key': job.scope_key,
        'resource_group': job.resource_group,
        'requested_by_user_id': job.requested_by_user_id,
        'progress_current': current,
        'progress_total': total,
        'progress_percentage': percentage,
        'progress_message': job.progress_message,
        'attempt_count': job.attempt_count,
        'max_attempts': job.max_attempts,
        'queued_at': job.queued_at.isoformat() if job.queued_at else None,
        'started_at': job.started_at.isoformat() if job.started_at else None,
        'heartbeat_at': job.heartbeat_at.isoformat() if job.heartbeat_at else None,
        'finished_at': job.completed_at.isoformat() if job.completed_at else None,
        'error_code': job.error_code,
        'error_message': job.error_message,
        'result': job.result_summary_json or {},
        'is_active': job.is_active,
        'is_complete': job.is_terminal,
    }


def recover_stale_jobs() -> dict[str, int]:
    now = _now()
    running_cutoff = now - timedelta(seconds=_config_int('JOB_RUNNING_STALE_SECONDS', 7200))
    queued_cutoff = now - timedelta(seconds=_config_int('JOB_QUEUED_STALE_SECONDS', 1800))
    cancel_cutoff = now - timedelta(seconds=_config_int('JOB_CANCEL_GRACE_SECONDS', 120))
    candidates = JobExecution.query.filter(JobExecution.status.in_(ACTIVE_JOB_STATUSES)).all()
    recovered = 0
    expired = 0
    canceled = 0
    for job in candidates:
        # Heartbeat loss or broker revoke is not proof that external mutation
        # stopped. Keep the record and active slot until domain reconciliation.
        if _requires_domain_reconciliation(job):
            continue
        if (
            job.status == 'cancel_requested'
            and job.cancel_requested_at is not None
            and job.cancel_requested_at < cancel_cutoff
        ):
            if job.celery_task_id:
                try:
                    current_app.extensions['celery'].control.revoke(
                        job.celery_task_id,
                        terminate=True,
                        signal='SIGTERM',
                    )
                except (CeleryError, KombuOperationalError, OSError):
                    current_app.logger.warning(
                        'Could not revoke overdue cancellation for job %s; keeping cancellation pending.',
                        job.public_id,
                        exc_info=True,
                    )
                    # Do not release the deduplication slot or claim a worker stopped.
                    # Reconcile other stale jobs; retry this cancellation later.
                    continue
            _terminalize(job, 'canceled')
            job.error_code = None
            job.error_message = None
            job.progress_message = 'Force canceled after cooperative cancellation timeout'
            _append_automatic_terminal_audit(job)
            recovered += 1
            canceled += 1
            continue

        stale = False
        stale_reason = ''
        if job.status == 'queued':
            stale = bool((job.expires_at is not None and job.expires_at < now) or job.queued_at < queued_cutoff)
            if stale:
                stale_reason = 'queued_start_timeout'
        elif job.status in {'running', 'retrying'}:
            heartbeat = job.heartbeat_at or job.started_at or job.queued_at
            stale = heartbeat < running_cutoff
            if stale:
                stale_reason = 'stale_worker_heartbeat'
        if not stale:
            continue
        if job.status == 'queued' and job.celery_task_id:
            try:
                current_app.extensions['celery'].control.revoke(job.celery_task_id, terminate=False)
            except (CeleryError, KombuOperationalError, OSError):
                current_app.logger.warning(
                    'Could not revoke stale queued Celery task %s before terminalizing job %s.',
                    job.celery_task_id,
                    job.public_id,
                    exc_info=True,
                )
        _terminalize(job, 'expired')
        job.error_code = stale_reason
        if stale_reason == 'queued_start_timeout':
            job.error_message = (
                'KAORI marked the job expired because no worker started it before the queued-start deadline.'
            )
            job.progress_message = 'Expired before worker start'
        else:
            job.error_message = 'KAORI marked the job expired because its worker heartbeat became stale.'
            job.progress_message = 'Expired after stale worker heartbeat'
        recovered += 1
        expired += 1
    if recovered:
        db.session.commit()
    return {'recovered': recovered, 'expired': expired, 'canceled': canceled}
