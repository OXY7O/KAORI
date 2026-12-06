from __future__ import annotations

from dataclasses import dataclass

from celery.exceptions import CeleryError
from flask import current_app
from kombu.exceptions import OperationalError as KombuOperationalError
from sqlalchemy.exc import SQLAlchemyError

from app.extensions.db import db
from app.platform_operations.jobs.definitions.base import RegisteredJobDispatchResult
from app.platform_operations.jobs.dispatcher import JobDispatchOptions, enqueue_canonical_job
from app.reports.storage.database_candidate import require_candidate_target
from app.reports.storage.service import get_configured_storage_backend_name
from app.reports.storage.state import get_storage_config_fingerprint
from app.reports.storage.tasks import (
    recover_report_storage_task,
    scan_report_storage_integrity_task,
    verify_report_storage_task,
)

JOB_TYPE = 'report_storage'
OPERATION = 'verify_backend'


class ReportStorageVerificationEnqueueError(RuntimeError):
    """Raised when KAORI cannot register or dispatch strong storage verification."""


def get_report_storage_verification_queue_name() -> str:
    configured = current_app.config.get('REPORT_STORAGE_HEALTH_CELERY_QUEUE', 'maintenance')
    return str(configured or 'maintenance').strip() or 'maintenance'


def enqueue_report_storage_verification(*, requested_by_user_id: int | None) -> RegisteredJobDispatchResult:
    backend_name = get_configured_storage_backend_name()
    config_fingerprint = get_storage_config_fingerprint(backend_name)
    payload = {
        'backend': backend_name,
        'config_fingerprint': config_fingerprint,
        'verification_mode': 'write_confirm_delete',
        'trigger_type': 'manual',
    }

    try:
        job, created = enqueue_canonical_job(
            task=verify_report_storage_task,
            task_kwargs={
                'backend_name': backend_name,
                'config_fingerprint': config_fingerprint,
                'requested_by_user_id': requested_by_user_id,
            },
            job_type='report_storage',
            operation='verify_backend',
            queue_name=get_report_storage_verification_queue_name(),
            workload_class='standard',
            requested_by_user_id=requested_by_user_id,
            scope_type='report_storage_backend',
            scope_key=backend_name,
            resource_group=f'report-storage:{backend_name}',
            parameters=payload,
            payload=payload,
            max_attempts=1,
            dispatch_options=JobDispatchOptions(
                soft_time_limit_seconds=90,
                hard_time_limit_seconds=120,
                require_registered_worker=True,
            ),
        )
    except (CeleryError, KombuOperationalError, OSError, RuntimeError, SQLAlchemyError) as exc:
        db.session.rollback()
        raise ReportStorageVerificationEnqueueError(
            'KAORI could not enqueue the report storage verification worker job.'
        ) from exc

    return RegisteredJobDispatchResult(
        status='queued' if created else 'reused',
        message=(
            'Strong report storage verification was queued.'
            if created
            else 'Strong report storage verification is already active.'
        ),
        job=job,
        created=created,
    )


def enqueue_report_storage_integrity_scan(*, requested_by_user_id: int | None) -> RegisteredJobDispatchResult:
    """Queue bounded read-only reference verification through canonical JobExecution."""
    backend = get_configured_storage_backend_name()
    fingerprint = get_storage_config_fingerprint(backend)
    parameters = {'backend': backend, 'config_fingerprint': fingerprint, 'max_items': 500}
    try:
        job, created = enqueue_canonical_job(
            task=scan_report_storage_integrity_task,
            task_kwargs={
                'backend_name': backend,
                'config_fingerprint': fingerprint,
                'requested_by_user_id': requested_by_user_id,
            },
            job_type='report_storage',
            operation='scan_integrity',
            queue_name=get_report_storage_verification_queue_name(),
            workload_class='standard',
            requested_by_user_id=requested_by_user_id,
            scope_type='report_storage_backend',
            scope_key=backend,
            resource_group=f'report-storage-integrity:{backend}',
            parameters=parameters,
            payload=parameters,
            max_attempts=1,
            dispatch_options=JobDispatchOptions(
                soft_time_limit_seconds=180,
                hard_time_limit_seconds=240,
                require_registered_worker=True,
            ),
        )
    except (CeleryError, KombuOperationalError, OSError, RuntimeError, SQLAlchemyError) as exc:
        db.session.rollback()
        raise ReportStorageVerificationEnqueueError('Integrity scan dispatch failed.') from exc
    return RegisteredJobDispatchResult(
        status='queued' if created else 'reused',
        message='Artifact integrity scan queued.' if created else 'Artifact integrity scan already active.',
        job=job,
        created=created,
    )


