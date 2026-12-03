from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from flask import (
    Blueprint, abort, current_app, make_response, redirect, render_template, request, send_file, session, url_for,
)
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_fresh
from flask_wtf.csrf import validate_csrf

from app.access.authentication.mfa.service import require_personal_factor_assurance
from app.access.authentication.session import parse_authenticated_user_identifier
from app.access.rbac.decorators import permission_required
from app.artifact_storage.ca_upload import submitted_storage_ca
from app.artifact_storage.database_cutover import stage_candidate_target
from app.artifact_storage.local_profile import validate_managed_local_directory
from app.artifact_storage.runtime_lock import development_report_storage, runtime_status_selection
from app.artifact_storage.legacy_adoption import legacy_adoption_values
from app.extensions.db import db
from app.extensions.limiter import limiter
from app.models.job import JobExecution
from app.models.storage_runtime import StorageLocalProfile
from app.models.user import User
from app.platform_operations.data_lifecycle.storage_candidate import (
    candidate_presentation,
    require_candidate_target,
    save_candidate,
)
from app.platform_operations.data_lifecycle.retention.tasks import apply_archive_storage_task, verify_archive_storage_candidate_task
from app.platform_operations.jobs.dispatcher import JobDispatchOptions, enqueue_canonical_job
from app.platform_operations.notifications.feedback import queue_operational_feedback
from app.platform_operations.notifications.service import stage_operational_activity, record_operational_activity

from app.platform_operations.data_lifecycle.presentation import build_workspace_context
from app.platform_operations.data_lifecycle.retention.domains import DOMAIN_FACTORIES
from app.platform_operations.data_lifecycle.service import (
    lifecycle_archive_download,
    queue_lifecycle_execution,
    update_lifecycle_policy,
    verify_lifecycle_archive,
)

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
            try:
                context['database_candidate'] = candidate_presentation()
            except Exception:
                db.session.rollback()
                current_app.logger.warning('Archive S3 candidate metadata is unavailable.')
                context['database_candidate'] = None
            context['candidate_editable'] = (login_fresh() or development_report_storage()) and not current_user.is_external
            context['candidate_explicit_tls'] = development_report_storage()
            if context['candidate_explicit_tls']:
                local_profile = db.session.get(StorageLocalProfile, 'archive')
                context['archive_managed_local_root'] = (local_profile.root_dir if local_profile else
                                                         str(Path(current_app.instance_path) / 'artifact-storage' / 'archive'))
                selection = runtime_status_selection('archive')
                context['archive_apply_epoch'] = selection.epoch if selection and selection.source != 'fenced' else None
                context['archive_apply_pending'] = db.session.query(JobExecution.id).filter(
                    JobExecution.job_type == 'data_lifecycle', JobExecution.operation == 'apply_archive_storage',
                    JobExecution.status.in_(('queued', 'running', 'retrying', 'cancel_requested')),
                ).first() is not None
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


def _storage_candidate_actor(*, simple_development_storage: bool = False) -> User:
    """Retain strict proof except the explicitly admitted DEV candidate flow."""
    validate_csrf(request.form.get('csrf_token'))
    presented_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
    actor = db.session.get(User, int(current_user.id), with_for_update=True, populate_existing=True)
    if (
        (not login_fresh() and not development_report_storage())
        or actor is None or not actor.is_active or actor.is_external
        or actor.id != presented_id or actor.auth_session_version != generation
        or not actor.has_permission('platform_operations.manage_data_lifecycle')
    ):
        raise ValueError('Unqualified actor.')
    if not (simple_development_storage and development_report_storage()):
        require_personal_factor_assurance(actor, request.form['current_password'], now=datetime.now(UTC), strict_primary=True)
    return actor


def _enqueue_storage_candidate_verification(revision: str, actor_id: int) -> tuple[JobExecution, bool]:
    """Dispatch the canonical verification for save-and-verify and explicit retry."""
    return enqueue_canonical_job(
        task=verify_archive_storage_candidate_task,
        task_kwargs={'revision': revision},
        job_type='data_lifecycle', operation='verify_storage_candidate',
        queue_name=str(current_app.config.get('RETENTION_CELERY_QUEUE', 'maintenance')),
        workload_class='maintenance', requested_by_user_id=actor_id,
        resource_group='archive-storage:s3-candidate',
        scope_type='archive_storage_candidate', scope_key='s3',
        parameters={'revision': revision}, payload={'revision': revision},
        max_attempts=1,
        dispatch_options=JobDispatchOptions(
            soft_time_limit_seconds=90, hard_time_limit_seconds=120, require_registered_worker=True,
        ),
    )


