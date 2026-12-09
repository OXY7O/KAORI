from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from boto3.exceptions import RetriesExceededError
from botocore.exceptions import BotoCoreError, ClientError
from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.artifact_storage.runtime_lock import (
    StorageRuntimeBusy,
    runtime_selection,
    storage_operation,
    storage_runtime_lock,
)
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.artifact_storage.runtime_writer import open_committed_writer
from app.extensions.db import db
from app.models.report import Report
from app.reports.catalog import ReportContractError, validate_report_instance
from app.reports.export.artifacts import get_report_artifact_format
from app.reports.export.formatting import slugify
from app.reports.reference import report_reference_filename
from app.reports.storage.errors import ReportStorageUnavailable
from app.reports.storage.health import get_render_staging_path
from app.reports.storage.naming import build_report_object_key
from app.reports.storage.openbao_credentials import ReportOpenBaoCredentialError
from app.reports.storage.service import (
    build_report_download_path,
    build_report_record_download_path,
    get_report_storage_backend_status,
    probe_report_artifact,
    probe_report_record,
    report_file_exists,
    save_report_file,
)


@storage_operation('report')
def generate_report_artifact(
    report_id: int,
) -> tuple[bool, str]:
    """Render and persist one report through its configured artifact renderer."""

    report = db.session.get(Report, report_id)
    if report is None:
        return False, 'Report not found.'

    if getattr(report, 'storage_disconnect', None) is not None:
        return False, 'Historical report access was disconnected. Create a new report instead.'

    backend_status = get_report_storage_backend_status()
    if not bool(backend_status.get('write_available', False)):
        return (
            False,
            'Report storage is temporarily unavailable. KAORI did not start rendering, '
            'so no partial artifact was created. The report request remains unchanged. '
            'Restore storage connectivity and retry.',
        )

    previous_status = report.status
    previous_file_path = report.file_path
    previous_file_size_bytes = report.file_size_bytes
    previous_binding = report.storage_binding
    previous_artifact_probe = (
        probe_report_artifact(previous_file_path) if previous_binding is None else probe_report_record(report)
    )
    previous_artifact_available = bool(
        previous_file_path
        and previous_artifact_probe.get('reachable', True)
        and previous_artifact_probe.get('exists', False)
    )

    staging_path: Path | None = None
    artifact_format = None

    try:
        # A pending archive may have committed while the worker checked storage.
        # Lock and refresh before moving into Generating; never resurrect Archived.
        report = db.session.scalar(
            select(Report).where(Report.id == report_id).with_for_update().execution_options(populate_existing=True)
        )
        if report is None or report.status == 'archived':
            db.session.rollback()
            return (
                False,
                'Archived or missing report cannot be generated. The retained lifecycle state was not changed.',
            )
        if getattr(report, 'storage_disconnect', None) is not None:
            db.session.rollback()
            return False, 'Historical report access was disconnected. Create a new report instead.'
        if report.file_path:
            db.session.rollback()
            return False, 'Published reports require a new publication revision. Existing artifact preserved.'
        validate_report_instance(report)
        artifact_format = get_report_artifact_format(report.output_format)
        report.status = 'generating'
        report.error_message = None
        db.session.commit()

        staging_path = build_report_output_path(report)
        artifact_format.renderer(report, staging_path)

        object_key = build_report_object_key(report)
        selection = runtime_selection('report')
        if selection.source == 'legacy':
            stored_file = save_report_file(
                source_path=staging_path,
                object_key=object_key,
                content_type=artifact_format.mimetype,
            )
            binding = None
        else:
            with open_committed_writer('report') as writer:
                stored_file = writer.save_file(
                    staging_path,
                    object_key,
                    content_type=artifact_format.mimetype,
                )
                binding = writer.binding()
        report.file_path = stored_file.uri
        report.storage_binding = binding
        report.file_size_bytes = stored_file.size_bytes
        report.status = 'ready'
        report.error_message = None
        db.session.commit()

        if previous_status == 'ready' and previous_artifact_available:
            return (
                True,
                (
                    f'{artifact_format.label} report regenerated successfully. '
                    'The previous artifact is retained until cleanup policy is enabled.'
                ),
            )

        return True, f'{artifact_format.label} report generated successfully.'

    except Exception as exc:
        is_contract_error = isinstance(exc, ReportContractError)
        artifact_label = artifact_format.label if artifact_format is not None else 'report'
        if is_contract_error:
            current_app.logger.warning(
                'Report contract rejected generation for report %s: %s',
                report_id,
                exc,
            )
        else:
            current_app.logger.exception(
                '%s generation failed for report %s.',
                artifact_label,
                report_id,
            )
        db.session.rollback()

        failed_report = db.session.scalar(
            select(Report).where(Report.id == report_id).with_for_update().execution_options(populate_existing=True)
        )
        failure_detail = (
            str(exc)
            if is_contract_error
            else (
                f'KAORI could not generate the {artifact_label} artifact. '
                'Review report scope, source readiness, storage readiness, and worker logs before retrying.'
            )
        )
        retained_artifact = previous_status == 'ready' and previous_artifact_available

        if failed_report is not None and failed_report.status != 'archived':
            if retained_artifact:
                failed_report.status = 'ready'
                failed_report.file_path = previous_file_path
                failed_report.storage_binding = previous_binding
                failed_report.file_size_bytes = previous_file_size_bytes
                failed_report.error_message = (
                    f'Regeneration failed. The existing ready artifact was retained. {failure_detail}'
                )
            else:
                failed_report.status = 'failed'
                failed_report.error_message = failure_detail
            db.session.commit()

        if retained_artifact:
            return False, f'Regeneration failed. The existing artifact was retained. {failure_detail}'
        return False, failure_detail

    finally:
        if staging_path is not None and staging_path.exists():
            staging_path.unlink(missing_ok=True)


