"""Report publication lineage; reuse existing artifact and lifecycle ownership."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError

from app.artifact_storage.runtime_lock import storage_runtime_lock
from app.common.pagination import paginate_select
from app.extensions.db import db
from app.models.job import JobExecution
from app.models.report import Report
from app.models.user import User
from app.reports.catalog import ReportContractError, validate_report_instance

_ACTIVE_JOB_STATUSES = ('queued', 'running', 'retrying', 'cancel_requested')


class ReportRevisionError(ValueError):
    """The requested publication cannot admit a new generation."""


def prepare_publication_revision(report_id: int, *, actor_id: int | None) -> Report:
    """Serialize a successor; never replace a previously published artifact."""
    with storage_runtime_lock('report'):
        try:
            source = db.session.scalar(
                select(Report).where(Report.id == report_id).with_for_update().execution_options(populate_existing=True)
            )
            if source is None or source.status not in {'requested', 'failed', 'ready'}:
                raise ReportRevisionError('The report is not eligible for generation.')
            if source.storage_disconnect is not None:
                raise ReportRevisionError('Historical storage is disconnected. Restore access or create a new report.')
            try:
                validate_report_instance(source)
            except ReportContractError as exc:
                raise ReportRevisionError('The saved report definition no longer qualifies.') from exc
            series = source.revision_series
            if series is not None:
                if db.engine.dialect.name == 'postgresql':
                    db.session.execute(
                        text('SELECT pg_advisory_xact_lock(hashtext(:key))'),
                        {'key': f'kaori:report-series:{series}'},
                    )
                latest = db.session.scalar(
                    select(Report.id)
                    .where(Report.revision_series == series)
                    .order_by(Report.revision_number.desc())
                    .limit(1)
                )
                if latest != source.id:
                    raise ReportRevisionError('Open the latest revision to generate again.')
            if not source.file_path and source.status != 'ready':
                # A failed or unstarted request can be retried without creating
                # another publication identity.
                return source
            if (
                db.session.scalar(
                    select(JobExecution.id)
                    .where(
                        JobExecution.job_type == 'report_generation',
                        JobExecution.resource_group == f'report:{source.id}',
                        JobExecution.status.in_(_ACTIVE_JOB_STATUSES),
                    )
                    .limit(1)
                )
                is not None
            ):
                raise ReportRevisionError('A generation job is already active for this report.')
            if series is None:
                series = uuid4().hex
                # Lineage adoption is not artifact mutation or a retention-age reset.
                db.session.execute(
                    update(Report)
                    .where(Report.id == source.id)
                    .values(
                        revision_series=series,
                        updated_at=Report.updated_at,
                    )
                )
            successor = _build_successor(source, series=series, actor_id=actor_id)
            db.session.add(successor)
            db.session.commit()
            return successor
        except (SQLAlchemyError, RuntimeError, ValueError, OSError):
            db.session.rollback()
            raise


def _build_successor(source: Report, *, series: str, actor_id: int | None) -> Report:
    successor = Report(
        name=source.name,
        report_type=source.report_type,
        report_domain=source.report_domain,
        source_kind=source.source_kind,
        cluster_id=source.cluster_id,
        namespace=source.namespace,
        scope_asset_type=source.scope_asset_type,
        scope_asset_id=source.scope_asset_id,
        scope_asset_label_snapshot=source.scope_asset_label_snapshot,
        period=source.period,
        output_format=source.output_format,
        sections=list(source.sections_as_list()),
        status='requested',
        generated_by_id=actor_id,
        revision_series=series,
        revision_number=source.revision_number + 1,
    )
    if actor_id is not None:
        actor = db.session.get(User, actor_id)
        if actor is not None:
            successor.generated_by_username_snapshot = actor.username
            successor.generated_by_display_name_snapshot = actor.display_label
            successor.generated_by_auth_source_snapshot = actor.auth_source
    return successor


def revision_history(report: Report, *, page: Any = 1) -> dict[str, Any]:
    """Metadata-only history. Every action uses the existing report record route."""
    if not getattr(report, 'revision_series', None):
        return {}
    statement = select(Report).where(Report.revision_series == report.revision_series)
    # Defense in depth: never expose a sibling outside the persisted source scope.
    for field in (
        'report_type',
        'report_domain',
        'source_kind',
        'cluster_id',
        'namespace',
        'scope_asset_type',
        'scope_asset_id',
        'period',
        'output_format',
    ):
        statement = statement.where(getattr(Report, field) == getattr(report, field))
    rows, pagination = paginate_select(
        db.session,
        statement.order_by(Report.revision_number.desc()),
        page=page,
        allowed_per_page=(5,),
    )
    latest_id = db.session.scalar(
        statement.with_only_columns(Report.id).order_by(Report.revision_number.desc()).limit(1)
    )
    return {
        'latest_id': latest_id,
        'viewing_number': report.revision_number,
        'pagination': pagination,
        'items': [
            {
                'id': row.id,
                'number': row.revision_number,
                'status': 'Storage Disconnected' if row.storage_disconnect is not None else row.status.title(),
                'created_at': row.created_at,
                'is_viewing': row.id == report.id,
                'is_latest': row.id == latest_id,
                'has_reference': bool(row.file_path) and row.storage_disconnect is None,
            }
            for row in rows
        ],
    }