def _archive_cutover_epoch() -> int:
    selection = runtime_status_selection('archive')
    epoch = int(request.form['epoch'])
    if selection is None or selection.source == 'fenced' or selection.epoch != epoch:
        raise ValueError('Archive storage authority changed. Refresh and retry.')
    if request.form.get('historical_ack') != 'true':
        raise ValueError('Confirm the DEV historical cutoff before applying.')
    return epoch


def _enqueue_archive_cutover(*, actor_id: int, auth_generation: int, epoch: int,
                             backend: str, revision: str | None, local_path: str | None = None) -> tuple[JobExecution, bool]:
    payload = {'backend': backend, 'revision': revision, 'epoch': epoch,
               'auth_generation': auth_generation, 'historical_ack': True, 'local_path': local_path}
    return enqueue_canonical_job(
        task=apply_archive_storage_task, task_kwargs={},
        job_type='data_lifecycle', operation='apply_archive_storage',
        queue_name=str(current_app.config.get('RETENTION_CELERY_QUEUE', 'maintenance')),
        workload_class='maintenance', requested_by_user_id=actor_id,
        resource_group='archive-storage:s3-candidate', scope_type='archive_storage_candidate', scope_key='apply',
        parameters=payload, payload=payload, max_attempts=1,
        dispatch_options=JobDispatchOptions(
            soft_time_limit_seconds=240, hard_time_limit_seconds=300, require_registered_worker=True,
        ),
    )


@bp.post('/storage/development-local')
@permission_required('platform_operations.manage_data_lifecycle')
@limiter.limit('5 per minute', methods=['POST'])
def apply_local_storage() -> ResponseReturnValue:
    try:
        if not development_report_storage():
            raise ValueError('DEV storage apply is required.')
        fields = {'csrf_token', 'epoch', 'historical_ack', 'local_path'}
        if set(request.form) != fields or request.files or any(
            len(request.form.getlist(key)) != 1 for key in fields
        ):
            raise ValueError('Confirm the DEV historical cutoff before applying.')
        actor = _storage_candidate_actor(simple_development_storage=True)
        epoch = _archive_cutover_epoch()
        local_path = str(validate_managed_local_directory(request.form['local_path'].strip(), domain='archive'))
        actor_id, generation = actor.id, actor.auth_session_version
        db.session.commit()
        _enqueue_archive_cutover(actor_id=actor_id, auth_generation=generation,
                                 epoch=epoch, backend='local', revision=None, local_path=local_path)
    except Exception as exc:
        db.session.rollback()
        current_app.logger.warning('ARCHIVE_LOCAL_APPLY=FAIL error=%s', type(exc).__name__)
        record_operational_activity(
            user_id=int(current_user.id), event_type='archive_storage_transition', status='error',
            title='Archive Storage Apply Rejected',
            message='Use a dedicated directory inside KAORI artifact-storage, confirm the cutoff and retry when jobs are idle.',
            metadata={'feedback_delivery': 'toast'}, queue_feedback=True,
        )
    else:
        record_operational_activity(
            user_id=actor_id, event_type='archive_storage_transition', status='info',
            title='Archive Local Apply Queued',
            message='The maintenance worker will verify and select the managed Local destination.',
            metadata={'feedback_delivery': 'toast'}, queue_feedback=True,
        )
    return make_response(redirect(url_for('platform_operations.data_lifecycle.index', tab='storage',
                                          configure_backend='local', open_configuration='1'), code=303),
                         303, {'Cache-Control': 'no-store, max-age=0'})


