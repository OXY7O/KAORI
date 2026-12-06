import logging
from pathlib import Path
from typing import Any

from flask import current_app, make_response, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_fresh
from sqlalchemy.exc import SQLAlchemyError

from app.access.rbac.decorators import permission_required
from app.artifact_storage.ca_upload import submitted_storage_ca as _submitted_storage_ca
from app.artifact_storage.runtime_lock import (
    StorageJobDispatchDeferred,
    StorageRuntimeBusy,
    storage_configuration_available,
)
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.extensions.limiter import limiter
from app.models.job import JobExecution
from app.platform_operations.jobs.constants import ACTIVE_JOB_STATUSES
from app.platform_operations.jobs.dispatcher import JobWorkerUnavailable
from app.platform_operations.jobs.service import JobQuotaExceeded
from app.platform_operations.notifications.feedback import queue_operational_feedback
from app.platform_operations.notifications.service import record_operational_activity
from app.reports.storage import publication_handoff as handoff
from app.reports.storage.configuration_service import (
    ReportStorageSubmissionError,
    save_report_policy_configuration,
    save_report_storage_candidate,
    submit_historical_report_reconnect,
    submit_report_candidate_verification,
    submit_report_credential_publication,
    submit_report_local_configuration,
    submit_report_s3_configuration,
)
from app.reports.storage.errors import ReportStorageConfigurationUnavailable, ReportStorageUnavailable
from app.reports.storage.jobs import (
    ReportStorageVerificationEnqueueError,
    enqueue_report_storage_integrity_scan,
    enqueue_report_storage_verification,
)
from app.reports.storage.service import (
    get_report_configuration_job,
    get_report_storage_payload,
    load_report_candidate_metadata,
    load_report_local_apply_metadata,
    load_report_recovery_metadata,
    load_report_storage_workspace,
    normalize_storage_workspace,
)
from app.reports.storage.verification import get_report_storage_verification_presentation
from app.reports.web import render_reports_unavailable

logger = logging.getLogger(__name__)


@permission_required('reports.manage_storage')
def storage() -> ResponseReturnValue:
    workspace = normalize_storage_workspace(request.args.get('workspace'))
    configuration_job = None
    configuration_result = None
    if workspace == 'overview' and storage_configuration_available() and request.args.get('configuration_job'):
        configuration_job = _get_configuration_job(request.args.get('configuration_job', type=int))
        if configuration_job is None:
            return redirect(url_for('reports.storage', workspace='overview'), code=303)
        if configuration_job.status not in ACTIVE_JOB_STATUSES:
            configuration_result = _configuration_result(configuration_job)
            configuration_job = None
    try:
        payload, report_domain_policy = load_report_storage_workspace(workspace=workspace)
    except (
        OSError,
        SQLAlchemyError,
        ReportStorageUnavailable,
        StorageRuntimeBusy,
        StorageRuntimeFenced,
        ReportStorageConfigurationUnavailable,
    ):
        logger.exception('Reports Storage could not be loaded.')

        recovery_context = _development_storage_recovery_context(configuration_job, configuration_result)
        if (
            recovery_context is not None
            and workspace == 'overview'
            and request.headers.get('HX-Request') == 'true'
            and request.headers.get('HX-Target') == 'report-database-candidate-title-content'
            and request.args.get('configure_backend') in {'local', 's3'}
        ):
            return make_response(
                render_template('components/storage_candidate_form.html', **recovery_context),
                200,
                {'Cache-Control': 'no-store, max-age=0'},
            )
        return render_reports_unavailable(
            page_title='Reports Storage',
            description='Review artifact storage, integrity, lifecycle, and recovery.',
            reason='KAORI could not inspect the active report storage backend. Configuration remains unchanged while connectivity is restored.',
            retry_url=url_for('reports.storage'),
            recovery_context=recovery_context,
        )
    approved = handoff.intent() if payload.get('active_backend') == 'local' else None
    publication_ready = bool(
        approved
        and approved.actor == int(current_user.id)
        and login_fresh()
        and not current_user.is_external
        and handoff.socket_ready(approved)
    )
    candidate = None
    local_apply = {}
    if workspace == 'overview':
        candidate = load_report_candidate_metadata(payload=payload)
        local_apply = load_report_local_apply_metadata()
    response = make_response(
        render_template(
            'reports/storage/index.html',
            payload=payload,
            publication_ready=publication_ready,
            database_candidate=candidate,
            candidate_editable=not current_user.is_external and (login_fresh() or storage_configuration_available()),
            report_domain_policy=report_domain_policy,
            local_apply=local_apply,
            simple_storage_configuration=storage_configuration_available(),
            configuration_job=configuration_job,
            configuration_result=configuration_result,
            configuration_failed=request.args.get('configuration_failed') == '1',
            configuration_failure_message=(
                session.pop('report_storage_configuration_failure', None)
                if storage_configuration_available() and request.args.get('configuration_failed') == '1'
                else None
            ),
            managed_local_root=str(Path(current_app.instance_path) / 'artifact-storage' / 'report'),
        )
    )
    response.headers['Cache-Control'] = 'no-store, max-age=0'
    return response


