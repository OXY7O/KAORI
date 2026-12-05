import logging
from urllib.parse import parse_qsl, urlencode, urlsplit

from flask import (
    abort,
    redirect,
    request,
    send_file,
    url_for,
)
from flask.typing import ResponseReturnValue
from flask_login import current_user

from app.access.authentication.session import safe_next_url
from app.access.rbac.decorators import permission_required
from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.platform_operations.notifications.service import queue_transient_feedback, record_operational_activity
from app.reports.export.artifacts import get_report_artifact_format
from app.reports.export.service import get_download_file_path
from app.reports.jobs.service import ReportJobEnqueueError, enqueue_report_generation
from app.reports.repository import get_report, mark_report_queue_failure
from app.reports.revisions import ReportRevisionError, prepare_publication_revision

logger = logging.getLogger(__name__)


def _generated_registry_return_url(value: object) -> str:
    registry_path = url_for('reports.generated_reports')
    candidate = safe_next_url(value)
    if candidate is None:
        return registry_path
    parsed = urlsplit(candidate)
    if parsed.path != registry_path or parsed.fragment:
        return registry_path
    query = urlencode(parse_qsl(parsed.query, keep_blank_values=True))
    return f'{registry_path}?{query}' if query else registry_path


def _generated_detail_url(report_id: int, registry_return_url: str) -> str:
    return url_for(
        'reports.generated_report_detail',
        report_id=report_id,
        next=registry_return_url,
    )


@permission_required('reports.generate')
def generate_report_output(report_id: int) -> ResponseReturnValue:
    report = get_report(report_id)
    if report is None:
        abort(404)

    registry_return_url = _generated_registry_return_url(request.form.get('next'))
    detail_url = _generated_detail_url(report_id, registry_return_url)
    artifact_format = get_report_artifact_format(report.output_format)
    if getattr(report, 'storage_disconnect', None) is not None:
        queue_transient_feedback(
            status='error',
            title='Report Generation Not Available',
            message='Historical storage was disconnected. Create a new report instead.',
            action_url=detail_url,
            action_label='View report',
            action_icon='file-text',
        )
        return redirect(detail_url)
    if report.status not in {'requested', 'failed', 'ready'}:
        queue_transient_feedback(
            status='error',
            title='Report Generation Not Available',
            message=f'The report cannot be queued while its status is {report.status}.',
            action_url=detail_url,
            action_label='View report',
            action_icon='file-text',
        )
        return redirect(detail_url)

    try:
        report = prepare_publication_revision(report_id, actor_id=getattr(current_user, 'id', None))
    except ReportRevisionError as exc:
        queue_transient_feedback(
            status='error',
            title='Report Generation Not Available',
            message=str(exc),
            action_url=detail_url,
            action_label='View report',
            action_icon='file-text',
        )
        return redirect(detail_url)
    except (StorageRuntimeBusy, StorageRuntimeFenced):
        queue_transient_feedback(
            status='error',
            title='Report Generation Not Available',
            message='Report storage is busy. Retry after the current storage operation completes.',
            action_url=detail_url,
            action_label='View report',
            action_icon='file-text',
        )
        return redirect(detail_url)
    report_id = report.id
    detail_url = _generated_detail_url(report_id, registry_return_url)
    try:
        dispatch = enqueue_report_generation(
            report,
            requested_by_user_id=getattr(current_user, 'id', None),
            trigger_type='manual',
        )
    except ReportJobEnqueueError:
        logger.exception('Report %s could not be queued for artifact generation.', report_id)
        mark_report_queue_failure(
            report_id,
            message=(
                'KAORI could not queue this report. Review the Reports worker, broker, '
                'and queue configuration before retrying.'
            ),
            preserve_ready=True,
        )
        record_operational_activity(
            user_id=current_user.id,
            event_type='report_generation_queue_failed',
            status='error',
            title=f'{artifact_format.label} Generation Not Queued',
            message='The report request remains available, but the Reports worker could not accept the job.',
            action_url=detail_url,
            action_label='View report',
            action_icon='triangle-alert',
            metadata={'report_id': report_id, 'output_format': artifact_format.value},
            queue_feedback=True,
        )
        return redirect(detail_url)

    record_operational_activity(
        user_id=current_user.id,
        event_type='report_generation_queued',
        status='success',
        title=f'{artifact_format.label} Generation Queued',
        message=dispatch.message,
        action_url=detail_url,
        action_label='View report',
        action_icon='file-text',
        metadata={
            'report_id': report_id,
            'output_format': artifact_format.value,
            'job_execution_id': dispatch.job.id if dispatch.job is not None else None,
            'job_public_id': dispatch.job.public_id if dispatch.job is not None else None,
            'dispatch_status': dispatch.status,
        },
        queue_feedback=True,
    )

    return redirect(detail_url)


@permission_required('reports.view')
def download_report_artifact(report_id: int) -> ResponseReturnValue:
    report = get_report(report_id)
    if report is None:
        abort(404)
    artifact_format = get_report_artifact_format(report.output_format)
    success, message, file_path = get_download_file_path(report_id)

    if not success or file_path is None:
        registry_return_url = _generated_registry_return_url(request.args.get('next'))
        detail_url = _generated_detail_url(report_id, registry_return_url)
        queue_transient_feedback(
            status='error',
            title='Report Download Unavailable',
            message=message,
            action_url=detail_url,
            action_label='View report',
            action_icon='file-text',
        )
        return redirect(detail_url)

    return send_file(
        file_path,
        as_attachment=True,
        download_name=file_path.name,
        mimetype=artifact_format.mimetype,
    )