@bp.post('/storage/database-candidate')
@permission_required('platform_operations.manage_data_lifecycle')
@limiter.limit('5 per minute', methods=['POST'])
def save_storage_candidate() -> ResponseReturnValue:
    stage = 'authorization'
    try:
        explicit_tls = development_report_storage()
        combined = explicit_tls and request.form.get('configure_and_verify') == 'true'
        actor = _storage_candidate_actor(simple_development_storage=combined)
        fields = {
            'csrf_token', 'revision', 'endpoint_url', 'bucket', 'region',
            'prefix', 'force_path_style', 'access_key_id', 'secret_access_key',
        }
        stage = 'input'
        if explicit_tls:
            fields.add('trust_mode')
        activate = combined and request.form.get('activate_storage') == 'true'
        if combined:
            fields.add('configure_and_verify')
            if activate:
                fields.update({'activate_storage', 'epoch', 'historical_ack'})
        else:
            fields.add('current_password')
        adoption_fields = {'csrf_token', 'current_password', 'revision', 'adopt_existing'}
        submitted = set(request.form)
        if submitted not in (fields, adoption_fields) or any(
            len(request.form.getlist(key)) != 1 for key in submitted
        ):
            raise ValueError('Invalid candidate input.')
        adopting = submitted == adoption_fields
        if combined and adopting:
            raise ValueError('Invalid candidate input.')
        if activate:
            epoch = _archive_cutover_epoch()
        else:
            epoch = None
        if request.files and (adopting or not explicit_tls):
            raise ValueError('Unexpected storage CA file.')
        if adopting:
            if request.form['adopt_existing'] != 'true' or request.form['revision'] != '':
                raise ValueError('Legacy adoption requires an empty candidate.')
            revision = save_candidate(legacy_adoption_values('archive'))
        else:
            uploaded_ca = submitted_storage_ca() if explicit_tls else None
            revision = save_candidate(request.form)
            if explicit_tls:
                stage = 'candidate_target'
                db.session.flush()
                stage_candidate_target(
                    'archive', revision, trust_mode=request.form['trust_mode'],
                    uploaded_ca=uploaded_ca, require_custom_ca_file=True,
                )
        actor_id, generation = actor.id, actor.auth_session_version
        stage = 'audit'
        feedback = stage_operational_activity(
            user_id=actor.id, event_type='archive_storage_database_candidate', status='info',
            title='Archive S3 Configuration Adopted' if adopting else 'Archive S3 candidate saved',
            message='Independent encrypted candidate saved; active Archive storage is unchanged.',
            metadata={'revision': revision, 'outcome': 'legacy_adopted' if adopting else 'saved', 'feedback_delivery': 'toast'},
        )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        current_app.logger.warning('ARCHIVE_STORAGE_SAVE=FAIL stage=%s error=%s', stage, type(exc).__name__)
        messages = {
            'Independent storage outbound authority is unavailable.': 'Configure independent storage outbound authority first.',
            'Storage endpoint is outside approved outbound origins.': 'The endpoint is outside approved outbound origins.',
            'Storage outbound trust material differs.': 'Review approved endpoint CA custody.',
            'Upload the approved CA certificate for this destination.': 'Upload the approved CA certificate for this destination.',
            'Uploaded CA certificate differs from approved endpoint trust.': 'The uploaded CA does not match independently approved trust.',
            'Storage TLS trust mode differs from approved endpoint trust.': 'Select the TLS mode matching approved endpoint trust.',
            'Invalid storage CA file.': 'Choose one bounded public PEM certificate file.',
            'Storage CA bundle must contain only PEM certificates.': 'Upload public PEM certificates only.',
            'Your current password was not accepted.': 'Your current password was not accepted.',
            'Confirm the DEV historical cutoff before applying.': 'Confirm the DEV historical cutoff before applying.',
            'Archive storage authority changed. Refresh and retry.': 'Archive storage authority changed. Refresh and retry.',
        }
        message = messages.get(str(exc)) if isinstance(exc, ValueError) else None
        record_operational_activity(
            user_id=int(current_user.id), event_type='archive_storage_database_candidate', status='error',
            title='Archive Storage Configuration Rejected',
            message=(message or 'Configuration or authorization was rejected.') + ' No new revision was saved.',
            metadata={'outcome': 'save_rejected', 'stage': stage, 'feedback_delivery': 'toast'}, queue_feedback=True,
        )
    else:
        queue_operational_feedback(feedback)
        if combined:
            try:
                if activate and epoch is not None:
                    job, created = _enqueue_archive_cutover(actor_id=actor_id, auth_generation=generation,
                                                            epoch=epoch, backend='s3', revision=revision)
                else:
                    job, created = _enqueue_storage_candidate_verification(revision, actor_id)
            except Exception as exc:
                db.session.rollback()
                current_app.logger.warning('ARCHIVE_STORAGE_VERIFY_DISPATCH=FAIL error=%s', type(exc).__name__)
                record_operational_activity(
                    user_id=actor_id, event_type='archive_storage_database_candidate', status='error',
                    title='Archive Candidate Saved; Verification Not Queued',
                    message='Configuration is saved. Retry verification of this exact revision. Active storage is unchanged.',
                    metadata={'revision': revision, 'outcome': 'dispatch_failed', 'feedback_delivery': 'toast'},
                    queue_feedback=True,
                )
            else:
                record_operational_activity(
                    user_id=actor_id, event_type='archive_storage_database_candidate', status='info',
                    title=('Archive Storage Apply Queued' if activate else 'Archive Storage Verification Queued')
                          if created else 'Archive Storage Operation Already Active',
                    message=('The worker verifies and applies the saved revision with explicit cutoff.' if activate
                             else 'The worker verifies the saved revision. Active storage is unchanged.'),
                    metadata={'revision': revision, 'outcome': 'queued' if created else 'reused',
                              'job_execution_id': job.id if job else None, 'feedback_delivery': 'toast'},
                    queue_feedback=True,
                )
    return make_response(redirect(url_for('platform_operations.data_lifecycle.index', tab='storage', configure_backend='s3', open_configuration='1'), code=303),
                         303, {'Cache-Control': 'no-store, max-age=0'})


