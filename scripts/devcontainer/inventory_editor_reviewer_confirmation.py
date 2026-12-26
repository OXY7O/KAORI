"""Independent single-operation reviewer form; not registered on the editor web app."""

from __future__ import annotations

import hmac
import ipaddress
import json
import re
import secrets
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import TypedDict

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from flask import Flask, abort, render_template_string, request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.access.authentication.action_proof import ActionProofDenied
from app.access.authentication.login_protection import LoginProtectionUnavailable
from app.access.authentication.mfa.service import MfaVerificationError
from app.access.authentication.password_policy import LOCAL_PASSWORD_MAX_LENGTH
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import inventory_publication_audit as audit
from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import editor_publication_binding
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
    PublicationDispatch,
    PublicationIntent,
)
from app.infrastructure_automation.kubernetes.inventory_publication_review import (
    _REVIEW_WINDOW,
    InventoryPublicationReviewDenied,
)
from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
    commit_inventory_approval_with_proof,
    confirm_inventory_approval_identity,
)
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from app.infrastructure_automation.security_review import AutomationSecurityReviewDenied
from app.models.audit import AuditEvent
from scripts.devcontainer.inventory_editor_grant import issue_editor_grant, load_current_editor_review
from scripts.devcontainer.inventory_editor_reviewer_credential import (
    _protected_bytes,
    reviewer_credential_enrolled,
    verify_reviewer_credential,
)
from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding

_HOST = 'reviewer.localhost:5444'
_ORIGIN = 'https://' + _HOST
_CANONICAL_HOST = 'localhost:5443'
_CANONICAL_ORIGIN = 'https://' + _CANONICAL_HOST
_FORM = """<!doctype html><html lang="en"><meta charset="utf-8">
<title>KAORI inventory publication review</title>
<h1>Confirm inventory publication</h1>
<p>Connection {{ intent.connection }} · review {{ intent.review_event }}</p>
<p>Requester {{ intent.actor }} · cluster {{ intent.cluster }}</p>
<p>Inventory fingerprint: <code>{{ intent.fingerprint }}</code></p>
<p>This grants one inventory publication. It does not run Kubespray.</p>
<form method="post" action="/confirm">
<input type="hidden" name="challenge" value="{{ challenge }}">
<label>Reviewer passphrase <input type="password" name="reviewer_passphrase"
autocomplete="current-password" required maxlength="512"></label>
<button type="submit">Authorize this inventory publication</button>
</form></html>"""