def _development_storage_recovery_context(
    configuration_job: JobExecution | None,
    configuration_result: dict[str, str] | None,
) -> dict[str, Any] | None:
    """Expose both existing configuration choices without active storage health I/O."""
    if not storage_configuration_available() or current_user.is_external:
        return None
    try:
        metadata = load_report_recovery_metadata()
        if metadata is None:
            return None
        active_backend, local_apply, candidate = metadata
        selected_backend = request.args.get('configure_backend', active_backend)
        if selected_backend not in {'local', 's3'}:
            selected_backend = active_backend
        failure = (
            session.pop('report_storage_configuration_failure', None)
            if request.args.get('configuration_failed') == '1'
            else None
        )
        default_root = str(Path(current_app.instance_path) / 'artifact-storage' / 'report')
        return {
            'candidate_title_id': 'report-database-candidate-title',
            'candidate_simple_flow': True,
            'candidate_domain_label': 'Report Storage',
            'candidate_embedded': True,
            'candidate_active_backend': active_backend,
            'candidate_selected_backend': selected_backend,
            'candidate_local_apply': local_apply,
            'candidate_editable': True,
            'candidate_local_location': local_apply.get('root_dir', default_root),
            'candidate_recovery_url': url_for('reports.apply_database_storage_recovery'),
            'candidate_local_url': url_for(
                'reports.storage', workspace='overview', configure_backend='local', open_configuration='1'
            ),
            'candidate_s3_url': url_for(
                'reports.storage', workspace='overview', configure_backend='s3', open_configuration='1'
            ),
            'candidate_modal_open': bool(
                configuration_job or configuration_result or failure or request.args.get('open_configuration') == '1'
            ),
            'configuration_job': configuration_job,
            'configuration_result': configuration_result,
            'configuration_failed': bool(failure),
            'configuration_failure_message': failure,
            'database_candidate': candidate,
            'managed_local_root': default_root,
            'candidate_save_url': url_for('reports.save_database_storage_candidate'),
            'candidate_bucket_placeholder': 'kaori-reports',
            'candidate_prefix_placeholder': 'reports',
        }
    except Exception:
        logger.exception('Report storage recovery controls could not be loaded.')
        return None