def enqueue_report_storage_candidate_verification(
    *, revision: str, requested_by_user_id: int
) -> RegisteredJobDispatchResult:
    require_candidate_target(revision)
    payload = {
        'backend': 's3-candidate',
        'config_fingerprint': revision,
        'verification_mode': 'write_confirm_delete',
        'trigger_type': 'manual',
    }
    try:
        job, created = enqueue_canonical_job(
            task=verify_report_storage_task,
            task_kwargs={
                'backend_name': 's3-candidate',
                'config_fingerprint': revision,
                'requested_by_user_id': requested_by_user_id,
            },
            job_type='report_storage',
            operation='verify_backend',
            queue_name=get_report_storage_verification_queue_name(),
            workload_class='standard',
            requested_by_user_id=requested_by_user_id,
            scope_type='report_storage_backend',
            scope_key='s3-candidate',
            resource_group='report-storage:s3-candidate',
            parameters=payload,
            payload=payload,
            max_attempts=1,
            dispatch_options=JobDispatchOptions(
                soft_time_limit_seconds=90,
                hard_time_limit_seconds=120,
                require_registered_worker=True,
            ),
        )
    except (CeleryError, KombuOperationalError, OSError, RuntimeError, SQLAlchemyError) as exc:
        db.session.rollback()
        raise ReportStorageVerificationEnqueueError('Could not queue candidate storage verification.') from exc
    return RegisteredJobDispatchResult(
        status='queued' if created else 'reused',
        message='Candidate storage verification requested.',
        job=job,
        created=created,
    )


@dataclass(frozen=True, slots=True)
class ReportStorageRecoveryOptions:
    verify_candidate: bool = False
    local_path: str | None = None
    retained_reader_revision: str | None = None
    historical_handling: dict[str, str] | None = None
    configuration_only: bool = False


def enqueue_report_storage_recovery(
    *,
    revision: str,
    epoch: int,
    backend: str,
    requested_by_user_id: int,
    auth_generation: int,
    options: ReportStorageRecoveryOptions | None = None,
) -> RegisteredJobDispatchResult:
    """Canonical worker handoff contains only revision and non-secret evidence."""
    options = options or ReportStorageRecoveryOptions()
    payload = {
        'revision': revision,
        'epoch': epoch,
        'backend': backend,
        'auth_generation': auth_generation,
        'verify_candidate': options.verify_candidate,
        'local_path': options.local_path,
        'historical_handling': options.historical_handling or {'mode': 'retain'},
        **(
            {'retained_reader_revision': options.retained_reader_revision}
            if options.retained_reader_revision is not None
            else {}
        ),
    }
    if options.configuration_only:
        payload = {
            'configuration_only': True,
            'revision': revision if backend == 's3' else None,
            'epoch': epoch,
            'backend': backend,
            'auth_generation': auth_generation,
            'local_path': options.local_path,
        }
    job, created = enqueue_canonical_job(
        task=recover_report_storage_task,
        task_kwargs={},
        job_type='report_storage',
        operation='recover_same_target',
        queue_name=get_report_storage_verification_queue_name(),
        workload_class='standard',
        requested_by_user_id=requested_by_user_id,
        scope_type='report_storage_backend',
        scope_key='s3-recovery',
        resource_group='report-storage:s3-recovery',
        parameters=payload,
        payload=payload,
        max_attempts=1,
        dispatch_options=JobDispatchOptions(
            soft_time_limit_seconds=240,
            hard_time_limit_seconds=300,
            require_registered_worker=True,
        ),
    )
    return RegisteredJobDispatchResult(
        status='queued' if created else 'reused',
        message='Report storage recovery requested.',
        job=job,
        created=created,
    )


def enqueue_historical_report_reconnect(
    *,
    report_id: int,
    scope: str,
    reader_revision: str | None,
    epoch: int,
    requested_by_user_id: int,
    auth_generation: int,
) -> RegisteredJobDispatchResult:
    """Reuse the canonical maintenance recovery task; no credentials in the job."""
    payload = {
        'reconnect_report_id': report_id,
        'reconnect_scope': scope,
        'reader_revision': reader_revision,
        'epoch': epoch,
        'auth_generation': auth_generation,
    }
    job, created = enqueue_canonical_job(
        task=recover_report_storage_task,
        task_kwargs={},
        job_type='report_storage',
        operation='recover_same_target',
        queue_name=get_report_storage_verification_queue_name(),
        workload_class='standard',
        requested_by_user_id=requested_by_user_id,
        scope_type='report_storage_backend',
        scope_key='s3-recovery',
        resource_group='report-storage:s3-recovery',
        parameters={**payload, 'requester_id': requested_by_user_id},
        payload=payload,
        max_attempts=1,
        dispatch_options=JobDispatchOptions(
            soft_time_limit_seconds=240,
            hard_time_limit_seconds=300,
            require_registered_worker=True,
        ),
    )
    return RegisteredJobDispatchResult(
        status='queued' if created else 'reused',
        message='Historical report recovery requested.',
        job=job,
        created=created,
    )
