"""Select the installed lock-only boundary for the dedicated reviewer principal."""

from __future__ import annotations

import re

from flask import current_app
from sqlalchemy import func, select

from app.extensions.db import db

REVIEWER_ROLE = 'kaori_inventory_reviewer'
AUTHENTICATION_ROLE = 'kaori_inventory_authentication'
AUTHENTICATION_SCHEMA = 'kaori_pending_inventory_auth'
AUTHENTICATION_POLICY_FUNCTION = 'kaori_authentication_lock_login_policy'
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


def uses_authentication_lock_boundary() -> bool:
    engine = db.engine
    return engine.dialect.name == 'postgresql' and engine.url.username == AUTHENTICATION_ROLE


def authentication_locked_login_policy():
    boundary = getattr(getattr(func, AUTHENTICATION_SCHEMA), AUTHENTICATION_POLICY_FUNCTION)().table_valued(
        'lockout_mode', 'lockout_revision',
    )
    return db.session.execute(select(boundary.c.lockout_mode, boundary.c.lockout_revision)).one_or_none()


def reviewer_lock_inventory_review(connection_id: int) -> int | None:
    return db.session.scalar(select(getattr(_functions(), AUDIT_FUNCTION)(connection_id)))


def qualify_reviewer_database_material(payload: object):
    """Accept only the dedicated bundled reviewer login with its pinned TLS CA."""
    from sqlalchemy.engine import make_url

    if (
        type(payload) is not dict
        or set(payload) != {'schema', 'DATABASE_URL'}
        or payload['schema'] != 'kaori.inventory.editor_reviewer_database.v1'
        or not isinstance(payload['DATABASE_URL'], str)
    ):
        raise ValueError('Reviewer database material is unqualified.')
    try:
        url = make_url(payload['DATABASE_URL'])
        if (
            url.drivername not in ('postgresql', 'postgresql+psycopg2')
            or url.username != REVIEWER_ROLE or not url.password or url.host != 'db'
            or url.port not in (5432, None) or url.database != 'kaori'
            or dict(url.query) != {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
        ):
            raise ValueError()
        return url
    except Exception:
        raise ValueError('Reviewer database material is unqualified.') from None


def reviewer_lock_access(actor_id: int, required: set[str]) -> bool:
    if required != {'integrations.manage', 'inventory.view'} or type(actor_id) is not int or not 0 < actor_id < 2**31:
        return False
    return db.session.scalar(select(_functions().kaori_reviewer_lock_access(actor_id))) is True


def reviewer_lock_source(connection_id: int) -> bool:
    if type(connection_id) is not int or not 0 < connection_id < 2**63:
        return False
    return db.session.scalar(select(_functions().kaori_reviewer_lock_source(connection_id))) is True