@bp.post('/storage/database-candidate/verify')
@permission_required('platform_operations.manage_data_lifecycle')
@limiter.limit('5 per minute', methods=['POST'])
def verify_storage_candidate() -> ResponseReturnValue:
    try:
        simple_retry = development_report_storage() and request.form.get('simple_configuration') == 'true'
        actor = _storage_candidate_actor(simple_development_storage=simple_retry)
        fields = {'csrf_token', 'revision'}
        fields.add('simple_configuration' if simple_retry else 'current_password')
        if set(request.form) != fields or any(len(request.form.getlist(key)) != 1 for key in fields):
            raise ValueError('Invalid verification input.')
        revision = request.form['revision']
        target_bound = stage_candidate_target('archive', revision)
        require_candidate_target(revision)
        actor_id = actor.id
        stage_operational_activity(
            user_id=actor_id, event_type='archive_storage_database_candidate', status='info',
            title='Archive S3 candidate verification requested',
            message='Synthetic checksum verification requested; retention and historical artifacts are unchanged.',
            metadata={'revision': revision, 'outcome': 'verification_requested',
                      'target_authority_committed': target_bound},
        )
        db.session.commit()
        job, created = _enqueue_storage_candidate_verification(revision, actor_id)
    except Exception:
        db.session.rollback()
        record_operational_activity(
            user_id=int(current_user.id), event_type='archive_storage_database_candidate', status='error',
            title='Archive Storage Verification Rejected',
            message='Verification could not be requested. Review configuration and authorization before retrying.',
            metadata={'outcome': 'verification_rejected', 'feedback_delivery': 'toast'}, queue_feedback=True,
        )
    else:
        record_operational_activity(
            user_id=actor_id, event_type='archive_storage_database_candidate', status='info',
            title='Archive Storage Verification Queued' if created else 'Archive Storage Verification Already Active',
            message='The worker owns verification of the saved revision. Active storage is unchanged.',
            metadata={'revision': revision, 'outcome': 'queued' if created else 'reused',
                      'job_execution_id': job.id if job else None, 'feedback_delivery': 'toast'},
            queue_feedback=True,
        )
    return make_response(redirect(url_for('platform_operations.data_lifecycle.index', tab='storage', configure_backend='s3', open_configuration='1'), code=303),
                         303, {'Cache-Control': 'no-store, max-age=0'})
