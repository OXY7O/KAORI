from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_fresh

from app.access.rbac.decorators import permission_required
from app.artifact_storage.ca_upload import submitted_storage_ca
from app.artifact_storage.runtime_lock import (
    StorageJobDispatchDeferred,
    storage_configuration_available,
)
from app.extensions.limiter import limiter
from app.models.job import JobExecution
from app.platform_operations.data_lifecycle.presentation import build_workspace_context
from app.platform_operations.data_lifecycle.retention.domains import DOMAIN_FACTORIES
from app.platform_operations.data_lifecycle.service import (
    ArchiveStorageSubmissionError,
    dispatch_archive_candidate_configuration,
    lifecycle_archive_download,
    queue_lifecycle_execution,
    save_archive_storage_configuration,
    submit_archive_candidate_verification,
    submit_archive_local_configuration,
    update_lifecycle_policy,
    verify_lifecycle_archive,
)
from app.platform_operations.data_lifecycle.storage_candidate import (
    archive_configuration_projection,
    get_archive_configuration_job,
    load_archive_candidate_presentation,
)
from app.platform_operations.jobs.constants import ACTIVE_JOB_STATUSES
from app.platform_operations.jobs.dispatcher import JobWorkerUnavailable
from app.platform_operations.jobs.service import JobQuotaExceeded
from app.platform_operations.notifications.service import record_operational_activity

bp = Blueprint('data_lifecycle', __name__)


def _int(name: str, default: int) -> int:
    try:
        return int(request.values.get(name, default))
    except (TypeError, ValueError):
        return default


def _domain() -> str:
    value = str(request.values.get('domain') or 'operational_activity').strip().lower().replace('-', '_')
    return value if value in DOMAIN_FACTORIES else 'operational_activity'


def _mutation_domain() -> str:
    """Reject missing/unsupported POST domains; never mutate the GET fallback domain."""
    value = str(request.form.get('domain') or '').strip().lower().replace('-', '_')
    if value not in DOMAIN_FACTORIES:
        abort(400, description='A registered Data Lifecycle domain is required.')
    if value == 'audit_event' and not (current_user.is_super_admin and current_user.auth_source == 'database'):
        abort(403, description='AuditEvent source governance access is not admitted.')
    return value


def _context(*, feedback: dict | None = None, preview: bool = False) -> dict:
    return build_workspace_context(
        selected_domain=_domain(),
        active_tab=str(request.values.get('tab') or 'policies'),
        include_preview=preview or request.values.get('preview') == '1',
        archive_page=_int('archive_page', 1),
        archive_per_page=_int('archive_per_page', 5),
        archive_status=str(request.values.get('archive_status') or 'all'),
        archive_trigger=str(request.values.get('archive_trigger') or 'all'),
        archive_mode=str(request.values.get('archive_mode') or 'all'),
        archive_storage=str(request.values.get('archive_storage') or 'all'),
        archive_search=str(request.values.get('archive_search') or ''),
        archive_domain=str(request.values.get('archive_domain') or 'all'),
        feedback=feedback,
    )


@bp.get('/')
@permission_required('platform_operations.view_data_lifecycle')
def index() -> ResponseReturnValue:
    context = _context()
    # Storage is a complete workspace, not a policy/history fragment. Resolve
    # its permission-scoped metadata before handling those fragment targets.
    if context.get('active_tab') == 'storage':
        if current_user.has_permission('platform_operations.manage_data_lifecycle'):
            context['database_candidate'] = load_archive_candidate_presentation()
            context['candidate_editable'] = (
                login_fresh() or storage_configuration_available()
            ) and not current_user.is_external
            context['candidate_explicit_tls'] = storage_configuration_available()
            if context['candidate_explicit_tls']:
                context.update(archive_configuration_projection())
                if request.args.get('configuration_job'):
                    job = _get_archive_configuration_job(request.args.get('configuration_job', type=int))
                    if job is None:
                        return redirect(url_for('platform_operations.data_lifecycle.index', tab='storage'), code=303)
                    if job.status in ACTIVE_JOB_STATUSES:
                        context['configuration_job'] = job
                    else:
                        context['configuration_result'] = _archive_configuration_result(job)
                if request.args.get('configuration_failed') == '1':
                    context['configuration_failure_message'] = session.pop(
                        'archive_storage_configuration_failure', None
                    )
        return make_response(
            render_template('platform_operations/data_lifecycle/index.html', lifecycle=context),
            200,
            {'Cache-Control': 'no-store, max-age=0'},
        )
    if request.headers.get('HX-Request') == 'true':
        target = request.headers.get('HX-Target')
        if target == 'data-lifecycle-history':
            return render_template('platform_operations/data_lifecycle/partials/_history.html', lifecycle=context)
        if target == 'data-lifecycle-domain-workspace':
            return render_template(
                'platform_operations/data_lifecycle/partials/_domain_workspace.html', lifecycle=context
            )
    return render_template('platform_operations/data_lifecycle/index.html', lifecycle=context)