@permission_required('reports.manage_storage')
def verify_storage() -> ResponseReturnValue:
    workspace = normalize_storage_workspace(request.form.get('workspace'))
    try:
        outcome = enqueue_report_storage_verification(
            requested_by_user_id=int(current_user.id),
        )
        assert outcome.job is not None, 'Report storage verification must own a JobExecution.'
    except ReportStorageVerificationEnqueueError:
        logger.exception('Report storage verification dispatch failed.')
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_verification',
            status='error',
            title='Report Storage Verification Could Not Start',
            message='KAORI could not dispatch strong storage verification to the worker.',
            detail='Review Celery broker and report-storage worker availability, then retry.',
            action_url=url_for('reports.storage', workspace='integrity'),
            action_label='View storage',
            action_icon='hard-drive',
            metadata={'outcome': 'dispatch_failed'},
            queue_feedback=True,
        )
    else:
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_verification',
            status='success' if outcome.created else 'info',
            title=(
                'Report Storage Verification Queued'
                if outcome.created
                else 'Report Storage Verification Already Active'
            ),
            message=outcome.message,
            detail=(
                'The report-storage worker owns provider connectivity, write confirmation, cleanup, '
                'and technical traceback evidence.'
            ),
            action_url=url_for('reports.storage', workspace='integrity'),
            action_label='View verification',
            action_icon='hard-drive',
            metadata={
                'outcome': outcome.status,
                'job_execution_id': outcome.job.id,
                'job_public_id': outcome.job.public_id,
                'created': outcome.created,
            },
            queue_feedback=True,
        )
    return redirect(url_for('reports.storage', workspace=workspace))


@permission_required('reports.manage_storage')
def storage_verification_status() -> ResponseReturnValue:
    verification_execution = get_report_storage_verification_presentation()
    response = make_response(
        render_template(
            'reports/storage/_verification_status.html',
            verification_execution=verification_execution,
        )
    )
    response.headers['Cache-Control'] = 'no-store, max-age=0'
    return response


@permission_required('reports.manage_storage')
def scan_storage_integrity() -> ResponseReturnValue:
    try:
        payload = get_report_storage_payload(workspace='integrity')
        if not payload['integrity_actions_enabled']:
            return redirect(url_for('reports.storage', workspace='integrity'))
        outcome = enqueue_report_storage_integrity_scan(requested_by_user_id=int(current_user.id))
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_integrity_scan_requested',
            status='success' if outcome.created else 'info',
            title='Artifact Integrity Scan Queued' if outcome.created else 'Artifact Scan Already Active',
            message=outcome.message,
            action_url=url_for('reports.storage', workspace='integrity'),
            action_label='View scan',
            action_icon='scan-search',
            metadata={'job_execution_id': outcome.job.id if outcome.job is not None else None},
            queue_feedback=True,
        )
    except ReportStorageVerificationEnqueueError:
        logger.exception('Report artifact integrity scan dispatch failed.')
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_integrity_scan_dispatch_failed',
            status='error',
            title='Artifact Integrity Scan Could Not Start',
            message='KAORI could not dispatch the read-only scan to the storage worker.',
            detail='Check the worker and broker then retry.',
            action_url=url_for('reports.storage', workspace='integrity'),
            action_label='View storage',
            action_icon='scan-search',
            metadata={'outcome': 'dispatch_failed'},
            queue_feedback=True,
        )
    return redirect(url_for('reports.storage', workspace='integrity'))


@permission_required('reports.manage_storage')
@limiter.limit('5 per minute', methods=['POST'])
def publish_storage_candidate() -> ResponseReturnValue:
    """Fresh local primary assurance and durable attempt audit precede IPC."""
    approved = None
    actor_id = int(current_user.id)
    try:
        approved, published = submit_report_credential_publication(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
        )
    except Exception:
        return make_response('Publication authorization or input rejected.', 403, {'Cache-Control': 'no-store'})
    # Native state may already have changed even if response/audit was lost.
    record_operational_activity(
        user_id=actor_id,
        event_type='report_storage_publication',
        status='success' if published else 'error',
        title='Report credential published' if published else 'Report publication requires review',
        message='Native publication confirmed; storage remains unchanged.'
        if published
        else 'Inspect native state before retrying. Storage remains unchanged.',
        metadata={
            'operation': approved.operation,
            'cluster_id': approved.cluster,
            'outcome': 'published' if published else 'uncertain',
        },
        queue_feedback=True,
    )
    response = redirect(url_for('reports.storage', workspace='overview'))
    response.headers['Cache-Control'] = 'no-store'
    return response


