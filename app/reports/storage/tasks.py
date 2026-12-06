from __future__ import annotations

import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from celery import shared_task

from app.artifact_storage.database_cutover import candidate_digest, commit_verified_generation
from app.extensions.db import db
from app.models.job import JobExecution
from app.platform_operations.jobs.execution import JobExecutionContext
from app.platform_operations.jobs.service import subscriber_user_ids
from app.platform_operations.notifications.service import record_operational_activity
from app.reports.storage.database_candidate import build_candidate_backend, require_candidate_target
from app.reports.storage.openbao_credentials import ReportOpenBaoCredentialError
from app.reports.storage.service import (
    clear_report_storage_status_cache,
    get_configured_storage_backend_name,
    refresh_report_storage_readiness,
    scan_report_storage_integrity,
    verify_active_report_storage,
    verify_report_storage_backend,
)
from app.reports.storage.state import get_storage_config_fingerprint

logger = logging.getLogger(__name__)


class ReportStorageVerificationIncomplete(RuntimeError):
    """Raised when strong verification runs but cannot confirm the temporary object."""


class ReportStorageConfigurationChanged(RuntimeError):
    """Raised when the queued verification no longer matches active storage config."""


def _failure_evidence(error: Exception) -> dict[str, str]:
    if isinstance(error, ReportOpenBaoCredentialError):
        return {
            'failure_class': 'credential_source_unqualified',
            'title': 'Report Storage Credential Source Needs Review',
            'message': 'The worker could not qualify the legacy OpenBao credential source before S3 access.',
            'detail': 'Review the sanitized credential resolution stage in the worker log before retrying.',
        }
    error_name = type(error).__name__
    normalized = error_name.lower()
    if 'readtimeout' in normalized or normalized == 'timeouterror':
        return {
            'failure_class': 'read_timeout',
            'title': 'Report Storage Verification Failed',
            'message': 'The storage endpoint timed out during strong verification.',
            'detail': 'The worker did not receive the storage response within the configured read timeout.',
        }
    if 'connecttimeout' in normalized or 'endpointconnection' in normalized or 'connectionerror' in normalized:
        return {
            'failure_class': 'connection_failure',
            'title': 'Report Storage Verification Failed',
            'message': 'The storage endpoint could not be reached during strong verification.',
            'detail': (
                'Review endpoint reachability, DNS, TLS, reverse proxy, and network connectivity from the worker.'
            ),
        }
    if 'clienterror' in normalized:
        return {
            'failure_class': 'provider_rejected',
            'title': 'Report Storage Verification Failed',
            'message': 'The storage provider rejected the strong verification operation.',
            'detail': (
                'Review bucket access and the configured storage identity without exposing credentials in KAORI.'
            ),
        }
    if isinstance(error, ReportStorageVerificationIncomplete):
        return {
            'failure_class': 'verification_incomplete',
            'title': 'Report Storage Verification Incomplete',
            'message': 'KAORI could not confirm the temporary verification object.',
            'detail': 'The write path ran, but the worker could not confirm the verification object before cleanup.',
        }
    return {
        'failure_class': 'provider_error',
        'title': 'Report Storage Verification Failed',
        'message': 'The storage backend did not complete strong verification.',
        'detail': 'Review the report-storage worker log for provider-level technical evidence.',
    }


def _store_verification_evidence(
    *,
    job_execution_id: int | None,
    evidence: dict[str, Any],
) -> None:
    if job_execution_id is None:
        return
    job = db.session.get(JobExecution, job_execution_id)
    if job is None:
        return
    payload = dict(job.payload_json or {})
    payload['verification_evidence'] = dict(evidence)
    job.payload_json = payload
    db.session.commit()


