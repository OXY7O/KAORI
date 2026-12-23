"""Verify pending-review sessions on the installer-owned Authentication origin."""

from __future__ import annotations

import hmac
import ipaddress
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from flask import Flask, abort, render_template, request, send_file, session
from flask_login import LoginManager
from flask_wtf.csrf import generate_csrf, validate_csrf
from jinja2 import FileSystemLoader
from sqlalchemy.exc import SQLAlchemyError
from wtforms.validators import ValidationError

from app.access.authentication.action_proof import ActionProofDenied, InventoryDecisionProofBinding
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
from app.infrastructure_automation.kubernetes.inventory_review_confirmation import InventoryReviewSnapshot
from app.models.user import User
from app.security.credentials import CredentialEncryptionError
from scripts.devcontainer.inventory_editor_reviewer_confirmation import (
    _CANONICAL_HOST,
    _CANONICAL_ORIGIN,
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
    canonical_browser: bool = False,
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
        confirm_identity=confirm_identity, canonical_browser=canonical_browser,
    )
    # The same KAORI browser address may be reused after the exclusive window.
    # Keep the installer secret in its existing custody; make its cookie
    # signature valid for only this exact pending request, even if a browser
    # retains that cookie when the editor is restored.
    context = (
        f'kaori.inventory.reviewer-session.v1:{pending.intent.connection_id}:'
        f'{pending.checker_id}:{pending.request_event_id}:{pending.request_fingerprint}'
    ).encode('ascii')
    if canonical_browser:
        # Never admit a cookie minted for the retired browser transport at the canonical origin.
        context += b':localhost:5443'
    request_session_key = hmac.digest(session_key, context, 'sha256')
    app.config.update(
        SECRET_KEY=request_session_key,
        SESSION_COOKIE_NAME=COOKIE_NAME,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_PATH='/',
        SESSION_COOKIE_DOMAIN=None,
        SESSION_REFRESH_EACH_REQUEST=False,
    )

    @app.after_request
    def close_completed_review_session(response):
        if request.endpoint == 'decide_pending_review' and response.status_code in (200, 503):
            payload = response.get_json(silent=True)
            if isinstance(payload, dict) and payload.get('review') in ('approved', 'unknown'):
                # The request is complete or its outcome needs readback, not
                # another browser approval. Clear only this protected cookie;
                # do not revoke or modify the canonical KAORI login generation.
                session.clear()
        return response

    return app


