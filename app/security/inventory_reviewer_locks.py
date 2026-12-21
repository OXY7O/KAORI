"""Select the installed lock-only boundary for the dedicated reviewer principal."""

from __future__ import annotations

import re

from flask import current_app
from sqlalchemy import func, select

from app.extensions.db import db

REVIEWER_ROLE = 'kaori_inventory_reviewer'
POLICY_FUNCTION = 'kaori_reviewer_lock_login_policy'
AUDIT_FUNCTION = 'kaori_reviewer_lock_inventory_review'


def uses_reviewer_lock_boundary() -> bool:
    engine = db.engine
    return engine.dialect.name == 'postgresql' and engine.url.username == REVIEWER_ROLE


def _functions():
    schema = 'public'
    if current_app.testing:
        requested = current_app.config.get('KAORI_REVIEWER_LOCK_SCHEMA')
        if isinstance(requested, str) and re.fullmatch(r'qa_review_5257_[0-9a-f]{32}', requested):
            schema = requested
    return getattr(func, schema)


def reviewer_locked_login_policy():
    boundary = getattr(_functions(), POLICY_FUNCTION)().table_valued('lockout_mode', 'lockout_revision')
    return db.session.execute(select(boundary.c.lockout_mode, boundary.c.lockout_revision)).one_or_none()


def reviewer_lock_inventory_review(connection_id: int) -> int | None:
    return db.session.scalar(select(getattr(_functions(), AUDIT_FUNCTION)(connection_id)))