def _record_storage_verification_completion(
    *,
    requested_by_user_id: int | None,
    job_execution_id: int | None,
    backend_name: str,
    success: bool,
    evidence: dict[str, Any],
) -> None:
    job = db.session.get(JobExecution, job_execution_id) if job_execution_id is not None else None
    user_ids = subscriber_user_ids(job) if job is not None else []
    if requested_by_user_id is not None and requested_by_user_id not in user_ids:
        user_ids.insert(0, requested_by_user_id)
    if not user_ids:
        return

    for user_id in user_ids:
        record_operational_activity(
            user_id=user_id,
            event_type='report_storage_verification_completed' if success else 'report_storage_verification_failed',
            status='success' if success else 'error',
            title=(
                'Report Storage Verified'
                if success
                else str(evidence.get('title') or 'Report Storage Verification Failed')
            ),
            message=(
                f'KAORI verified the {backend_name} report storage backend.'
                if success
                else str(evidence.get('message') or 'The report storage backend did not complete strong verification.')
            ),
            detail=(
                'The worker completed write, confirm, and cleanup verification on the active backend.'
                if success
                else str(evidence.get('detail') or 'Review the report-storage worker log for technical evidence.')
            ),
            action_url='/reports/storage?workspace=integrity',
            action_label='View storage',
            action_icon='hard-drive',
            metadata={
                'feedback_delivery': 'activity_center',
                'backend': backend_name,
                'verified': success,
                'job_execution_id': job_execution_id,
                'job_public_id': job.public_id if job is not None else None,
                'failure_class': evidence.get('failure_class'),
            },
            queue_feedback=False,
        )


@shared_task(
    name='app.reports.storage.tasks.refresh_report_storage_readiness_task',
    acks_late=False,
)
def refresh_report_storage_readiness_task() -> dict[str, Any]:
    """Refresh the shared report-storage readiness snapshot from a worker."""

    from app.artifact_storage.runtime_lock import runtime_status_selection

    selection = runtime_status_selection('report')
    if selection is not None and selection.source == 'committed':
        from app.artifact_storage.active_readiness import renew_committed_report_readiness

        return renew_committed_report_readiness()
    return refresh_report_storage_readiness(source='periodic')


@shared_task(
    bind=True,
    name='app.reports.storage.tasks.verify_report_storage_task',
    acks_late=True,
    reject_on_worker_lost=True,
)
def verify_report_storage_task(
    self,
    *,
    backend_name: str,
    config_fingerprint: str,
    requested_by_user_id: int | None,
    job_execution_id: int | None = None,
) -> dict[str, Any]:
    """Run strong write → confirm → delete verification in the storage worker."""

    if backend_name == 's3-candidate':
        job = db.session.get(JobExecution, job_execution_id) if job_execution_id is not None else None
        if (
            job is None
            or job.celery_task_id != str(self.request.id)
            or job.job_type != 'report_storage'
            or job.operation != 'verify_backend'
            or job.scope_type != 'report_storage_backend'
            or job.scope_key != 's3-candidate'
            or (job.payload_json or {}).get('config_fingerprint') != config_fingerprint
        ):
            raise ReportStorageConfigurationChanged('Candidate verification job is unqualified.')
    lifecycle = JobExecutionContext(str(self.request.id), job_execution_id)
    lifecycle.start(
        message='Preparing strong report storage verification.',
        total=3,
        percent=10,
        stage='Preparing Storage Verification',
        target=backend_name.upper(),
    )

    if backend_name == 's3-candidate':
        return _verify_database_candidate(
            lifecycle=lifecycle,
            revision=config_fingerprint,
            job_execution_id=job_execution_id,
            task_id=str(self.request.id),
        )

    current_backend = get_configured_storage_backend_name()
    current_fingerprint = get_storage_config_fingerprint(current_backend)
    if current_backend != backend_name or current_fingerprint != config_fingerprint:
        evidence = {
            'failure_class': 'configuration_changed',
            'title': 'Report Storage Verification Canceled',
            'message': 'The report storage configuration changed before the worker started.',
            'detail': 'Run Verify Storage again so the worker uses the current backend configuration.',
        }
        _store_verification_evidence(job_execution_id=job_execution_id, evidence=evidence)
        public_detail = evidence['detail']
        lifecycle.fail(public_detail, error_code='report_storage_verification_configuration_changed')
        _record_storage_verification_completion(
            requested_by_user_id=requested_by_user_id,
            job_execution_id=job_execution_id,
            backend_name=current_backend,
            success=False,
            evidence=evidence,
        )
        raise ReportStorageConfigurationChanged(public_detail)

    lifecycle.checkpoint(
        current=1,
        total=3,
        percent=30,
        stage='Connecting to Storage',
        target=backend_name.upper(),
        message='Connecting to the active report storage backend from the worker.',
    )

    try:
        clear_report_storage_status_cache()
        lifecycle.checkpoint(
            current=2,
            total=3,
            percent=60,
            stage='Verifying Write Path',
            target=backend_name.upper(),
            message='Writing and confirming the temporary verification object.',
        )
        result = verify_active_report_storage()
        if not bool(result.get('verified')):
            raise ReportStorageVerificationIncomplete('Strong verification could not confirm the temporary object.')
        if result.get('readback_verified') is True and (
            (result.get('readiness') or {}).get('config_fingerprint') != config_fingerprint
            or get_storage_config_fingerprint(backend_name) != config_fingerprint
        ):
            raise ReportStorageConfigurationChanged('Database storage verification no longer matches queued profile.')
    except Exception as exc:
        logger.exception('Report storage verification worker failed.')
        evidence = _failure_evidence(exc)
        _store_verification_evidence(job_execution_id=job_execution_id, evidence=evidence)
        public_detail = evidence['detail']
        lifecycle.fail(public_detail, error_code='report_storage_verification_failed')
        _record_storage_verification_completion(
            requested_by_user_id=requested_by_user_id,
            job_execution_id=job_execution_id,
            backend_name=backend_name,
            success=False,
            evidence=evidence,
        )
        raise

    lifecycle.checkpoint(
        current=3,
        total=3,
        percent=95,
        stage='Committing Verification Result',
        target=backend_name.upper(),
        message='Publishing the verified report storage readiness state.',
    )
    summary = {
        'backend': backend_name,
        'verified': True,
        'verification_mode': 'write_confirm_delete',
        'size_bytes': int(result.get('size_bytes') or 0),
        'exists_after_upload': bool(result.get('exists_after_upload')),
        **({'readback_verified': True} if result.get('readback_verified') is True else {}),
    }
    _store_verification_evidence(
        job_execution_id=job_execution_id,
        evidence={
            'failure_class': None,
            'verified': True,
            **({'readback_verified': True} if result.get('readback_verified') is True else {}),
        },
    )
    lifecycle.succeed(
        result_type='report_storage_verification',
        result_reference=str(result.get('uri') or ''),
        result_summary=summary,
    )
    _record_storage_verification_completion(
        requested_by_user_id=requested_by_user_id,
        job_execution_id=job_execution_id,
        backend_name=backend_name,
        success=True,
        evidence={'verified': True},
    )
    return {'status': 'healthy', **summary}