def create_reviewer_confirmation_app(
    *,
    resolve: Callable[[], PublicationIntent],
    authenticate: Callable[[bytes], bool],
    deliver: Callable[[PublicationIntent, datetime], None],
) -> Flask:
    """Bind one reviewed operation to an installer-owned service on its own origin.

    The installer, not the editor, supplies the fixed operation, credential
    verifier and guarded grant delivery callback. No cookies or browser-supplied
    actor, review, credential target or snapshot fields are accepted.
    """
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=4096, MAX_FORM_MEMORY_SIZE=4096)
    lock = Lock()
    issued: dict[str, tuple[float, dict[str, str | int]]] = {}
    attempts: deque[float] = deque()
    used = False

    @app.before_request
    def origin_boundary() -> None:
        try:
            loopback = ipaddress.ip_address(request.remote_addr or '').is_loopback
        except ValueError:
            loopback = False
        if (
            not loopback
            or request.host != _HOST
            or not request.is_secure
            or any(
                key.lower() == 'forwarded' or key.lower().startswith('x-forwarded-') for key in request.headers.keys()
            )
        ):
            abort(403)
        if request.method == 'POST' and (
            request.headers.get('Origin') != _ORIGIN or request.mimetype != 'application/x-www-form-urlencoded'
        ):
            abort(403)

    @app.after_request
    def protect_response(response):
        response.headers.update(
            {
                'Cache-Control': 'no-store',
                'Referrer-Policy': 'no-referrer',
                'X-Content-Type-Options': 'nosniff',
                'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            }
        )
        return response

    def current() -> PublicationIntent:
        try:
            return resolve()
        except (ValueError, LookupError, OSError):
            abort(409)

    @app.get('/confirm')
    def preview() -> str:
        with lock:
            if used:
                abort(409)
            stamp = monotonic()
            expired = [token for token, (deadline, _) in issued.items() if stamp >= deadline]
            for token in expired:
                issued.pop(token)
            if len(issued) >= 16:
                abort(429)
            intent = current()
            challenge = secrets.token_urlsafe(32)
            issued[challenge] = (stamp + 120, editor_publication_binding(intent))
        return render_template_string(_FORM, intent=intent, challenge=challenge)

    @app.post('/confirm')
    def approve() -> tuple[str, int]:
        nonlocal used
        if set(request.form) != {'challenge', 'reviewer_passphrase'} or any(
            len(request.form.getlist(field)) != 1 for field in request.form
        ):
            abort(403)
        with lock:
            stamp = monotonic()
            if used:
                abort(409)
            pending = issued.pop(request.form['challenge'], None)
            if pending is None or stamp >= pending[0]:
                abort(409)
            while attempts and stamp - attempts[0] >= 60:
                attempts.popleft()
            if len(attempts) >= 5:
                abort(429)
            attempts.append(stamp)
            intent = current()
            if editor_publication_binding(intent) != pending[1]:
                abort(409)
            if not authenticate(request.form['reviewer_passphrase'].encode('utf-8')):
                abort(403)
            authenticated_at = datetime.now(UTC)
            if monotonic() >= pending[0] or editor_publication_binding(current()) != pending[1]:
                abort(409)
            # Uncertain protected delivery must not be replayed automatically.
            used = True
            issued.clear()
            try:
                deliver(intent, authenticated_at)
            except (ValueError, OSError):
                abort(409)
        return 'Authorized for this snapshot. Return to KAORI to publish inventory.', 200

    return app


def create_bound_reviewer_confirmation_app(
    *,
    custody: Path,
    binding: ReviewerBinding,
    dispatch: PublicationDispatch,
    deliver_grant: Callable[[PublicationIntent, bytes], None] | None = None,
    installer_socket: Path | None = None,
    resolve_review: Callable[[PublicationDispatch], tuple[PublicationIntent, int]] | None = None,
) -> Flask:
    """Wire the separate reviewer UI to its exact enrolled principal and signing key.

    Installer callers must use an immutable code image and protect the custody
    mount. The delivery callback crosses a separate installer-owned boundary;
    the app never gets an OpenBao token, direct provider route or writer inbox.
    """
    if (deliver_grant is None) == (installer_socket is None):
        raise ValueError('Configure exactly one independent grant delivery channel.')
    expected = {'schema': 'kaori.inventory.editor_reviewer_binding.v1', **asdict(binding)}
    protected = json.loads(_protected_bytes(custody, 'binding.json'))
    if (
        type(protected) is not dict
        or protected.keys() != expected.keys()
        or any(type(protected[name]) is not type(value) or protected[name] != value for name, value in expected.items())
        or dispatch.actor == binding.reviewer_id
        or (dispatch.scope.connection, dispatch.scope.cluster) != (binding.connection, binding.cluster)
        or not reviewer_credential_enrolled(custody)
    ):
        raise ValueError('Local reviewer custody is not admitted for this operation.')
    signing_key = load_pem_private_key(_protected_bytes(custody, 'root.key'), password=None)
    if not isinstance(signing_key, Ed25519PrivateKey) or not hmac.compare_digest(
        signing_key.public_key().public_bytes_raw().hex().encode('ascii'),
        _protected_bytes(custody, 'root.pub').strip(),
    ):
        raise ValueError('Reviewer signing key does not match the protected pin.')

    def current() -> tuple[PublicationIntent, int]:
        resolve = resolve_review if resolve_review is not None else load_current_editor_review
        intent, checker = resolve(dispatch)
        if checker != binding.reviewer_id or intent.dispatch != dispatch:
            raise ValueError('Reviewer or operation changed.')
        return intent, checker

    def deliver(confirmed: PublicationIntent, authenticated_at: datetime) -> None:
        approved_binding = editor_publication_binding(confirmed)

        def still_confirmed() -> tuple[PublicationIntent, int]:
            intent, checker = current()
            if editor_publication_binding(intent) != approved_binding:
                raise ValueError('Confirmed inventory changed.')
            return intent, checker

        grant = issue_editor_grant(
            current=still_confirmed,
            authenticated_reviewer=binding.reviewer_id,
            authenticated_at=authenticated_at,
            confirm=lambda _summary: True,
            sign=signing_key.sign,
            clock=lambda: datetime.now(UTC),
        )
        latest, _ = still_confirmed()
        if installer_socket is not None:
            from scripts.devcontainer.inventory_editor_grant_ipc import deliver_to_installer

            deliver_to_installer(installer_socket, grant)
        elif deliver_grant is not None:
            deliver_grant(latest, grant)

    return create_reviewer_confirmation_app(
        resolve=lambda: current()[0],
        authenticate=lambda password: verify_reviewer_credential(custody, password),
        deliver=deliver,
    )


@dataclass(frozen=True, slots=True)
class PendingReviewerRequest:
    """Installer-owned binding loaded from the original pending review, not HTTP."""
    intent: LocalInventoryStoreIntent
    maker_id: int
    checker_id: int
    request_event_id: int
    request_fingerprint: str

    def __post_init__(self) -> None:
        if (
            any(type(value) is not int or not 0 < value < 2**63
                for value in (self.maker_id, self.checker_id, self.request_event_id))
            or self.maker_id == self.checker_id
            or not isinstance(self.request_fingerprint, str)
            or re.fullmatch(r'[0-9a-f]{64}', self.request_fingerprint) is None
        ):
            raise ValueError('Pending reviewer binding is not qualified.')


def qualified_pending_review_expiry(
    event: AuditEvent | None, *, pending: PendingReviewerRequest, now: datetime,
) -> datetime:
    """Validate the exact original pending record; this is not approval authority."""
    denied = 'Pending review deadline is not qualified.'
    if (event is None or event.id != pending.request_event_id or event.actor_user_id != pending.maker_id
            or event.action != audit._REQUESTED or event.target_type != audit._TARGET
            or event.target_id != str(pending.intent.connection_id)):
        raise ValueError(denied)
    record = event.metadata_json
    if (not isinstance(record, dict) or record.get('state') != 'pending'
            or record.get('requester_id') != pending.maker_id
            or record.get('assigned_reviewer_id') != pending.checker_id
            or record.get('request_fingerprint') != pending.request_fingerprint
            or record.get('pod_cidr') != pending.intent.pod_cidr
            or record.get('service_cidr') != pending.intent.service_cidr
            or record.get('publication_authorized') is not False or record.get('execution_authorized') is not False):
        raise ValueError(denied)
    requested, expires = audit._utc(record.get('requested_at')), audit._utc(record.get('expires_at'))
    if now.utcoffset() != UTC.utcoffset(None) or not requested <= now < expires or expires != requested + _REVIEW_WINDOW:
        raise ValueError(denied)
    return expires


def observe_pending_review_expiry(database_app: Flask, pending: PendingReviewerRequest, *, now: datetime) -> datetime:
    """Read through the existing isolated database identity, never the browser."""
    with database_app.app_context():
        session = db.session()
        if session.in_transaction() or session.new or session.dirty or session.deleted:
            raise ValueError('Pending review deadline requires clean read-only observation.')
        try:
            session.execute(text('SET TRANSACTION READ ONLY'))
            return qualified_pending_review_expiry(audit._latest(pending.intent.connection_id, lock=False),
                                                    pending=pending, now=now)
        finally:
            session.rollback()


def pending_review_cutoff(
    expires: datetime, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ticks: Callable[[], float] = monotonic,
) -> Callable[[], bool]:
    """Use the original request deadline, bounded by wall and monotonic clocks."""
    now = clock()
    if (expires.utcoffset() != UTC.utcoffset(None) or now.utcoffset() != UTC.utcoffset(None)
            or not now < expires <= now + _REVIEW_WINDOW):
        raise ValueError('Pending review deadline is not current.')
    deadline = ticks() + (expires - now).total_seconds()
    return lambda: ticks() >= deadline or clock() >= expires


@dataclass(frozen=True, slots=True)
class AdmittedChecker:
    """Output of the independently trusted Authentication and CSRF verifier."""
    user_id: int
    generation: int


class _DecisionBinding(TypedDict):
    checker_id: int
    session_generation: int
    request_event_id: int
    expected_request: str


def create_proof_only_pending_reviewer_app(
    *,
    database_app: Flask,
    pending: PendingReviewerRequest,
    admit_checker: Callable[[str], AdmittedChecker | None],
) -> Flask:
    """Consume the exact action proof issued at the protected Authentication boundary."""
    return _create_pending_reviewer_app(
        database_app=database_app, pending=pending, admit_checker=admit_checker,
        confirm_identity=None,
    )


def create_pending_reviewer_app(
    *,
    database_app: Flask,
    pending: PendingReviewerRequest,
    admit_checker: Callable[[str], AdmittedChecker | None],
    handoff_decision: Callable[..., None] | None = None,
    confirm_identity: Callable[..., str] | None = None,
    canonical_browser: bool = False,
) -> Flask:
    """Existing Authentication-owned adapter; not for the proof-only reviewer role."""
    return _create_pending_reviewer_app(
        database_app=database_app, pending=pending, admit_checker=admit_checker,
        confirm_identity=confirm_identity or confirm_inventory_approval_identity, handoff_decision=handoff_decision,
        canonical_browser=canonical_browser,
    )


def _create_pending_reviewer_app(
    *,
    database_app: Flask,
    pending: PendingReviewerRequest,
    admit_checker: Callable[[str], AdmittedChecker | None],
    confirm_identity: Callable[..., str] | None,
    handoff_decision: Callable[..., None] | None = None,
    canonical_browser: bool = False,
) -> Flask:
    """Construct only the pending action surface; never start it or publish.

    Installer callers must provide a separately qualified reviewer database
    application and a protected-origin verifier. The verifier checks the
    originating session and submitted CSRF token together on every invocation.
    It must not accept assertions from the editor, browser actor fields or the
    post-approval passphrase implementation. There is no default verifier.
    """
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=4096, MAX_FORM_MEMORY_SIZE=4096)
    host = _CANONICAL_HOST if canonical_browser else _HOST
    origin = _CANONICAL_ORIGIN if canonical_browser else _ORIGIN

    @app.after_request
    def protect_pending_response(response):
        response.headers.update({
            'Cache-Control': 'no-store',
            'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff',
            'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        })
        if canonical_browser and request.endpoint == 'canonical_inventory_review_page' and response.status_code == 200:
            response.headers['Content-Security-Policy'] = (
                "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            )
        return response

    def admit(fields: set[str]) -> _DecisionBinding:
        try:
            loopback = ipaddress.ip_address(request.remote_addr or '').is_loopback
        except ValueError:
            loopback = False
        csrf = request.headers.get('X-CSRF-Token', '')
        if (
            not loopback or request.host != host or not request.is_secure
            or request.headers.get('Origin') != origin
            or request.mimetype != 'application/x-www-form-urlencoded'
            or any(key.lower() == 'forwarded' or key.lower().startswith('x-forwarded-') for key in request.headers.keys())
            or not 0 < len(csrf) <= 512
            or request.args
            or set(request.form) != fields
            or any(len(request.form.getlist(field)) != 1 for field in fields)
        ):
            abort(403)
        try:
            checker = admit_checker(csrf)
        except (ValueError, LookupError):
            abort(403)
        except (OSError, SQLAlchemyError):
            abort(503)
        if (
            type(checker) is not AdmittedChecker
            or type(checker.user_id) is not int or checker.user_id != pending.checker_id
            or type(checker.generation) is not int or not 0 < checker.generation < 2**63
        ):
            abort(403)
        return {
            'checker_id': checker.user_id, 'session_generation': checker.generation,
            'request_event_id': pending.request_event_id, 'expected_request': pending.request_fingerprint,
        }

    if confirm_identity is not None:
        @app.post('/inventory-review/confirm-identity')
        def confirm_pending_identity():
            bound = admit({'password', 'totp_code'})
            password, code = request.form['password'], request.form['totp_code']
            if not 0 < len(password) <= LOCAL_PASSWORD_MAX_LENGTH or re.fullmatch(r'[0-9]{6}', code) is None:
                abort(403)
            try:
                with database_app.app_context():
                    proof = confirm_identity(pending.intent, password=password, totp_code=code, **bound)
            except (ActionProofDenied, MfaVerificationError):
                abort(403)
            except InventoryPublicationReviewDenied:
                abort(409)
            except (OSError, SQLAlchemyError, LoginProtectionUnavailable, AutomationSecurityReviewDenied):
                abort(503)
            return {'proof': proof}

    @app.post('/inventory-review/approve')
    def decide_pending_review():
        bound = admit({'proof'})
        proof = request.form['proof']
        if re.fullmatch(r'[A-Za-z0-9_-]{43}', proof) is None:
            abort(403)
        try:
            if handoff_decision is not None:
                handoff_decision(proof_handle=proof, **bound)
            else:
                with database_app.app_context():
                    commit_inventory_approval_with_proof(pending.intent, proof_handle=proof, **bound)
        except (ActionProofDenied, InventoryPublicationReviewDenied):
            abort(409)
        except (OSError, SQLAlchemyError):
            return {'review': 'unknown', 'next': 'read_committed_status'}, 503
        return {'review': 'approved', 'publication_authorized': False}

    return app