def _get_configuration_job(
    job_id: int | None,
) -> JobExecution | None:
    return get_report_configuration_job(
        job_id,
        actor_id=int(current_user.id),
    )


def _configuration_result(job: JobExecution) -> dict[str, str]:
    """Present only persisted terminal evidence, without a duplicate toast."""
    summary = job.result_summary_json or {}
    disconnected = summary.get('disconnected_count', 0)
    disconnected_note = (
        f' {disconnected} historical report(s) disconnected; original files preserved.'
        if type(disconnected) is int and disconnected > 0
        else ''
    )
    if (
        job.status == 'succeeded'
        and summary.get('outcome') == 'committed'
        and summary.get('active_verification_required') is False
    ):
        return {
            'state': 'success',
            'title': 'Report Storage Saved',
            'message': 'The storage configuration was saved and verified.' + disconnected_note,
            'icon': 'circle-check',
            'tone': 'normal',
        }
    if job.status == 'succeeded' and summary.get('outcome') == 'committed':
        return {
            'state': 'warning',
            'title': 'Report Storage Verification Incomplete',
            'message': 'Configuration was saved but active verification failed. Review readiness before retrying.'
            + disconnected_note,
            'icon': 'triangle-alert',
            'tone': 'warning',
        }
    if isinstance(job.error_code, str) and job.error_code.startswith('storage_configuration_'):
        from app.artifact_storage.configuration import configuration_failure_message

        return {
            'state': 'failed',
            'title': 'Report Storage Configuration Failed',
            'message': configuration_failure_message(job.error_code),
            'icon': 'circle-x',
            'tone': 'critical',
        }
    message = {
        'report_retained_s3_qualification_required': 'Existing S3 reports need their original reader qualified before activating this destination.',
        'report_historical_scope_changed': 'Historical scope or active jobs changed. Reopen the dialog and review the affected reports.',
        'report_local_destination_unmanaged': 'External paths are not allowed. Use KAORI artifact-storage.',
        'report_local_destination_unavailable': 'The folder is unavailable or not writable. Choose an accessible folder.',
        'report_local_relocation_capacity': 'The destination has insufficient free space for retained reports. Choose another location or free capacity.',
        'report_local_relocation_conflict': 'The destination conflicts with retained report files or filesystem identity. Select a dedicated location.',
        'report_local_relocation_source': 'A retained Local report is missing, unreadable or differs in size. Restore the affected file before retrying.',
    }.get(job.error_code or '', 'Review the current storage configuration and job evidence before retrying.')
    return {
        'state': 'failed',
        'title': 'Report Storage Configuration Failed',
        'message': message,
        'icon': 'circle-x',
        'tone': 'critical',
    }


@permission_required('reports.manage_storage')
def storage_configuration_status() -> ResponseReturnValue:
    job = _get_configuration_job(request.args.get('job_id', type=int)) if storage_configuration_available() else None
    if job is None:
        response = make_response('', 200)
        response.headers['HX-Redirect'] = url_for('reports.storage', workspace='overview')
    elif job.status not in ACTIVE_JOB_STATUSES:
        backend = 's3' if (job.payload_json or {}).get('backend') == 's3' else 'local'
        response = make_response('', 200)
        response.headers['HX-Redirect'] = url_for(
            'reports.storage',
            workspace='overview',
            configure_backend=backend,
            open_configuration='1',
            configuration_job=job.id,
        )
    else:
        response = make_response(render_template('reports/storage/_configuration_status.html', configuration_job=job))
    response.headers['Cache-Control'] = 'no-store, max-age=0'
    return response


