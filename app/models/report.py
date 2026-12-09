from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, Index, false
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions.db import db
from app.security.credentials import EncryptedText


def utc_now() -> datetime:
    return datetime.now(
        UTC,
    )


class Report(db.Model):
    __tablename__ = 'reports'
    __table_args__ = (
        Index('ix_reports_retention_boundary', 'status', 'updated_at', 'id'),
        db.UniqueConstraint('revision_series', 'revision_number', name='uq_reports_revision_series_number'),
        CheckConstraint('revision_number >= 1', name='ck_reports_revision_number'),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True,
    )

    revision_series: Mapped[str | None] = mapped_column(db.String(32), nullable=True)
    revision_number: Mapped[int] = mapped_column(nullable=False, default=1, server_default='1')

    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )

    report_type: Mapped[str] = mapped_column(
        db.String(100),
        nullable=False,
        index=True,
    )

    report_domain: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='kubernetes',
        index=True,
    )

    source_kind: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='kubernetes',
        index=True,
    )

    cluster_id: Mapped[str | None] = mapped_column(
        db.ForeignKey('clusters.id'),
        nullable=True,
        index=True,
    )

    namespace: Mapped[str | None] = mapped_column(
        db.String(255),
        nullable=True,
        index=True,
    )

    scope_asset_type: Mapped[str | None] = mapped_column(
        db.String(50),
        nullable=True,
        index=True,
    )

    scope_asset_id: Mapped[str | None] = mapped_column(
        db.String(64),
        nullable=True,
        index=True,
    )

    scope_asset_label_snapshot: Mapped[str | None] = mapped_column(
        db.String(255),
        nullable=True,
    )

    period: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='30d',
    )

    output_format: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='requested',
        index=True,
    )

    sections: Mapped[list[str]] = mapped_column(
        db.JSON,
        nullable=False,
        default=list,
    )

    job_execution_id: Mapped[int | None] = mapped_column(
        db.ForeignKey('job_executions.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    generated_by_id: Mapped[int | None] = mapped_column(
        db.ForeignKey('users.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    generated_by_username_snapshot: Mapped[str | None] = mapped_column(
        db.String(100),
        nullable=True,
    )

    generated_by_display_name_snapshot: Mapped[str | None] = mapped_column(
        db.String(150),
        nullable=True,
    )

    generated_by_auth_source_snapshot: Mapped[str | None] = mapped_column(
        db.String(50),
        nullable=True,
    )

    file_path: Mapped[str | None] = mapped_column(
        db.String(500),
        nullable=True,
    )

    storage_binding: Mapped[dict[str, Any] | None] = mapped_column(db.JSON(none_as_null=True), nullable=True)
    storage_disconnect: Mapped[dict[str, Any] | None] = mapped_column(db.JSON(none_as_null=True), nullable=True)

    file_size_bytes: Mapped[int | None] = mapped_column(
        nullable=True,
    )

    error_message: Mapped[str | None] = mapped_column(
        db.Text,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )

    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    def sections_as_list(self) -> list[str]:
        if isinstance(
            self.sections,
            list,
        ):
            return self.sections

        return []

    def to_dict(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'name': self.name,
            'report_type': self.report_type,
            'report_domain': self.report_domain,
            'source_kind': self.source_kind,
            'cluster_id': self.cluster_id,
            'namespace': self.namespace,
            'scope_asset_type': self.scope_asset_type,
            'scope_asset_id': self.scope_asset_id,
            'scope_asset_label_snapshot': self.scope_asset_label_snapshot,
            'period': self.period,
            'output_format': self.output_format,
            'status': self.status,
            'sections': self.sections_as_list(),
            'job_execution_id': self.job_execution_id,
            'generated_by_id': self.generated_by_id,
            'generated_by_username_snapshot': self.generated_by_username_snapshot,
            'generated_by_display_name_snapshot': self.generated_by_display_name_snapshot,
            'generated_by_auth_source_snapshot': self.generated_by_auth_source_snapshot,
            'file_path': self.file_path,
            'file_size_bytes': self.file_size_bytes,
            'error_message': self.error_message,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }

    if TYPE_CHECKING:
        # SQLAlchemy owns the runtime constructor.
        # This declaration is for static verification only.
        def __init__(
            self,
            *,
            id: int | None = None,
            revision_series: str | None = None,
            revision_number: int | None = None,
            name: str | None = None,
            report_type: str | None = None,
            report_domain: str | None = None,
            source_kind: str | None = None,
            cluster_id: str | None = None,
            namespace: str | None = None,
            scope_asset_type: str | None = None,
            scope_asset_id: str | None = None,
            scope_asset_label_snapshot: str | None = None,
            period: str | None = None,
            output_format: str | None = None,
            status: str | None = None,
            sections: list[str] | None = None,
            job_execution_id: int | None = None,
            generated_by_id: int | None = None,
            generated_by_username_snapshot: str | None = None,
            generated_by_display_name_snapshot: str | None = None,
            generated_by_auth_source_snapshot: str | None = None,
            file_path: str | None = None,
            storage_binding: dict[str, Any] | None = None,
            storage_disconnect: dict[str, Any] | None = None,
            file_size_bytes: int | None = None,
            error_message: str | None = None,
            created_at: datetime | None = None,
            updated_at: datetime | None = None,
        ) -> None: ...


class ReportTemplate(db.Model):
    __tablename__ = 'report_templates'

    id: Mapped[int] = mapped_column(
        primary_key=True,
    )

    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )

    description: Mapped[str | None] = mapped_column(
        db.Text,
        nullable=True,
    )

    report_type: Mapped[str] = mapped_column(
        db.String(100),
        nullable=False,
        index=True,
    )

    report_domain: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='kubernetes',
        index=True,
    )

    source_kind: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='kubernetes',
        index=True,
    )

    status: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='draft',
        index=True,
    )

    output_format: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
    )

    sections: Mapped[list[str]] = mapped_column(
        db.JSON,
        nullable=False,
        default=list,
    )

    source_template_key: Mapped[str | None] = mapped_column(
        db.String(150),
        nullable=True,
        index=True,
    )

    created_by_id: Mapped[int | None] = mapped_column(
        db.ForeignKey('users.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    created_by_username_snapshot: Mapped[str | None] = mapped_column(
        db.String(100),
        nullable=True,
    )

    created_by_display_name_snapshot: Mapped[str | None] = mapped_column(
        db.String(150),
        nullable=True,
    )

    created_by_auth_source_snapshot: Mapped[str | None] = mapped_column(
        db.String(50),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )

    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    def sections_as_list(self) -> list[str]:
        if isinstance(self.sections, list):
            return self.sections
        return []

    def to_dict(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'name': self.name,
            'description': self.description,
            'report_type': self.report_type,
            'report_domain': self.report_domain,
            'source_kind': self.source_kind,
            'status': self.status,
            'output_format': self.output_format,
            'sections': self.sections_as_list(),
            'source_template_key': self.source_template_key,
            'created_by_id': self.created_by_id,
            'created_by_username_snapshot': self.created_by_username_snapshot,
            'created_by_display_name_snapshot': self.created_by_display_name_snapshot,
            'created_by_auth_source_snapshot': self.created_by_auth_source_snapshot,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }


class ReportSchedule(db.Model):
    __tablename__ = 'report_schedules'

    id: Mapped[int] = mapped_column(
        primary_key=True,
    )

    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )

    description: Mapped[str | None] = mapped_column(
        db.Text,
        nullable=True,
    )

    report_type: Mapped[str] = mapped_column(
        db.String(100),
        nullable=False,
        index=True,
    )

    report_domain: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='kubernetes',
        index=True,
    )

    source_kind: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='kubernetes',
        index=True,
    )

    cluster_id: Mapped[str | None] = mapped_column(
        db.ForeignKey('clusters.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    namespace: Mapped[str | None] = mapped_column(
        db.String(255),
        nullable=True,
        index=True,
    )

    scope_asset_type: Mapped[str | None] = mapped_column(
        db.String(50),
        nullable=True,
        index=True,
    )

    scope_asset_id: Mapped[str | None] = mapped_column(
        db.String(64),
        nullable=True,
        index=True,
    )

    scope_asset_label_snapshot: Mapped[str | None] = mapped_column(
        db.String(255),
        nullable=True,
    )

    period: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='30d',
    )

    output_format: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
    )

    sections: Mapped[list[str]] = mapped_column(
        db.JSON,
        nullable=False,
        default=list,
    )

    notification_channel_ids: Mapped[list[int]] = mapped_column(
        db.JSON,
        nullable=False,
        default=list,
    )

    cadence: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='weekly',
        index=True,
    )

    run_time: Mapped[str] = mapped_column(
        db.String(5),
        nullable=False,
        default='08:00',
    )

    day_of_week: Mapped[int | None] = mapped_column(
        nullable=True,
    )

    day_of_month: Mapped[int | None] = mapped_column(
        nullable=True,
    )

    timezone: Mapped[str] = mapped_column(
        db.String(80),
        nullable=False,
        default='Asia/Jakarta',
    )

    is_enabled: Mapped[bool] = mapped_column(
        db.Boolean,
        nullable=False,
        default=True,
        index=True,
    )

    next_run_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        nullable=True,
        index=True,
    )

    last_run_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        nullable=True,
    )

    last_status: Mapped[str | None] = mapped_column(
        db.String(50),
        nullable=True,
        index=True,
    )

    last_report_id: Mapped[int | None] = mapped_column(
        db.ForeignKey('reports.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    created_by_id: Mapped[int | None] = mapped_column(
        db.ForeignKey('users.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    created_by_username_snapshot: Mapped[str | None] = mapped_column(
        db.String(100),
        nullable=True,
    )

    created_by_display_name_snapshot: Mapped[str | None] = mapped_column(
        db.String(150),
        nullable=True,
    )

    created_by_auth_source_snapshot: Mapped[str | None] = mapped_column(
        db.String(50),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )

    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    def sections_as_list(self) -> list[str]:
        if isinstance(self.sections, list):
            return self.sections
        return []

    def notification_channel_ids_as_list(self) -> list[int]:
        if not isinstance(self.notification_channel_ids, list):
            return []
        values: list[int] = []
        for item in self.notification_channel_ids:
            try:
                value = int(item)
            except (TypeError, ValueError):
                continue
            if value > 0:
                values.append(value)
        return values

    @property
    def status(self) -> str:
        return 'active' if self.is_enabled else 'paused'

    def to_dict(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'name': self.name,
            'description': self.description,
            'report_type': self.report_type,
            'report_domain': self.report_domain,
            'source_kind': self.source_kind,
            'cluster_id': self.cluster_id,
            'namespace': self.namespace,
            'scope_asset_type': self.scope_asset_type,
            'scope_asset_id': self.scope_asset_id,
            'scope_asset_label_snapshot': self.scope_asset_label_snapshot,
            'period': self.period,
            'output_format': self.output_format,
            'sections': self.sections_as_list(),
            'notification_channel_ids': self.notification_channel_ids_as_list(),
            'cadence': self.cadence,
            'run_time': self.run_time,
            'day_of_week': self.day_of_week,
            'day_of_month': self.day_of_month,
            'timezone': self.timezone,
            'is_enabled': self.is_enabled,
            'next_run_at': self.next_run_at,
            'last_run_at': self.last_run_at,
            'last_status': self.last_status,
            'last_report_id': self.last_report_id,
            'created_by_id': self.created_by_id,
            'created_by_username_snapshot': self.created_by_username_snapshot,
            'created_by_display_name_snapshot': self.created_by_display_name_snapshot,
            'created_by_auth_source_snapshot': self.created_by_auth_source_snapshot,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }


class ReportScheduleRun(db.Model):
    __tablename__ = 'report_schedule_runs'

    id: Mapped[int] = mapped_column(
        primary_key=True,
    )

    schedule_id: Mapped[int | None] = mapped_column(
        db.ForeignKey('report_schedules.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    report_id: Mapped[int | None] = mapped_column(
        db.ForeignKey('reports.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    job_execution_id: Mapped[int | None] = mapped_column(
        db.ForeignKey('job_executions.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )

    status: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='started',
        index=True,
    )

    trigger_source: Mapped[str] = mapped_column(
        db.String(50),
        nullable=False,
        default='scheduler',
        index=True,
    )

    started_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )

    finished_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        nullable=True,
    )

    error_message: Mapped[str | None] = mapped_column(
        db.Text,
        nullable=True,
    )

    delivery_result: Mapped[dict[str, Any] | None] = mapped_column(
        db.JSON,
        nullable=True,
    )

    schedule_snapshot: Mapped[dict[str, Any] | None] = mapped_column(
        db.JSON,
        nullable=True,
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'schedule_id': self.schedule_id,
            'report_id': self.report_id,
            'job_execution_id': self.job_execution_id,
            'status': self.status,
            'trigger_source': self.trigger_source,
            'started_at': self.started_at,
            'finished_at': self.finished_at,
            'error_message': self.error_message,
            'delivery_result': self.delivery_result,
            'schedule_snapshot': self.schedule_snapshot,
        }


class ReportStorageCandidate(db.Model):
    """Immutable encrypted Report S3 generation; selected explicitly by revision."""

    __tablename__ = 'report_storage_candidates'
    __table_args__ = (db.UniqueConstraint('revision', name='uq_report_storage_candidate_revision'),)

    retained_read_only: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=False, server_default=false())

    id: Mapped[int] = mapped_column(primary_key=True)
    revision: Mapped[str] = mapped_column(db.String(32), nullable=False)
    approved_target_digest: Mapped[str | None] = mapped_column(db.String(64), nullable=True)
    approved_ca_bundle: Mapped[bytes | None] = mapped_column(db.LargeBinary, nullable=True, deferred=True)
    verified_target_digest: Mapped[str | None] = mapped_column(db.String(64), nullable=True)
    endpoint_url: Mapped[str] = mapped_column(db.String(500), nullable=False)
    bucket: Mapped[str] = mapped_column(db.String(255), nullable=False)
    region: Mapped[str] = mapped_column(db.String(80), nullable=False)
    prefix: Mapped[str] = mapped_column(db.String(500), nullable=False)
    force_path_style: Mapped[bool] = mapped_column(db.Boolean, nullable=False)
    access_key_id: Mapped[str] = mapped_column(EncryptedText(), nullable=False, deferred=True)
    secret_access_key: Mapped[str] = mapped_column(EncryptedText(), nullable=False, deferred=True)
    updated_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    if TYPE_CHECKING:
        # SQLAlchemy owns the runtime constructor.
        # This declaration is for static verification only.
        def __init__(
            self,
            *,
            retained_read_only: bool | None = None,
            id: int | None = None,
            revision: str | None = None,
            approved_target_digest: str | None = None,
            approved_ca_bundle: bytes | None = None,
            verified_target_digest: str | None = None,
            endpoint_url: str | None = None,
            bucket: str | None = None,
            region: str | None = None,
            prefix: str | None = None,
            force_path_style: bool | None = None,
            access_key_id: str | None = None,
            secret_access_key: str | None = None,
            updated_at: datetime | None = None,
        ) -> None: ...


class ReportDomainPolicy(db.Model):
    """Committed operator-owned defaults for newly created report workloads."""

    __tablename__ = 'report_domain_policy'
    __table_args__ = (
        CheckConstraint('id = 1', name='ck_report_domain_policy_singleton'),
        CheckConstraint('revision > 0', name='ck_report_domain_policy_revision'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(db.Integer, nullable=False)
    schedule_timezone: Mapped[str] = mapped_column(db.String(128), nullable=False)
    pdf_classification: Mapped[str] = mapped_column(db.String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    if TYPE_CHECKING:
        # SQLAlchemy owns the runtime constructor.
        # This declaration is for static verification only.
        def __init__(
            self,
            *,
            id: int | None = None,
            revision: int | None = None,
            schedule_timezone: str | None = None,
            pdf_classification: str | None = None,
            updated_at: datetime | None = None,
        ) -> None: ...