def get_download_file_path(
    report_id: int,
) -> tuple[bool, str, Path | None]:
    try:
        with storage_runtime_lock('report'):
            report = db.session.get(Report, report_id, populate_existing=True)
            if report is None:
                return False, 'Report not found.', None
            if report.status not in ['ready', 'archived']:
                return False, 'Report is not ready or archived for download.', None
            if getattr(report, 'storage_disconnect', None) is not None:
                return False, 'Historical storage was disconnected by operator choice.', None
            if not report.file_path:
                return False, 'Report file path is not available.', None
            if report.storage_binding is None:
                if not report_file_exists(report.file_path):
                    return False, 'Report file does not exist in configured storage.', None
                file_path = build_report_download_path(report.file_path)
            else:
                file_path = build_report_record_download_path(report)
        if not file_path.exists():
            return False, 'Report file is not available for download.', None
    except (
        ReportStorageUnavailable,
        StorageRuntimeBusy,
        StorageRuntimeFenced,
        ReportOpenBaoCredentialError,
        SQLAlchemyError,
        BotoCoreError,
        ClientError,
        RetriesExceededError,
        OSError,
        ValueError,
    ) as exc:
        if isinstance(exc, SQLAlchemyError):
            db.session.rollback()
        current_app.logger.warning('Unable to access report artifact for download. Error type: %s', type(exc).__name__)
        return (
            False,
            'Report storage is temporarily unavailable. Restore storage connectivity and try again.',
            None,
        )

    return True, 'Report file is ready.', file_path


def build_report_output_path(report: Report) -> Path:
    staging_dir = get_report_staging_dir()
    staging_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(UTC).strftime('%Y%m%d%H%M%S')
    safe_name = slugify(report.name)
    reference = report_reference_filename(report)
    extension = get_report_artifact_format(report.output_format).extension
    return staging_dir / f'{reference}-{safe_name}-{timestamp}{extension}'


def get_report_staging_dir() -> Path:
    """Use the same authority-aware managed scratch path as storage health."""
    return get_render_staging_path()