def _configuration_submit_failure(stage: str, error: Exception) -> str:
    """Expose a bounded failure reason without disclosing submitted credentials."""
    logger.warning('REPORT_STORAGE_SUBMIT=FAIL stage=%s error=%s', stage, type(error).__name__)
    if isinstance(error, JobWorkerUnavailable):
        return 'Report storage worker is unavailable or has not loaded the configuration task. Restart the maintenance worker and retry.'
    if isinstance(error, JobQuotaExceeded):
        return 'The active job limit has been reached. Retry when an active job finishes.'
    if isinstance(error, StorageJobDispatchDeferred):
        return 'Storage is busy. Retry after the current storage operation finishes.'
    if stage in {'historical_acknowledgement', 'candidate_save', 'candidate_target'} and type(error) is ValueError:
        # Only known, fixed exception arguments map to fixed public messages.
        # Never reflect arbitrary exception text or submitted values.
        if len(error.args) == 1 and isinstance(error.args[0], str):
            reason = {
                'Storage endpoint differs from the deployment target.': 'Endpoint URL differs from the approved deployment target.',
                'Storage bucket differs from the deployment target.': 'Bucket differs from the approved deployment target.',
                'Storage region differs from the deployment target.': 'Region differs from the approved deployment target.',
                'Storage prefix differs from the deployment target.': 'Object Prefix differs from the approved deployment target.',
                'Storage addressing style differs from the deployment target.': 'Addressing Style differs from the approved deployment target.',
                'Storage target is unqualified.': 'The deployment storage target is incomplete or invalid.',
                'Archive and Report targets must be independent.': 'Report and Archive storage require separate buckets.',
                'Storage targets must be independent.': 'Report and Archive storage require separate buckets.',
                'Committed storage targets must be independent.': 'Report and Archive storage require separate buckets.',
                'Independent storage outbound authority is unavailable.': (
                    'Deployment outbound storage policy is unavailable. Ask the deployment administrator to mount '
                    'the approved origins policy at /run/kaori/storage-egress.'
                ),
                'Storage outbound authority is unqualified.': 'Deployment outbound storage policy is invalid.',
                'Storage endpoint is outside approved outbound origins.': 'The endpoint is not an approved outbound origin.',
                'Storage outbound trust material differs.': 'The approved TLS trust material does not match.',
                'Storage outbound authority changed.': 'Outbound storage policy changed. Retry after review.',
                'Upload the approved CA certificate for this destination.': 'Upload the approved CA certificate for this destination.',
                'Custom CA file is only allowed with Custom CA Trust.': 'Select Custom CA Trust before uploading a certificate.',
                'Uploaded CA certificate differs from approved endpoint trust.': 'The uploaded CA differs from the approved endpoint certificate bundle.',
                'Invalid storage CA file.': 'Choose one nonempty public PEM certificate file (maximum 1 MiB).',
                'Choose a valid storage TLS trust mode.': 'Choose System CA Trust or Custom CA Trust.',
                'Storage TLS trust mode differs from approved endpoint trust.': 'The selected TLS trust mode differs from approved endpoint trust. Review the endpoint policy.',
                'Storage CA bundle is unqualified.': 'The deployment CA bundle is invalid.',
                'Storage CA bundle must contain only PEM certificates.': 'The deployment CA bundle must contain only certificates.',
                'Unexpected ambient AWS trust configuration.': 'Review the deployment AWS TLS trust configuration.',
                'Use an HTTPS S3 endpoint without credentials or path.': 'Enter an HTTPS endpoint without credentials or a URL path.',
                'Invalid S3 profile.': 'Review bucket, region, prefix and addressing style.',
                'Exact Report S3 credential material could not be qualified.': 'Enter a complete valid S3 credential pair.',
                'Enter raw S3 credentials.': 'Enter the original S3 credential pair.',
                'Enter a separate read-only credential pair for the original Report destination.': 'Enter read-only credentials for the original S3 reports.',
                'Original Report reader requires separate credentials.': 'Use different credentials for the original reader and new writer.',
                'Original Report reader is not required for the same target.': 'Leave original reader credentials empty when using the original target.',
                'Original Report reader is not required.': 'Original reader credentials are not required for this configuration.',
                'Original Report bucket is reserved for read-only access.': 'Choose a different bucket for new reports.',
                'Original Report and Archive prefixes are not independent.': 'Original Report and Archive prefixes overlap.',
                'Original Report reader conflicts with admitted Archive storage.': 'Original reader conflicts with admitted Archive storage.',
                'Original Report reader requires a dedicated nonempty prefix.': 'The original Report prefix must be nonempty.',
                'Choose a valid historical artifact handling option.': 'Choose Retain or Disconnect and review the acknowledgement.',
                'Acknowledge the loss of historical download access.': 'Acknowledge the loss of historical download access.',
                'Historical report scope changed. Reopen the dialog and review.': 'Historical reports changed. Reopen the dialog and review the affected records.',
                'Leave original reader credentials empty when disconnecting.': 'Leave original reader credentials empty when disconnecting.',
                'Disconnect requires a different storage destination, not credential rotation.': 'Disconnect is only for destination changes, not credential rotation.',
                'Candidate changed; reload before replacing.': 'The saved configuration changed. Reopen the dialog before retrying.',
                'Candidate revision changed.': 'The saved configuration changed. Reopen the dialog before retrying.',
            }.get(error.args[0])
            if reason:
                return reason
    if stage == 'candidate_target' and isinstance(error, OSError):
        return 'Deployment TLS or outbound policy material is unavailable.'
    return {
        'authorization': 'Your session cannot authorize this storage change.',
        'input': 'The submitted storage settings are invalid. Check the fields and retry.',
        'historical_acknowledgement': 'Review the historical artifact handling choice and acknowledgement.',
        'local_destination': 'Choose a writable Report folder inside KAORI artifact-storage.',
        'selection': 'The storage configuration changed or another configuration job is active. Refresh and retry.',
        'candidate': 'The S3 configuration could not be saved or qualified.',
        'candidate_save': 'The S3 candidate could not be saved. Review the settings and credential pair.',
        'candidate_target': 'The S3 target could not be qualified. Review deployment target and trust policy.',
        'audit': 'The configuration request could not be recorded in PostgreSQL.',
        'dispatch': 'The configuration job could not be queued. Check the maintenance worker and job dispatcher.',
    }.get(stage, 'The configuration request could not be completed.')