@bp.get('/preview')
@permission_required('platform_operations.view_data_lifecycle')
def preview() -> ResponseReturnValue:
    context = _context(preview=True)
    if request.headers.get('HX-Request') == 'true':
        return render_template(
            'platform_operations/data_lifecycle/partials/_domain_workspace.html',
            lifecycle=context,
        )
    return render_template('platform_operations/data_lifecycle/index.html', lifecycle=context)


@bp.post('/policy')
@permission_required('platform_operations.manage_data_lifecycle')
def save_policy() -> ResponseReturnValue:
    feedback = update_lifecycle_policy(
        domain_name=_mutation_domain(),
        values=request.form,
        user_id=current_user.id,
    )
    # Refresh hero metrics, domain cards and selected policy from one committed state.
    # HTMX selects only #data-lifecycle-page; regular POST renders a full page.
    return render_template('platform_operations/data_lifecycle/index.html', lifecycle=_context(feedback=feedback))


@bp.post('/run')
@permission_required('platform_operations.manage_data_lifecycle')
def run() -> ResponseReturnValue:
    feedback = queue_lifecycle_execution(
        domain_name=_mutation_domain(),
        mode=str(request.form.get('mode') or 'archive_only'),
        user_id=current_user.id,
    )
    context = _context(feedback=feedback)
    if request.headers.get('HX-Request') == 'true':
        return render_template(
            'platform_operations/data_lifecycle/partials/_domain_workspace.html',
            lifecycle=context,
        )
    return render_template('platform_operations/data_lifecycle/index.html', lifecycle=context)


@bp.post('/archives/<archive_id>/verify')
@permission_required('platform_operations.manage_data_lifecycle')
def verify(archive_id: str) -> ResponseReturnValue:
    try:
        feedback = verify_lifecycle_archive(archive_id=archive_id, user_id=current_user.id)
    except PermissionError:
        abort(403, description='AuditEvent source verification access is not admitted.')
    context = _context(feedback=feedback)
    context['active_tab'] = 'history'
    if request.headers.get('HX-Request') == 'true':
        return render_template('platform_operations/data_lifecycle/partials/_history.html', lifecycle=context)
    return render_template('platform_operations/data_lifecycle/index.html', lifecycle=context)


@bp.get('/archives/<archive_id>/download')
@permission_required('platform_operations.export_data_lifecycle')
def download(archive_id: str) -> ResponseReturnValue:
    try:
        _artifact, path = lifecycle_archive_download(archive_id, kind=request.args.get('kind', 'data'))
    except PermissionError:
        abort(403, description='Source-specific archive export has not been admitted.')
    return send_file(path, as_attachment=True, download_name=path.name)


def _get_archive_configuration_job(
    job_id: int | None,
) -> JobExecution | None:
    return get_archive_configuration_job(
        job_id,
        actor_id=int(current_user.id),
    )


def _archive_configuration_result(job: JobExecution) -> dict[str, str]:
    from app.artifact_storage.configuration import configuration_failure_message

    if job.status == 'succeeded' and (job.result_summary_json or {}).get('outcome') == 'committed':
        return {
            'state': 'success',
            'title': 'Archive Storage Saved',
            'message': 'The storage configuration was saved and verified.',
            'icon': 'circle-check',
            'tone': 'normal',
        }
    return {
        'state': 'failed',
        'title': 'Archive Storage Configuration Failed',
        'message': configuration_failure_message(job.error_code),
        'icon': 'circle-x',
        'tone': 'critical',
    }


@bp.get('/storage/configuration-status')
@permission_required('platform_operations.manage_data_lifecycle')
def storage_configuration_status() -> ResponseReturnValue:
    job = (
        _get_archive_configuration_job(request.args.get('job_id', type=int))
        if storage_configuration_available()
        else None
    )
    if job is None:
        response = make_response('', 200)
        response.headers['HX-Redirect'] = url_for('platform_operations.data_lifecycle.index', tab='storage')
    elif job.status not in ACTIVE_JOB_STATUSES:
        backend = 's3' if (job.payload_json or {}).get('backend') == 's3' else 'local'
        response = make_response('', 200)
        response.headers['HX-Redirect'] = url_for(
            'platform_operations.data_lifecycle.index',
            tab='storage',
            configure_backend=backend,
            open_configuration='1',
            configuration_job=job.id,
        )
    else:
        response = make_response(
            render_template(
                'reports/storage/_configuration_status.html',
                configuration_job=job,
                configuration_status_url=url_for(
                    'platform_operations.data_lifecycle.storage_configuration_status', job_id=job.id
                ),
            )
        )
    response.headers['Cache-Control'] = 'no-store, max-age=0'
    return response