@shared_task(
    bind=True,
    name='app.reports.storage.tasks.scan_report_storage_integrity_task',
    acks_late=True,
    reject_on_worker_lost=True,
)
def scan_report_storage_integrity_task(
    self,
    *,
    backend_name: str,
    config_fingerprint: str,
    requested_by_user_id: int | None,
    job_execution_id: int | None = None,
) -> dict[str, Any]:
    """Check a bounded retained-reference cohort exclusively in the worker."""
    lifecycle = JobExecutionContext(str(self.request.id), job_execution_id)
    lifecycle.start(
        message='Preparing report artifact integrity scan.',
        total=2,
        percent=10,
        stage='Preparing Scan',
        target=backend_name.upper(),
    )
    if backend_name != get_configured_storage_backend_name() or config_fingerprint != get_storage_config_fingerprint(
        backend_name
    ):
        reason = 'Storage configuration changed. Restart the scan for the active backend.'
        lifecycle.fail(reason, error_code='report_storage_integrity_configuration_changed')
        raise ReportStorageConfigurationChanged(reason)
    try:
        lifecycle.checkpoint(
            current=1,
            total=2,
            percent=50,
            stage='Checking References',
            target=backend_name.upper(),
            message='Checking up to 500 committed report artifact references.',
        )
        result = scan_report_storage_integrity(max_items=500)
        lifecycle.succeed(
            result_type='report_storage_integrity',
            result_reference=backend_name,
            result_summary=result,
        )
        if requested_by_user_id is not None:
            record_operational_activity(
                user_id=requested_by_user_id,
                event_type='report_storage_integrity_scan_completed',
                status='success' if result.get('is_healthy') else 'info',
                title='Report Artifact Integrity Scan Completed',
                message='Review the bounded sample, exceptions, and coverage in Reports Storage.',
                action_url='/reports/storage?workspace=integrity',
                action_label='View results',
                action_icon='scan-search',
                metadata={'job_execution_id': job_execution_id, 'checked_count': result.get('checked_count')},
                queue_feedback=False,
            )
        return {'status': 'completed', 'checked_count': result.get('checked_count')}
    except Exception:
        logger.exception('Report storage integrity worker scan failed.')
        lifecycle.fail(
            'Worker could not complete reference integrity scanning.', error_code='report_storage_integrity_failed'
        )
        if requested_by_user_id is not None:
            record_operational_activity(
                user_id=requested_by_user_id,
                event_type='report_storage_integrity_scan_failed',
                status='error',
                title='Report Artifact Integrity Scan Failed',
                message='The worker could not complete the read-only artifact checks.',
                action_url='/reports/storage?workspace=integrity',
                action_label='View storage',
                action_icon='scan-search',
                metadata={'job_execution_id': job_execution_id},
                queue_feedback=False,
            )
        raise