def _configure_development_s3() -> ResponseReturnValue:
    """Save an encrypted candidate and queue its verification and activation in one action."""
    session.pop('report_storage_configuration_failure', None)
    job_id = None
    partial_feedback = (
        request.headers.get('HX-Request') == 'true'
        and request.headers.get('HX-Target') == 'report-database-candidate-title-feedback'
    )
    try:
        actor_id, job_id = submit_report_s3_configuration(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
            load_uploaded_ca=_submitted_storage_ca,
        )
    except ReportStorageSubmissionError as submission_error:
        stage, exc = submission_error.stage, submission_error.error
        message = _configuration_submit_failure(stage, exc)
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_database_candidate',
            status='error',
            title='Report Storage Configuration Failed',
            message=message,
            metadata={'outcome': 'configuration_rejected', 'feedback_delivery': 'activity_center'},
            queue_feedback=False,
        )
        if partial_feedback and stage not in {'audit', 'dispatch'}:
            return make_response(
                render_template(
                    'reports/storage/_configuration_rejection.html',
                    configuration_failure_message=message,
                ),
                200,
                {'Cache-Control': 'no-store, max-age=0'},
            )
        session['report_storage_configuration_failure'] = message
    else:
        record_operational_activity(
            user_id=actor_id,
            event_type='report_storage_database_candidate',
            status='info',
            title='Report Storage Verification Queued',
            message='Storage will activate automatically after successful verification.',
            metadata={
                'outcome': 'configuration_queued',
                'job_execution_id': job_id,
                'feedback_delivery': 'activity_center',
            },
            queue_feedback=False,
        )
    destination = url_for(
        'reports.storage',
        workspace='overview',
        configure_backend='s3',
        open_configuration='1',
        configuration_job=job_id,
        configuration_failed='1' if job_id is None else None,
    )
    if partial_feedback:
        # A committed candidate may have a new revision even if dispatch fails.
        # Reload from persisted authority rather than reuse the old form revision.
        return make_response('', 200, {'HX-Redirect': destination, 'Cache-Control': 'no-store, max-age=0'})
    return make_response(redirect(destination, code=303), 303, {'Cache-Control': 'no-store, max-age=0'})


