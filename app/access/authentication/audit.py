from __future__ import annotations

from datetime import UTC, datetime
from re import fullmatch
from typing import Literal

from flask import current_app, request, session
from sqlalchemy.exc import SQLAlchemyError

from app.access.authentication.identity_provider.catalog import provider_label
from app.access.authentication.user_agent import parse_user_agent
from app.extensions.db import db
from app.models.notification import Notification
from app.models.user import User
from app.platform_operations.notifications.actors import (
    actor_snapshot_for_user,
    system_actor_snapshot,
    unauthenticated_actor_snapshot,
)
from app.platform_operations.notifications.event_catalog import event_category_key
from app.platform_operations.notifications.metadata import redact_operational_metadata, redact_operational_text

AUTHENTICATION_EVENT_TYPE = 'authentication'
AUTHENTICATION_AUDIT_SCHEMA = 'authentication.v2'
AuthenticationAction = Literal['login', 'logout']
AuthenticationResult = Literal['success', 'failed']


def _bounded_text(value: object, *, limit: int) -> str | None:
    normalized = str(value or '').strip()
    if not normalized:
        return None
    return normalized[:limit]


def _provider_label(source: str) -> str:
    return provider_label(source)


def _reason_label(reason: str) -> str:
    labels = {
        'success': 'Authentication completed successfully',
        'invalid_credentials': 'The supplied credentials were not accepted',
        'database_unavailable': 'The authentication database was unavailable',
        'user_inactive': 'The KAORI account is inactive',
        'provider_unavailable': 'The external authentication provider was unavailable',
        'identity_not_provisioned': 'The external identity is not provisioned in KAORI',
        'access_not_permitted': 'The account did not pass the KAORI session admission policy',
        'state_mismatch': 'The SSO state was invalid or expired',
        'authorization_denied': 'The external sign-in request was cancelled or denied',
        'authorization_code_missing': 'The SSO callback did not include an authorization code',
        'rate_limited': 'The authentication request exceeded the configured rate limit',
        'account_gate_rejected': 'The local password protection gate rejected the request',
        'user_initiated': 'The authenticated user ended the session',
    }
    normalized = (reason or '').strip().lower()
    return labels.get(normalized, normalized.replace('_', ' ').title() or 'No reason recorded')


def _audit_session_reference() -> str | None:
    """Allow only a KAORI-generated non-credential correlation reference."""
    value = session.get('auth_session_ref')
    if isinstance(value, str) and fullmatch(r'[0-9a-f]{32}', value):
        return value
    return None


def _resolve_audit_session_reference(
    *,
    authenticated_actor: User | None,
    issued_session_reference: str | None,
    commit: bool,
    action: AuthenticationAction,
    success: bool,
) -> str | None:
    """Resolve correlation without attributing a prior session to a failed attempt."""
    # Failed attempts are not an authenticated actor and must never inherit
    # a session correlation reference from a previous/other account.
    session_reference = _audit_session_reference() if authenticated_actor is not None else None
    if issued_session_reference is not None:
        if (
            commit
            or action != 'login'
            or not success
            or authenticated_actor is None
            or not fullmatch(r'[0-9a-f]{32}', issued_session_reference)
        ):
            raise ValueError('Invalid staged authentication correlation.')
        session_reference = issued_session_reference
    return session_reference


