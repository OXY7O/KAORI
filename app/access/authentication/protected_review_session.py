"""Reuse the existing independent, request-bound Flask session for canonical review."""

from __future__ import annotations

import hmac
import os
import re
from dataclasses import dataclass, field

from flask import Flask, Response, abort, request, session

COOKIE_NAME = '__Host-kaori-inventory-reviewer'
_REMEMBER_COOKIE_NAME = '__Host-kaori-inventory-reviewer-remember'


def configure_protected_inventory_session(
    app: Flask, *, editor_signing_key: str | bytes | None, session_key: bytes,
    connection_id: int, checker_id: int, request_event_id: int, request_fingerprint: str,
    canonical_browser: bool,
) -> None:
    """Configure only trusted runtime startup, before serving any browser request.

    The installer owns custody of the existing independent session key. This
    function does not authorize a review or qualify a deployment/IPC peer.
    """
    if (
        type(session_key) is not bytes or len(session_key) < 32
        or any(type(value) is not int or not 0 < value < 2**63
               for value in (connection_id, checker_id, request_event_id))
        or type(request_fingerprint) is not str or re.fullmatch(r'[a-f0-9]{64}', request_fingerprint) is None
        or type(canonical_browser) is not bool
    ):
        raise ValueError('Protected reviewer session material is not qualified.')
    shared = editor_signing_key.encode() if isinstance(editor_signing_key, str) else editor_signing_key
    if isinstance(shared, bytes) and hmac.compare_digest(shared, session_key):
        raise ValueError('Protected reviewer session material must be independent.')
    context = (
        f'kaori.inventory.reviewer-session.v1:{connection_id}:{checker_id}:'
        f'{request_event_id}:{request_fingerprint}'
    ).encode('ascii')
    if canonical_browser:
        context += b':localhost:5443'
    derived = hmac.digest(session_key, context, 'sha256')
    if isinstance(shared, bytes) and hmac.compare_digest(shared, derived):
        raise ValueError('Protected reviewer session material must be independent.')
    app.config.update(
        SECRET_KEY=derived,
        SECRET_KEY_FALLBACKS=[],
        WTF_CSRF_SECRET_KEY=derived,
        SESSION_COOKIE_NAME=COOKIE_NAME,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_PATH='/',
        SESSION_COOKIE_DOMAIN=None,
        SESSION_REFRESH_EACH_REQUEST=False,
        REMEMBER_COOKIE_NAME=_REMEMBER_COOKIE_NAME,
        REMEMBER_COOKIE_SECURE=True,
        REMEMBER_COOKIE_HTTPONLY=True,
        REMEMBER_COOKIE_SAMESITE='Strict',
        REMEMBER_COOKIE_PATH='/',
        REMEMBER_COOKIE_DOMAIN=None,
        REMEMBER_COOKIE_REFRESH_EACH_REQUEST=False,
    )


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedInventoryReviewSession:
    """Installer-provided request binding; never accept it from HTTP or ENV."""

    session_key: bytes = field(repr=False)
    connection_id: int
    checker_id: int
    request_event_id: int
    request_fingerprint: str

    def install(self, app: Flask) -> None:
        # The existing external installer guard independently qualifies the
        # immutable source/image and reviewer IPC. These startup checks alone
        # cannot confer that authority on a mutable editor.
        if (
            app.config.get('APP_ENV') != 'development'
            or os.getenv('KAORI_LOCAL_REVIEW_IMMUTABLE') != '1'
            or os.getenv('KAORI_LOCAL_DEV_RELOAD') != '0'
            or os.getenv('FLASK_DEBUG') != '0'
            or not os.statvfs('/').f_flag & os.ST_RDONLY
            or app.config.get('SECRET_KEY_SOURCE') != 'protected-file'
            or app.config.get('INTEGRATION_CREDENTIAL_KEY_SOURCE') != 'protected-file'
            or not isinstance(app.secret_key, (str, bytes)) or not app.secret_key
        ):
            raise ValueError('Immutable canonical Authentication startup is not qualified.')
        configure_protected_inventory_session(
            app, editor_signing_key=app.secret_key, session_key=self.session_key,
            connection_id=self.connection_id, checker_id=self.checker_id,
            request_event_id=self.request_event_id, request_fingerprint=self.request_fingerprint,
            canonical_browser=True,
        )

        @app.before_request
        def restrict_canonical_review_window() -> None:
            # The canonical login/MFA path is unchanged. Only the designated
            # checker and the selected review may use the protected session.
            from app.access.authentication.session import parse_authenticated_user_identifier

            authentication = {'auth.login', 'auth.mfa_challenge', 'auth.logout'}
            permitted = authentication | {
                'auth.session_activity',
                'platform_operations.infrastructure_automation_plan.inventory_publication_decision',
            }
            if request.method not in {'GET', 'HEAD', 'OPTIONS'} and request.endpoint not in permitted:
                abort(403)
            if request.endpoint in authentication:
                return
            identifier = session.get('_user_id')
            if identifier is not None:
                try:
                    user_id, generation = parse_authenticated_user_identifier(identifier)
                except ValueError:
                    abort(403)
                if user_id != self.checker_id or generation is None:
                    abort(403)

        @app.after_request
        def disable_protected_review_cache(response: Response) -> Response:
            response.headers['Cache-Control'] = 'no-store'
            return response
