"""Independent persistent storage runtime authority and transition fence."""

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions.db import db


class StorageRuntimeAuthority(db.Model):
    __tablename__ = 'storage_runtime_authority'
    __table_args__ = (
        CheckConstraint("domain IN ('report', 'archive')", name='ck_storage_runtime_domain'),
        CheckConstraint("active_source IN ('legacy', 'committed')", name='ck_storage_runtime_source'),
        CheckConstraint("phase IN ('idle', 'draining', 'failed')", name='ck_storage_runtime_phase'),
        CheckConstraint('epoch >= 0', name='ck_storage_runtime_epoch'),
        CheckConstraint(
            "(active_source = 'legacy' AND active_backend IS NULL AND active_revision IS NULL) OR "
            "(active_source = 'committed' AND active_backend IS NOT NULL AND ((active_backend = "
            "'local' AND active_revision IS NULL) OR (active_backend = 's3' AND active_revision IS "
            'NOT NULL)))',
            name='ck_storage_runtime_active',
        ),
        CheckConstraint(
            "(phase = 'idle' AND transition_id IS NULL AND requested_backend IS NULL AND "
            "requested_revision IS NULL) OR (phase IN ('draining', 'failed') AND transition_id IS "
            "NOT NULL AND requested_backend IS NOT NULL AND ((requested_backend = 'local' AND "
            "requested_revision IS NULL) OR (requested_backend = 's3' AND requested_revision IS "
            'NOT NULL)))',
            name='ck_storage_runtime_pending',
        ),
    )

    domain: Mapped[str] = mapped_column(db.String(16), primary_key=True)
    active_source: Mapped[str] = mapped_column(db.String(16), nullable=False)
    active_backend: Mapped[str | None] = mapped_column(db.String(16), nullable=True)
    active_revision: Mapped[str | None] = mapped_column(db.String(32), nullable=True)
    epoch: Mapped[int] = mapped_column(db.BigInteger, nullable=False)
    phase: Mapped[str] = mapped_column(db.String(16), nullable=False)
    target_readiness: Mapped[dict[str, Any] | None] = mapped_column(db.JSON(none_as_null=True), nullable=True)
    active_receipt: Mapped[dict[str, Any] | None] = mapped_column(db.JSON(none_as_null=True), nullable=True)
    transition_id: Mapped[str | None] = mapped_column(db.String(32), nullable=True)
    requested_backend: Mapped[str | None] = mapped_column(db.String(16), nullable=True)
    requested_revision: Mapped[str | None] = mapped_column(db.String(32), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), nullable=False)


class StorageLocalProfile(db.Model):
    """One qualified managed Local root per storage domain; no silent relocation."""

    __tablename__ = 'storage_local_profiles'
    __table_args__ = (
        CheckConstraint("domain IN ('report', 'archive')", name='ck_storage_local_domain'),
        db.UniqueConstraint('revision', name='uq_storage_local_revision'),
    )

    domain: Mapped[str] = mapped_column(db.String(16), primary_key=True)
    revision: Mapped[str] = mapped_column(db.String(32), nullable=False)
    root_dir: Mapped[str] = mapped_column(db.String(1024), nullable=False)
    verified_digest: Mapped[str] = mapped_column(db.String(64), nullable=False)
    verified_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), nullable=False)

    if TYPE_CHECKING:
        # SQLAlchemy owns the runtime constructor.
        # This declaration is for static verification only.
        def __init__(
            self,
            *,
            domain: str | None = None,
            revision: str | None = None,
            root_dir: str | None = None,
            verified_digest: str | None = None,
            verified_at: datetime | None = None,
        ) -> None: ...