@permission_required('reports.manage_storage')
@limiter.limit('5 per minute', methods=['POST'])
def save_database_storage_candidate() -> ResponseReturnValue:
    """Persist an encrypted, inactive candidate and audit in one transaction."""
    if storage_configuration_available() and request.form.get('configure_and_verify') == 'true':
        return _configure_development_s3()
    try:
        feedback = save_report_storage_candidate(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
        )
    except Exception:
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_database_candidate',
            status='error',
            title='Report Storage Configuration Rejected',
            message='Configuration or authorization was rejected. No new revision was saved.',
            metadata={'outcome': 'save_rejected', 'feedback_delivery': 'toast'},
            queue_feedback=True,
        )
    else:
        queue_operational_feedback(feedback)
    return make_response(
        redirect(url_for('reports.storage', workspace='overview', configure_backend='s3'), code=303),
        303,
        {'Cache-Control': 'no-store, max-age=0'},
    )


@permission_required('reports.manage_storage')
@limiter.limit('5 per minute', methods=['POST'])
def verify_database_storage_candidate() -> ResponseReturnValue:
    """Queue verification with a revision only, never credential material."""
    try:
        actor_id, revision, job, created = submit_report_candidate_verification(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
        )
    except Exception:
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_database_candidate',
            status='error',
            title='Report Storage Verification Rejected',
            message='Verification could not be requested. Review configuration and authorization before retrying.',
            metadata={'outcome': 'verification_rejected', 'feedback_delivery': 'toast'},
            queue_feedback=True,
        )
    else:
        record_operational_activity(
            user_id=actor_id,
            event_type='report_storage_database_candidate',
            status='info',
            title='Report Storage Verification Queued' if created else 'Report Storage Verification Already Active',
            message='The worker owns verification of the saved revision. Active storage is unchanged.',
            metadata={
                'revision': revision,
                'outcome': 'queued' if created else 'reused',
                'job_execution_id': job.id if job else None,
                'feedback_delivery': 'toast',
            },
            queue_feedback=True,
        )
    return make_response(
        redirect(url_for('reports.storage', workspace='overview', configure_backend='s3'), code=303),
        303,
        {'Cache-Control': 'no-store, max-age=0'},
    )


@permission_required('reports.manage_storage')
@limiter.limit('5 per minute', methods=['POST'])
def save_report_domain_policy() -> ResponseReturnValue:
    """Save defaults independently of any storage backend transition."""
    try:
        feedback = save_report_policy_configuration(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
        )
    except ReportStorageSubmissionError as submission_error:
        stage, exc = submission_error.stage, submission_error.error
        logger.warning('REPORT_DOMAIN_POLICY_SAVE=FAIL stage=%s error=%s', stage, type(exc).__name__)
        messages = {
            'Your current password was not accepted.': 'Your current password was not accepted. Re-enter your KAORI password.',
            'Unqualified actor': 'Sign in again with an authorized local account.',
            'Schedule policy authorization is required.': 'Report schedule management permission is required.',
            'Invalid report policy input.': 'Refresh the page and submit the report defaults again.',
            'Invalid report domain policy.': 'Review the timezone and PDF classification values.',
            'Use a valid IANA timezone.': 'Use a valid IANA timezone, such as Asia/Jakarta.',
            'Report domain policy revision changed.': 'The policy changed. Refresh the page before saving again.',
        }
        message = messages.get(str(exc)) if isinstance(exc, ValueError) else None
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_domain_policy',
            status='error',
            title='Report Domain Policy Rejected',
            message=(message or 'Policy save failed. Review authorization or consult the server diagnostics.')
            + ' No policy change was saved.',
            metadata={'outcome': 'save_rejected', 'stage': stage, 'feedback_delivery': 'toast'},
            queue_feedback=True,
        )
    else:
        queue_operational_feedback(feedback)
    return make_response(
        redirect(url_for('reports.storage', workspace='overview'), code=303),
        303,
        {'Cache-Control': 'no-store, max-age=0'},
    )


