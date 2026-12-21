"""Verify pending-review sessions on the installer-owned Authentication origin."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime

from flask import Flask, session
from flask_wtf.csrf import validate_csrf
from wtforms.validators import ValidationError

from app.access.authentication.admission import session_admission_reason
from app.access.authentication.session import parse_authenticated_user_identifier
from app.access.authentication.session_lifecycle import SessionDeadlines, read_session_policy, session_deadlines
from app.extensions.db import db
from app.models.user import User
from scripts.devcontainer.inventory_editor_reviewer_confirmation import (
    AdmittedChecker,
    PendingReviewerRequest,
    create_pending_reviewer_app,
)

COOKIE_NAME = '__Host-kaori-inventory-reviewer'


def _now() -> datetime:
    return datetime.now(UTC)


def _load_checker(user_id: int) -> User | None:
    return db.session.get(User, user_id, populate_existing=True)


def create_authenticated_pending_reviewer_app(
    *, database_app: Flask, pending: PendingReviewerRequest, session_key: bytes,
) -> Flask:
    """Bind the approved HTTP adapter to the standard Flask session and CSRF.

    The protected Authentication login must establish the cookie on this same
    origin and set the canonical database login generation. The trusted
    installer supplies independent session material and the reviewer DB app.
    This constructor does not issue sessions, share the editor signing key,
    or start any service.
    """
    if type(session_key) is not bytes or len(session_key) < 32:
        raise ValueError('Protected reviewer session material is not qualified.')
    shared = database_app.secret_key
    if isinstance(shared, str):
        shared = shared.encode()
    if isinstance(shared, bytes) and hmac.compare_digest(shared, session_key):
        raise ValueError('Protected reviewer session material must be independent.')

    def admit(csrf: str) -> AdmittedChecker | None:
        if session.get('auth_source') != 'database' or session.get('_fresh') is not True:
            return None
        identifier = session.get('_user_id')
        if not isinstance(identifier, str):
            return None
        try:
            user_id, generation = parse_authenticated_user_identifier(identifier)
            validate_csrf(csrf)
        except (ValidationError, ValueError):
            return None
        if user_id != pending.checker_id or generation is None or not 0 < generation < 2**63:
            return None
        with database_app.app_context():
            reviewer = _load_checker(user_id)
            if (
                reviewer is None or reviewer.deleted_at is not None or reviewer.is_super_admin is not True
                or reviewer.auth_source != 'database' or reviewer.auth_session_version != generation
                or session_admission_reason(reviewer, source='database') is not None
                or not isinstance(session_deadlines(reviewer, read_session_policy(), _now()), SessionDeadlines)
            ):
                return None
        return AdmittedChecker(user_id, generation)

    app = create_pending_reviewer_app(database_app=database_app, pending=pending, admit_checker=admit)
    app.config.update(
        SECRET_KEY=session_key,
        SESSION_COOKIE_NAME=COOKIE_NAME,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_PATH='/',
        SESSION_COOKIE_DOMAIN=None,
        SESSION_REFRESH_EACH_REQUEST=False,
    )
    return app