def record_authentication_activity(
    *,
    action: AuthenticationAction,
    username: str,
    source: str,
    result: AuthenticationResult,
    reason: str,
    user: User | None = None,
    commit: bool = True,
    issued_session_reference: str | None = None,
) -> None:
    """Persist one login or logout event in the unified Activity Audit Log.

    ``user`` is the KAORI account targeted or resolved by the attempt. Actor
    identity fields are populated only after successful authentication (or
    logout), so a failed password attempt is never mislabeled as that user's
    authenticated action.
    """

    normalized_username = _bounded_text(username, limit=255) or ''
    normalized_source = _bounded_text(source, limit=50) or 'unknown'
    normalized_reason = _bounded_text(reason, limit=80) or 'unknown'
    created_at = datetime.now(UTC)
    provider = _provider_label(normalized_source)
    identity = normalized_username or 'Unknown identity'
    raw_user_agent = _bounded_text(request.headers.get('User-Agent'), limit=1024)
    user_agent_info = parse_user_agent(raw_user_agent)
    ip_address = _bounded_text(request.remote_addr, limit=100)
    success = result == 'success'
    is_logout = action == 'logout'
    authenticated_actor = user if user is not None and (success or is_logout) else None
    actor = (
        actor_snapshot_for_user(authenticated_actor)
        if authenticated_actor is not None
        else unauthenticated_actor_snapshot()
    )

    session_reference = _resolve_audit_session_reference(
        authenticated_actor=authenticated_actor,
        issued_session_reference=issued_session_reference,
        commit=commit,
        action=action,
        success=success,
    )

    activity = Notification()
    # Keep failed attempts linked to a resolved target account so Account &
    # Authentication can show attempted access without asserting actor identity.
    activity.user_id = user.id if user is not None else None
    activity.event_type = AUTHENTICATION_EVENT_TYPE
    activity.category_key = event_category_key(AUTHENTICATION_EVENT_TYPE)
    activity.actor_key = actor.key
    activity.actor_label = actor.label
    activity.actor_snapshot_json = actor.as_json()
    activity.status = 'success' if success else 'error'
    activity.title = 'User signed out' if is_logout else ('User signed in' if success else 'Sign-in attempt failed')
    activity.message = (
        f'{identity} signed out from the KAORI web session.'
        if is_logout
        else (
            f'{identity} signed in through {provider}.'
            if success
            else f'{identity} could not sign in through {provider}.'
        )
    )
    activity.detail = (
        f'The authenticated session established through {provider} was cleared by the user.'
        if is_logout
        else (
            'KAORI verified the identity and established an authenticated web session.'
            if success
            else f'KAORI rejected the sign-in attempt. {_reason_label(normalized_reason)}.'
        )
    )
    if issued_session_reference is not None:
        activity.detail = (
            'KAORI verified the identity and committed session admission; browser delivery is not asserted.'
        )
    activity.metadata_json = {
        'audit_schema': AUTHENTICATION_AUDIT_SCHEMA,
        'access_action': action,
        'username': normalized_username or None,
        'auth_source': normalized_source,
        'authentication_provider': provider,
        'result': result,
        'result_reason': _reason_label(normalized_reason),
        'reason_code': normalized_reason,
        'ip_address': ip_address,
        'browser': user_agent_info['browser'],
        'operating_system': user_agent_info['os'],
        'device_type': user_agent_info['device'],
        'user_agent': raw_user_agent,
        'request_method': _bounded_text(request.method, limit=12),
        # request.path deliberately excludes the SSO callback query string and
        # therefore never persists authorization codes or provider errors.
        'request_path': _bounded_text(request.path, limit=500),
        'request_endpoint': _bounded_text(request.endpoint, limit=160),
        'target_user_id': user.id if user is not None else None,
        'session_reference': session_reference,
        # A successful sign-in issues a new generation, invalidating previous
        # issued logins. This is not a claim about the number of browser devices.
        'session_policy': 'single_active_login_generation' if success and not is_logout else None,
    }
    # Defense in depth for this direct audit-only Notification producer; the
    # standard operational writer is not on the authentication commit path.
    activity.message = redact_operational_text(activity.message, limit=255)
    activity.detail = redact_operational_text(activity.detail)
    activity.metadata_json = redact_operational_metadata(activity.metadata_json)
    activity.created_at = created_at
    activity.deck_visible = False
    # Authentication events are audit-only and must not create unread items in
    # the personal notification center.
    activity.read_at = created_at

    if not commit:
        # The session-revocation caller owns the same transaction.
        db.session.add(activity)
        return

    try:
        db.session.add(activity)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.warning(
            'Authentication activity could not be persisted.',
            exc_info=True,
        )


def stage_session_expiry(user: User, *, reason: str) -> Notification:
    """System-owned expiry evidence; caller commits with exact-generation revocation."""
    actor = system_actor_snapshot()
    now = datetime.now(UTC)
    event = Notification()
    event.user_id = user.id
    event.event_type = AUTHENTICATION_EVENT_TYPE
    event.category_key = event_category_key(AUTHENTICATION_EVENT_TYPE)
    event.actor_key = actor.key
    event.actor_label = actor.label
    event.actor_snapshot_json = actor.as_json()
    event.status = 'warning'
    event.title = 'Session expired'
    event.message = 'KAORI rejected and revoked an expired authentication generation.'
    event.detail = 'Server-side session admission requires a new authenticated login.'
    event.metadata_json = redact_operational_metadata(
        {
            'audit_schema': AUTHENTICATION_AUDIT_SCHEMA,
            'access_action': 'session_expired',
            'reason_code': reason,
            'target_user_id': user.id,
            'session_reference': _audit_session_reference(),
        }
    )
    event.deck_visible = False
    event.read_at = now
    event.created_at = now
    return event


def record_identity_budget_observation(*, enforced: bool, origin: bool = False) -> None:
    """Commit anonymous, secret-free budget evidence without claiming failed credentials."""
    actor = unauthenticated_actor_snapshot()
    now = datetime.now(UTC)
    event = Notification()
    event.event_type = AUTHENTICATION_EVENT_TYPE
    event.category_key = event_category_key(AUTHENTICATION_EVENT_TYPE)
    event.actor_key = actor.key
    event.actor_label = actor.label
    event.actor_snapshot_json = actor.as_json()
    event.status = 'warning' if enforced else 'info'
    event.title = 'Login Identity Request Budget Exceeded'
    event.message = 'Shared credential request budget exceeded.'
    event.detail = 'Request rejected by policy.' if enforced else 'Monitor-only observation; no rejection asserted.'
    event.metadata_json = {
        'audit_schema': 'authentication.security.v1',
        'access_action': 'identity_budget_exceeded',
        'budget_scope': 'origin_identity' if origin else 'identity',
        'policy_mode': 'enforced' if enforced else 'monitor_only',
        'result': 'rejected' if enforced else 'observed',
    }
    event.deck_visible = False
    event.read_at = now
    event.created_at = now
    db.session.add(event)
    db.session.commit()
