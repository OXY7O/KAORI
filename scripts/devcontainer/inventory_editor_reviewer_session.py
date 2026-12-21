"""Verify pending-review sessions on the installer-owned Authentication origin."""

from __future__ import annotations

import hmac
import ipaddress
import re
from collections.abc import Callable
from datetime import UTC, datetime

from flask import Flask, abort, request, session
from flask_login import LoginManager
from flask_wtf.csrf import generate_csrf, validate_csrf
from sqlalchemy.exc import SQLAlchemyError
from wtforms.validators import ValidationError

from app.access.authentication.admission import session_admission_reason
from app.access.authentication.bot_protection.service import BotConfigurationError, bot_policy_state, bot_token_verified
from app.access.authentication.local_database import DatabaseAuthProvider
from app.access.authentication.login_protection import LoginProtectionUnavailable, check_login_request
from app.access.authentication.mfa.policy import MfaGate, MfaPolicyError
from app.access.authentication.mfa.service import (
    MFA_CHALLENGE_TTL_SECONDS,
    MfaVerificationError,
    PendingMfaWindow,
    complete_pending_mfa_login,
    mfa_decision,
)
from app.access.authentication.password_policy import LOCAL_PASSWORD_MAX_LENGTH
from app.access.authentication.session import (
    AuthSessionError,
    establish_authenticated_session,
    parse_authenticated_user_identifier,
)
from app.access.authentication.session_lifecycle import SessionDeadlines, read_session_policy, session_deadlines
from app.extensions.db import db
from app.models.user import User
from app.security.credentials import CredentialEncryptionError
from scripts.devcontainer.inventory_editor_reviewer_confirmation import (
    _HOST,
    _ORIGIN,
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
    handoff_decision: Callable[..., None] | None = None,
    confirm_identity: Callable[..., str] | None = None,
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

    app = create_pending_reviewer_app(
        database_app=database_app, pending=pending, admit_checker=admit, handoff_decision=handoff_decision,
        confirm_identity=confirm_identity,
    )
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


def create_login_enabled_pending_reviewer_app(
    *, database_app: Flask, pending: PendingReviewerRequest, session_key: bytes,
    handoff_decision: Callable[..., None] | None = None,
    confirm_identity: Callable[..., str] | None = None,
) -> Flask:
    """Add only the bound Local Database login to the protected reviewer app."""
    app = create_authenticated_pending_reviewer_app(
        database_app=database_app, pending=pending, session_key=session_key, handoff_decision=handoff_decision,
        confirm_identity=confirm_identity,
    )
    LoginManager(app)

    @app.route('/inventory-review/session', methods=['GET', 'POST'])
    def protected_reviewer_login():
        try:
            loopback = ipaddress.ip_address(request.remote_addr or '').is_loopback
        except ValueError:
            loopback = False
        if (
            not loopback or request.host != _HOST or not request.is_secure or request.args
            or any(key.lower() == 'forwarded' or key.lower().startswith('x-forwarded-')
                   for key in request.headers.keys())
        ):
            abort(403)

        def current_checker() -> bool:
            try:
                if session.get('_fresh') is not True or session.get('auth_source') != 'database':
                    return False
                checker_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
            except ValueError:
                return False
            if checker_id != pending.checker_id or generation is None:
                return False
            with database_app.app_context():
                checker = _load_checker(checker_id)
                return bool(
                    checker is not None and checker.deleted_at is None and checker.is_super_admin is True
                    and checker.auth_source == 'database' and checker.auth_session_version == generation
                    and session_admission_reason(checker, source='database') is None
                    and isinstance(session_deadlines(checker, read_session_policy(), _now()), SessionDeadlines)
                )

        if request.method == 'GET':
            try:
                active = current_checker()
            except SQLAlchemyError:
                abort(503)
            return {'authenticated': active, 'csrf': generate_csrf()}

        fields = set(request.form)
        if (
            request.headers.get('Origin') != _ORIGIN
            or request.mimetype != 'application/x-www-form-urlencoded'
            or fields not in ({'password', 'totp_code'}, {'password', 'totp_code', 'bot_response'})
            or any(len(request.form.getlist(field)) != 1 for field in fields)
        ):
            abort(403)
        try:
            validate_csrf(request.headers.get('X-CSRF-Token'))
        except ValidationError:
            abort(403)
        password, code = request.form['password'], request.form['totp_code']
        if not 0 < len(password) <= LOCAL_PASSWORD_MAX_LENGTH or re.fullmatch(r'[0-9]{6}', code) is None:
            abort(403)
        try:
            if current_checker():
                return {'authenticated': True, 'csrf': generate_csrf()}
            with database_app.app_context():
                reviewer = _load_checker(pending.checker_id)
                if (
                    reviewer is None or reviewer.deleted_at is not None or reviewer.is_super_admin is not True
                    or reviewer.must_change_password is True
                    or session_admission_reason(reviewer, source='database') is not None
                    or not bot_token_verified(request.form.get('bot_response'), bot_policy_state())
                ):
                    abort(403)
                budget = check_login_request(reviewer.username)
                if budget.blocked or budget.over_budget or budget.origin_over_budget:
                    abort(429)
                result = DatabaseAuthProvider().authenticate(reviewer.username, password, protection=budget)
                if (
                    not result.success or result.source != 'database' or result.user is None
                    or result.user.id != pending.checker_id or result.user.is_super_admin is not True
                    or result.local_credential_proof is None or mfa_decision(result.user).gate != MfaGate.CHALLENGE
                ):
                    abort(403)
                window = PendingMfaWindow(
                    expected_generation=result.local_credential_proof.generation,
                    expires_at=_now().timestamp() + MFA_CHALLENGE_TTL_SECONDS,
                )
                admission = complete_pending_mfa_login(
                    result.user, code, source='database', window=window, enrollment=False,
                    remember_requested=False, client_ip=request.remote_addr,
                )
                reviewer = _load_checker(pending.checker_id)
                if reviewer is None or reviewer.auth_session_version != admission.generation:
                    abort(403)
            establish_authenticated_session(
                reviewer, source='database', remember_requested=False,
                issued_session_version=admission.generation, issued_session_reference=admission.session_reference,
            )
        except (AuthSessionError, MfaVerificationError, MfaPolicyError):
            abort(403)
        except (BotConfigurationError, CredentialEncryptionError, LoginProtectionUnavailable, SQLAlchemyError):
            abort(503)
        return {'authenticated': True, 'csrf': generate_csrf()}

    return app