def _archive_submit_failure(stage: str, error: Exception) -> str:
    current_app.logger.warning('ARCHIVE_STORAGE_SUBMIT=FAIL stage=%s error=%s', stage, type(error).__name__)
    if isinstance(error, JobWorkerUnavailable):
        return 'Archive storage worker is unavailable or has not loaded the configuration task. Restart the maintenance worker and retry.'
    if isinstance(error, JobQuotaExceeded):
        return 'The active job limit has been reached. Retry when an active job finishes.'
    if isinstance(error, StorageJobDispatchDeferred):
        return 'Storage is busy. Retry after the current storage operation finishes.'
    return {
        'authorization': 'Your session cannot authorize this storage change.',
        'input': 'The submitted storage settings are invalid. Check the fields and retry.',
        'selection': 'The storage configuration changed. Refresh and retry.',
        'local_destination': 'Choose a writable Archive folder inside KAORI artifact-storage.',
        'audit': 'The configuration request could not be recorded in PostgreSQL.',
        'dispatch': 'The configuration job could not be queued. Check the maintenance worker and job dispatcher.',
    }.get(stage, 'The configuration request could not be completed.')


@bp.post('/storage/local')
@permission_required('platform_operations.manage_data_lifecycle')
@limiter.limit('5 per minute', methods=['POST'])
def apply_local_storage() -> ResponseReturnValue:
    job_id = None
    stage = 'authorization'
    session.pop('archive_storage_configuration_failure', None)
    try:
        actor_id, job_id = submit_archive_local_configuration(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
            has_files=bool(request.files),
        )
    except Exception as exc:
        if isinstance(exc, ArchiveStorageSubmissionError):
            stage, exc = exc.stage, exc.error
        message = _archive_submit_failure(stage, exc)
        session['archive_storage_configuration_failure'] = message
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='archive_storage_transition',
            status='error',
            title='Archive Storage Configuration Not Queued',
            message=message,
            metadata={'outcome': 'configuration_rejected', 'stage': stage, 'feedback_delivery': 'activity_center'},
            queue_feedback=False,
        )
    else:
        record_operational_activity(
            user_id=actor_id,
            event_type='archive_storage_transition',
            status='info',
            title='Archive Local Apply Queued',
            message='The maintenance worker will verify and select the managed Local destination.',
            metadata={'job_execution_id': job_id, 'feedback_delivery': 'activity_center'},
            queue_feedback=False,
        )
    return make_response(
        redirect(
            url_for(
                'platform_operations.data_lifecycle.index',
                tab='storage',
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


@bp.post('/storage/database-candidate')
@permission_required('platform_operations.manage_data_lifecycle')
@limiter.limit('5 per minute', methods=['POST'])
def save_storage_candidate() -> ResponseReturnValue:
    job_id = None
    failure = False
    session.pop('archive_storage_configuration_failure', None)
    partial_feedback = (
        request.headers.get('HX-Request') == 'true'
        and request.headers.get('HX-Target') == 'archive-database-candidate-title-feedback'
        and storage_configuration_available()
        and request.form.get('configure_and_verify') == 'true'
        and request.form.get('activate_storage') == 'true'
    )
    stage = 'authorization'
    try:
        (actor_id, generation, revision, combined, activate, epoch) = save_archive_storage_configuration(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
            has_files=bool(request.files),
            load_uploaded_ca=submitted_storage_ca,
        )
    except Exception as exc:
        if isinstance(exc, ArchiveStorageSubmissionError):
            stage, exc = exc.stage, exc.error
        current_app.logger.warning('ARCHIVE_STORAGE_SAVE=FAIL stage=%s error=%s', stage, type(exc).__name__)
        messages = {
            'Independent storage outbound authority is unavailable.': (
                'Storage outbound policy is missing or unreadable. Ask the deployment administrator to mount '
                'the approved origins policy at /run/kaori/storage-egress.'
            ),
            'Storage endpoint is outside approved outbound origins.': 'The endpoint is outside approved outbound origins.',
            'Storage outbound trust material differs.': 'Review approved endpoint CA custody.',
            'Upload the approved CA certificate for this destination.': 'Upload the approved CA certificate for this destination.',
            'Uploaded CA certificate differs from approved endpoint trust.': 'The uploaded CA does not match independently approved trust.',
            'Storage TLS trust mode differs from approved endpoint trust.': 'Select the TLS mode matching approved endpoint trust.',
            'Invalid storage CA file.': 'Choose one bounded public PEM certificate file.',
            'Storage CA bundle must contain only PEM certificates.': 'Upload public PEM certificates only.',
            'Your current password was not accepted.': 'Your current password was not accepted.',
            'Invalid storage configuration.': 'Invalid storage configuration.',
            'Archive storage authority changed. Refresh and retry.': 'Archive storage authority changed. Refresh and retry.',
        }
        message = messages.get(str(exc)) if isinstance(exc, ValueError) else None
        message = (message or _archive_submit_failure(stage, exc)) + ' No new revision was saved.'
        failure = True
        session['archive_storage_configuration_failure'] = message
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='archive_storage_database_candidate',
            status='error',
            title='Archive Storage Configuration Rejected',
            message=message,
            metadata={'outcome': 'save_rejected', 'stage': stage, 'feedback_delivery': 'activity_center'},
            queue_feedback=False,
        )
        if partial_feedback and stage != 'audit':
            session.pop('archive_storage_configuration_failure', None)
            return make_response(
                render_template(
                    'reports/storage/_configuration_rejection.html',
                    configuration_failure_message=message,
                ),
                200,
                {'Cache-Control': 'no-store, max-age=0'},
            )
    else:
        if combined:
            try:
                job, created = dispatch_archive_candidate_configuration(
                    actor_id=actor_id,
                    generation=generation,
                    revision=revision,
                    activate=activate,
                    epoch=epoch,
                )
            except Exception as exc:
                if isinstance(exc, ArchiveStorageSubmissionError):
                    exc = exc.error
                message = (
                    _archive_submit_failure('dispatch', exc) + ' Configuration is saved; active storage is unchanged.'
                )
                failure = True
                session['archive_storage_configuration_failure'] = message
                record_operational_activity(
                    user_id=actor_id,
                    event_type='archive_storage_database_candidate',
                    status='error',
                    title='Archive Candidate Saved; Verification Not Queued',
                    message=message,
                    metadata={
                        'revision': revision,
                        'outcome': 'dispatch_failed',
                        'feedback_delivery': 'activity_center',
                    },
                    queue_feedback=False,
                )
            else:
                if activate:
                    job_id = job.id
                record_operational_activity(
                    user_id=actor_id,
                    event_type='archive_storage_database_candidate',
                    status='info',
                    title=('Archive Storage Apply Queued' if activate else 'Archive Storage Verification Queued')
                    if created
                    else 'Archive Storage Operation Already Active',
                    message=(
                        'The worker verifies and applies the saved configuration.'
                        if activate
                        else 'The worker verifies the saved revision. Active storage is unchanged.'
                    ),
                    metadata={
                        'revision': revision,
                        'outcome': 'queued' if created else 'reused',
                        'job_execution_id': job.id if job else None,
                        'feedback_delivery': 'activity_center',
                    },
                    queue_feedback=False,
                )
    destination = url_for(
        'platform_operations.data_lifecycle.index',
        tab='storage',
        configure_backend='s3',
        open_configuration='1',
        configuration_job=job_id,
        configuration_failed='1' if failure else None,
    )
    if partial_feedback:
        # Reload committed authority only after save/dispatch; do not replace unsaved fields on rejection.
        return make_response('', 200, {'HX-Redirect': destination, 'Cache-Control': 'no-store, max-age=0'})
    return make_response(redirect(destination, code=303), 303, {'Cache-Control': 'no-store, max-age=0'})


@bp.post('/storage/database-candidate/verify')
@permission_required('platform_operations.manage_data_lifecycle')
@limiter.limit('5 per minute', methods=['POST'])
def verify_storage_candidate() -> ResponseReturnValue:
    try:
        actor_id, revision, job, created = submit_archive_candidate_verification(
            actor_id=int(current_user.id),
            session_identifier=session.get('_user_id'),
            fresh=login_fresh(),
            values=request.form,
        )
    except Exception:
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='archive_storage_database_candidate',
            status='error',
            title='Archive Storage Verification Rejected',
            message='Verification could not be requested. Review configuration and authorization before retrying.',
            metadata={'outcome': 'verification_rejected', 'feedback_delivery': 'activity_center'},
            queue_feedback=False,
        )
    else:
        record_operational_activity(
            user_id=actor_id,
            event_type='archive_storage_database_candidate',
            status='info',
            title='Archive Storage Verification Queued' if created else 'Archive Storage Verification Already Active',
            message='The worker owns verification of the saved revision. Active storage is unchanged.',
            metadata={
                'revision': revision,
                'outcome': 'queued' if created else 'reused',
                'job_execution_id': job.id if job else None,
                'feedback_delivery': 'activity_center',
            },
            queue_feedback=False,
        )
    return make_response(
        redirect(
            url_for(
                'platform_operations.data_lifecycle.index',
                tab='storage',
                configure_backend='s3',
                open_configuration='1',
            ),
            code=303,
        ),
        303,
        {'Cache-Control': 'no-store, max-age=0'},
    )