def _verify_database_candidate(
    *, lifecycle: JobExecutionContext, revision: str, job_execution_id: int | None, task_id: str
) -> dict[str, Any]:
    """Bind candidate work to canonical job and exact revision, never active readiness."""
    job = db.session.get(JobExecution, job_execution_id) if job_execution_id is not None else None
    if (
        job is None
        or job.job_type != 'report_storage'
        or job.operation != 'verify_backend'
        or job.scope_type != 'report_storage_backend'
        or job.scope_key != 's3-candidate'
        or (job.payload_json or {}).get('config_fingerprint') != revision
    ):
        raise ReportStorageConfigurationChanged('Candidate verification job is unqualified.')
    try:
        require_candidate_target(revision)
        digest = candidate_digest('report', revision)
        with TemporaryDirectory(prefix='kaori-report-candidate-ca-') as directory:
            backend = build_candidate_backend(revision, ca_directory=Path(directory))
            result = verify_report_storage_backend(backend, 's3', publish_readiness=False, require_readback=True)
        if not result.get('verified') or result.get('readback_verified') is not True:
            raise ReportStorageVerificationIncomplete('Candidate storage verification incomplete.')
        require_candidate_target(revision)
        if candidate_digest('report', revision) != digest:
            raise ReportStorageConfigurationChanged('Candidate target changed.')
        summary = commit_verified_generation(
            'report',
            revision,
            digest,
            job_execution_id,
            task_id=task_id,
            readback_verified=result['readback_verified'],
        )
        return {'status': 'healthy', **summary}
    except Exception:
        db.session.rollback()
        logger.warning('Report S3 candidate verification failed.')
        # The canonical failure writer preserves any already terminal job;
        # do not overwrite another worker's committed verification evidence.
        lifecycle.fail(
            'Candidate verification failed or configuration changed.',
            error_code='report_storage_candidate_verification_failed',
        )
        raise ReportStorageVerificationIncomplete('Candidate storage verification failed.') from None


def _verify_applied_report_storage(receipt: dict[str, Any]) -> bool:
    """Qualify the exact saved selection while holding shared runtime ownership."""
    from app.artifact_storage.local_profile import require_local_profile
    from app.artifact_storage.runtime_lock import runtime_selection
    from app.reports.storage.service import get_active_report_storage_backend
    from app.reports.storage.state import require_published_report_storage_status

    selection = runtime_selection('report')
    backend = receipt['backend']
    if selection.epoch != receipt['epoch'] or get_configured_storage_backend_name() != backend:
        raise ReportStorageConfigurationChanged('Storage changed after activation.')
    if backend == 'local':
        profile = require_local_profile('report')
        if profile.revision != receipt['target_revision']:
            raise ReportStorageConfigurationChanged('Local profile changed after activation.')
        if selection.source == 'legacy':
            fingerprint = get_storage_config_fingerprint('local')
            result = verify_report_storage_backend(
                get_active_report_storage_backend(),
                'local',
                require_readback=True,
            )
            if not all(result.get(key) is True for key in ('verified', 'readback_verified', 'cleanup_confirmed')):
                raise ReportStorageVerificationIncomplete('Local content verification is incomplete.')
            readiness = refresh_report_storage_readiness(
                'local',
                source='manual_verification',
                expected_fingerprint=fingerprint,
            )
            require_published_report_storage_status(readiness, expected_fingerprint=fingerprint)
            return True
    elif selection.revision != receipt['revision']:
        raise ReportStorageConfigurationChanged('Storage revision changed after activation.')
    result = verify_active_report_storage()
    return all(result.get(key) is True for key in ('verified', 'readback_verified', 'cleanup_confirmed'))


