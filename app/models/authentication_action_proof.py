"""Stored, action-scoped Authentication proof metadata; never stores a bearer value."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from app.extensions.db import db


class AuthenticationActionProof(db.Model):
    __tablename__ = 'authentication_action_proofs'
    __table_args__ = (
        db.Index('ix_auth_action_proofs_expires_at', 'expires_at'),
        db.CheckConstraint('expires_at > issued_at', name='ck_auth_action_proofs_lifetime'),
        db.CheckConstraint(
            'consumed_at IS NULL OR cancelled_at IS NULL', name='ck_auth_action_proofs_one_terminal_state',
        ),
    )

    token_digest: Mapped[str] = mapped_column(db.String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    session_generation: Mapped[int] = mapped_column(db.BigInteger, nullable=False)
    purpose: Mapped[str] = mapped_column(db.String(48), nullable=False)
    intent_digest: Mapped[str] = mapped_column(db.String(64), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