@permission_required('reports.manage_storage')
@limiter.limit('5 per minute', methods=['POST'])
def apply_database_storage_recovery() -> ResponseReturnValue:
    """Verify and save a managed Local destination using the existing worker."""
    job_id = None
    stage = 'authorization'
    try:
        if storage_configuration_available():
            session.pop('report_storage_configuration_failure', None)
        actor_id, job_id = submit_report_local_configuration(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
            has_files=bool(request.files),
        )
    except (ReportStorageSubmissionError, SQLAlchemyError) as failure:
        if isinstance(failure, ReportStorageSubmissionError):
            stage, exc = failure.stage, failure.error
        else:
            exc = failure
        message = _configuration_submit_failure(stage, exc)
        session['report_storage_configuration_failure'] = message
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_transition',
            status='error',
            title='Report Storage Configuration Not Queued',
            message=message,
            metadata={'outcome': 'configuration_rejected', 'feedback_delivery': 'activity_center'},
            queue_feedback=False,
        )
    else:
        record_operational_activity(
            user_id=actor_id,
            event_type='report_storage_transition',
            status='info',
            title='Report Storage Apply Queued',
            message='The worker will verify and select the managed Local destination.',
            metadata={'job_execution_id': job_id, 'feedback_delivery': 'activity_center'},
            queue_feedback=False,
        )
    return make_response(
        redirect(
            url_for(
                'reports.storage',
                workspace='overview',
                configure_backend='local',
                open_configuration='1',
                configuration_job=job_id,
                configuration_failed='1' if job_id is None else None,
            ),
            code=303,
        ),
        303,
        {'Cache-Control': 'no-store, max-age=0'},
    )


@permission_required('reports.manage_storage')
@limiter.limit('5 per minute', methods=['POST'])
def reconnect_historical_report(report_id: int) -> ResponseReturnValue:
    """Request exact original readback; never accept endpoint or object key from the browser."""

    destination = url_for('reports.generated_report_detail', report_id=report_id)
    try:
        actor_id, job_id = submit_historical_report_reconnect(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
            report_id=report_id,
        )
    except Exception as exc:
        logger.warning('REPORT_HISTORICAL_RECONNECT=FAIL error=%s', type(exc).__name__)
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='report_storage_transition',
            status='error',
            title='Historical Recovery Not Queued',
            message='Review the original destination, read-only credentials and storage policy before retrying.',
            action_url=destination,
            action_label='View report',
            metadata={'report_id': report_id},
            queue_feedback=True,
        )
    else:
        destination = url_for('reports.generated_report_detail', report_id=report_id, historical_job=job_id)
        record_operational_activity(
            user_id=actor_id,
            event_type='report_storage_transition',
            status='info',
            title='Historical Recovery Queued',
            message='The maintenance worker will verify the original object before reconnecting access.',
            action_url=destination,
            action_label='View report',
            metadata={'report_id': report_id, 'job_execution_id': job_id},
            queue_feedback=False,
        )
    return make_response(redirect(destination, code=303), 303, {'Cache-Control': 'no-store, max-age=0'})