@shared_task(
    bind=True,
    name='app.reports.storage.tasks.recover_report_storage_task',
    acks_late=True,
    reject_on_worker_lost=True,
)
def recover_report_storage_task(self, *, job_execution_id: int | None = None) -> dict[str, Any]:
    """Apply one explicitly authorized, independently proven same-target migration."""
    from app.reports.storage.local_configuration import ReportLocalRelocationError
    from app.reports.storage.recovery import (
        HistoricalHandlingReviewRequired,
        RetainedReportQualificationRequired,
        apply_recovery,
        require_recovery_job,
    )

    task_id = str(self.request.id)
    job = require_recovery_job(job_execution_id, task_id)
    configuration_only = (job.payload_json or {}).get('configuration_only') is True
    lifecycle = JobExecutionContext(task_id, job_execution_id)
    if 'reconnect_report_id' in (job.payload_json or {}):
        from app.reports.storage.historical_recovery import apply_reconnect

        lifecycle.start(message='Verifying the original historical Report object.')
        try:
            restored = apply_reconnect(job.id, task_id)
        except Exception:
            db.session.rollback()
            logger.warning('Historical Report reconnect failed; original reference remains disconnected.')
            lifecycle.fail(
                'Original object or reader could not be qualified. Review credentials and storage policy.',
                error_code='report_historical_reconnect_failed',
            )
            raise ReportStorageVerificationIncomplete('Historical Report recovery failed.') from None
        return restored
    lifecycle.start(message='Verifying and applying the selected Report storage backend.')
    try:
        receipt = apply_recovery(job.id, task_id)
    except HistoricalHandlingReviewRequired:
        db.session.rollback()
        logger.warning('Report transition rejected: historical scope requires operator review.')
        lifecycle.fail('Historical handling requires review.', error_code='report_historical_scope_changed')
        raise ReportStorageVerificationIncomplete('Historical handling requires review.') from None
    except RetainedReportQualificationRequired:
        db.session.rollback()
        logger.warning('Report transition rejected: original retained S3 estate requires qualification.')
        lifecycle.fail(
            'Original retained S3 reader requires qualification.',
            error_code='report_retained_s3_qualification_required',
        )
        raise ReportStorageVerificationIncomplete('Original retained S3 reader requires qualification.') from None
    except ReportLocalRelocationError as exc:
        db.session.rollback()
        logger.warning('Report Local relocation preflight rejected: %s', exc.code)
        lifecycle.fail('Local relocation preflight failed. Review the storage configuration.', error_code=exc.code)
        raise ReportStorageVerificationIncomplete('Report Local relocation preflight failed.') from None
    except Exception as exc:
        db.session.rollback()
        if configuration_only:
            from traceback import extract_tb

            from app.artifact_storage.configuration import configuration_failure_code, configuration_failure_message

            code = configuration_failure_code(exc)
            frames = extract_tb(exc.__traceback__)
            location = f'{frames[-1].name}:{frames[-1].lineno}' if frames else 'unknown'
            logger.warning(
                'REPORT_STORAGE_APPLY=FAIL reason=%s error=%s location=%s', code, type(exc).__name__, location
            )
            lifecycle.fail(configuration_failure_message(code), error_code=code)
        else:
            logger.warning('Report same-target recovery did not complete; inspect committed authority before retry.')
            lifecycle.fail(
                'Apply failed. Review the verified revision, existing artifact access and worker logs.',
                error_code='report_storage_recovery_failed',
            )
        raise ReportStorageVerificationIncomplete('Report storage recovery did not complete.') from None
    from app.artifact_storage.runtime_lock import storage_runtime_lock

    readiness_verified = False
    try:
        with storage_runtime_lock('report'):
            readiness_verified = _verify_applied_report_storage(receipt)
    except Exception:
        db.session.rollback()
        logger.warning('Report configuration was committed but active readiness could not be verified.')
    lifecycle.succeed(
        result_type='report_storage_recovery',
        result_reference=receipt['target_revision'],
        result_summary={
            'backend': receipt['backend'],
            'revision': receipt['revision'],
            'epoch': receipt['epoch'],
            'outcome': 'committed',
            'active_verification_required': not readiness_verified,
            'disconnected_count': receipt.get('disconnected_count', 0),
        },
    )
    return {
        'status': 'committed',
        'revision': receipt['revision'],
        'active_verification_required': not readiness_verified,
    }