def create_login_enabled_pending_reviewer_app(
    *, database_app: Flask, pending: PendingReviewerRequest, session_key: bytes,
    handoff_decision: Callable[..., None] | None = None,
    confirm_identity: Callable[..., str] | None = None,
    observe_snapshot: Callable[..., tuple[InventoryDecisionProofBinding, datetime, InventoryReviewSnapshot]] | None = None,
    canonical_browser: bool = False,
) -> Flask:
    """Add bound Local Database login and read-only reviewer snapshot status."""
    app = create_authenticated_pending_reviewer_app(
        database_app=database_app, pending=pending, session_key=session_key, handoff_decision=handoff_decision,
        confirm_identity=confirm_identity, canonical_browser=canonical_browser,
    )
    # Templates use only the explicitly verified review state, not Flask-Login's
    # implicit current_user loader. LoginManager still establishes the session.
    LoginManager(app, add_context_processor=False)
    host = _CANONICAL_HOST if canonical_browser else _HOST
    origin = _CANONICAL_ORIGIN if canonical_browser else _ORIGIN

    def require_browser_boundary() -> None:
        try:
            loopback = ipaddress.ip_address(request.remote_addr or '').is_loopback
        except ValueError:
            loopback = False
        if (
            not loopback or request.host != host or not request.is_secure
            or any(key.lower() == 'forwarded' or key.lower().startswith('x-forwarded-')
                   for key in request.headers.keys())
        ):
            abort(403)

    def current_checker() -> AdmittedChecker | None:
        try:
            if session.get('_fresh') is not True or session.get('auth_source') != 'database':
                return None
            checker_id, generation = parse_authenticated_user_identifier(session.get('_user_id'))
        except ValueError:
            return None
        if checker_id != pending.checker_id or generation is None or not 0 < generation < 2**63:
            return None
        with database_app.app_context():
            checker = _load_checker(checker_id)
            if (
                checker is None or checker.deleted_at is not None or checker.is_super_admin is not True
                or checker.auth_source != 'database' or checker.auth_session_version != generation
                or session_admission_reason(checker, source='database') is not None
                or not isinstance(session_deadlines(checker, read_session_policy(), _now()), SessionDeadlines)
            ):
                return None
        return AdmittedChecker(checker_id, generation)

    def current_review_state() -> dict[str, object]:
        try:
            checker = current_checker()
        except SQLAlchemyError:
            abort(503)
        response: dict[str, object] = {'authenticated': checker is not None, 'csrf': generate_csrf()}
        if checker is None:
            return response
        # The Authentication role cannot read the canonical audit snapshot.
        # The actual Reviewer must independently resolve currentness over IPC.
        if observe_snapshot is None:
            return {**response, 'review_state': 'unavailable'}
        try:
            binding, expires, snapshot = observe_snapshot(
                checker_id=checker.user_id, session_generation=checker.generation,
                request_event_id=pending.request_event_id, expected_request=pending.request_fingerprint,
            )
        except ActionProofDenied:
            return {**response, 'review_state': 'not_current'}
        except (OSError, SQLAlchemyError):
            return {**response, 'review_state': 'unavailable'}
        if (
            type(binding) is not InventoryDecisionProofBinding
            or (binding.actor_id, binding.session_generation) != (checker.user_id, checker.generation)
            or not isinstance(binding.intent_digest, str)
            or re.fullmatch(r'[0-9a-f]{64}', binding.intent_digest) is None
            or not isinstance(expires, datetime) or expires.utcoffset() is None
            or expires <= _now()
            or type(snapshot) is not InventoryReviewSnapshot
            or not isinstance(snapshot.fingerprint, str)
            or re.fullmatch(r'[a-f0-9]{64}', snapshot.fingerprint) is None
            or type(snapshot.control_planes) is not int or type(snapshot.workers) is not int
            or (snapshot.control_planes, snapshot.workers) != (1, 2)
        ):
            return {**response, 'review_state': 'not_current'}
        # Only non-secret inputs already bound to the verified pending request.
        # No proof, signing material or authority is minted by observing it.
        return {
            **response,
            'review_state': 'current',
            'snapshot': {
                'connection_id': pending.intent.connection_id,
                'request_event_id': pending.request_event_id,
                'request_fingerprint': pending.request_fingerprint,
                'pod_cidr': pending.intent.pod_cidr,
                'service_cidr': pending.intent.service_cidr,
                'expires_at': expires.isoformat(),
                'inventory_fingerprint': snapshot.fingerprint,
                'control_planes': snapshot.control_planes,
                'workers': snapshot.workers,
            },
        }

    @app.route('/inventory-review/session', methods=['GET', 'POST'])
    def protected_reviewer_login():
        require_browser_boundary()
        if request.args:
            abort(403)
        if request.method == 'GET':
            return current_review_state()

        fields = set(request.form)
        if (
            request.headers.get('Origin') != origin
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

    if canonical_browser:
        # The canonical browser adapter is selected only for a qualified
        # localhost ingress; the previous protected transport exposes JSON only.
        source = Path(__file__).resolve().parents[2] / 'app'
        app.jinja_loader = FileSystemLoader(source / 'templates')
        assets = {
            'css/output.css': (source / 'static/css/output.css', 'text/css'),
            'js/protected_inventory_review.js': (source / 'static/js/protected_inventory_review.js', 'application/javascript'),
        }

        @app.get('/static/<path:asset>')
        def canonical_inventory_review_asset(asset: str):
            require_browser_boundary()
            if request.args or asset not in assets:
                abort(404)
            path, content_type = assets[asset]
            if not path.is_file():
                abort(404)
            return send_file(path, mimetype=content_type)

        @app.get('/platform-operations/infrastructure-automation/<int:connection_id>/inventory-preview')
        def canonical_inventory_review_page(connection_id: int):
            require_browser_boundary()
            if (
                connection_id != pending.intent.connection_id
                or set(request.args) != {'request_event'}
                or request.args.getlist('request_event') != [str(pending.request_event_id)]
            ):
                abort(404)
            state = current_review_state()
            return render_template(
                'infrastructure_automation/protected_inventory_review.html',
                state=state, connection_id=connection_id,
            )

    return app
