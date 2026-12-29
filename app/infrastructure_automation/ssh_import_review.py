"""UI review of a public SSH import intent. Never opens a key or contacts OpenBao."""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import UTC, datetime, timedelta
from hmac import compare_digest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_ssh_public_key
from flask import url_for
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.access.rbac.policy import is_local_break_glass
from app.access.scope_policy import lock_explicit_permissions
from app.extensions.db import db
from app.infrastructure_automation.host_enrollment import get_enrollment_connection
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA, committed_source_state
from app.infrastructure_automation.security_review import (
    AutomationSecurityReviewDenied,
    begin_security_review_transaction,
    local_security_review_enabled,
)
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.notification import Notification
from app.models.openbao import OpenBaoInstance
from app.models.user import User
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.notifications.actors import actor_snapshot_for_user
from app.platform_operations.notifications.writer import NotificationPersistenceEvidence, persist_notification

_TARGET = 'automation_ssh_import_review'
_REQUESTED = 'automation.ssh_import.requested'
_APPROVED = 'automation.ssh_import.approved'
_PENDING_NOTIFICATION = 'automation_ssh_import_review_pending'
_PERMISSIONS = {'integrations.manage', 'inventory.view', 'secrets_pki.view'}


class ImportReviewDenied(ValueError):
    """An invalid, unauthorized, or stale import request."""


def public_fingerprint(value: str) -> str:
    parts = value.split(None, 2)
    if len(value) > 512 or '\n' in value or '\r' in value or len(parts) < 2 or parts[0] != 'ssh-ed25519':
        raise ImportReviewDenied('Choose an OpenSSH Ed25519 public key, not a private key.')
    try:
        blob = base64.b64decode(parts[1], validate=True)
        key = load_ssh_public_key(f'{parts[0]} {parts[1]}'.encode('ascii'))
        if not isinstance(key, Ed25519PublicKey) or base64.b64encode(blob).decode() != parts[1]:
            raise ValueError
    except (TypeError, ValueError):
        raise ImportReviewDenied('The Ed25519 public key is not valid.') from None
    return 'SHA256:' + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip('=')


def _expiry(data: dict) -> datetime:
    try:
        result = datetime.fromisoformat(data['expires'])
        if result.utcoffset() != timedelta(0):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ImportReviewDenied('Invalid approval window.') from None
    return result


def require_reviewable(data: dict, *, actor: int, cluster: str, source: str, now: datetime) -> None:
    if (
        data.get('requester') == actor
        or data.get('reviewer') != actor
        or data.get('cluster') != cluster
        or data.get('source') != source
        or now >= _expiry(data)
    ):
        raise ImportReviewDenied('This SSH import request is no longer reviewable.')


def _binding(connection_id: int, *, lock: bool) -> tuple[str, str]:
    connection = get_enrollment_connection(connection_id)
    if connection is None:
        raise ImportReviewDenied('Choose a reviewed development Kubespray connection.')
    if lock:
        db.session.refresh(connection, with_for_update={'of': IntegrationInstance})
    if (
        not is_source_only_inventory_preparation(connection)
        or committed_source_state(connection.metadata_json) != 'checked'
    ):
        raise ImportReviewDenied('Choose a reviewed development Kubespray connection.')
    query = select(OpenBaoInstance.cluster_id).where(
        OpenBaoInstance.ownership == 'internal', OpenBaoInstance.internal_slot == 'bundled'
    )
    cluster = db.session.scalar(query.with_for_update(of=OpenBaoInstance) if lock else query)
    if not cluster:
        raise ImportReviewDenied('The bundled OpenBao target is not available.')
    return str(cluster), SOURCE_CANDIDATE_SHA


def _latest(connection_id: int) -> AuditEvent | None:
    return (
        AuditEvent.query.filter_by(target_type=_TARGET, target_id=str(connection_id))
        .order_by(AuditEvent.id.desc())
        .populate_existing()
        .first()
    )


def _actor(user_id: int, *, lock: bool) -> User:
    if lock and not lock_explicit_permissions(user_id, _PERMISSIONS):
        raise ImportReviewDenied('The current account cannot review SSH import.')
    user = db.session.get(User, user_id, populate_existing=True, with_for_update={'of': User} if lock else None)
    if user is None or not user.is_active or user.auth_source != 'database':
        raise ImportReviewDenied('An active local KAORI account is required.')
    return user


def ssh_import_review_status(connection_id: int, *, actor_id: int) -> str | None:
    """Read the scoped UI review state only; it is never a broker grant or receipt."""
    event = _latest(connection_id)
    if event is None or event.action not in {_REQUESTED, _APPROVED}:
        return None
    data = event.metadata_json or {}
    if actor_id not in (data.get('requester'), data.get('reviewer')) or data.get('provider_write') is not False:
        return None
    try:
        cluster, source = _binding(connection_id, lock=False)
        maker = _actor(data['requester'], lock=False)
        reviewer = _actor(data['reviewer'], lock=False)
        if (
            not is_local_break_glass(reviewer)
            or reviewer.username != 'super'
            or maker.role_id != data.get('maker_role')
            or reviewer.role_id != data.get('reviewer_role')
            or event.actor_user_id != (reviewer.id if event.action == _APPROVED else maker.id)
        ):
            return None
        now = datetime.now(UTC)
        expires = _expiry(data)
        if maker.id == reviewer.id or data.get('cluster') != cluster or data.get('source') != source:
            return None
        if now >= expires:
            return 'expired'
    except (ImportReviewDenied, KeyError):
        return None
    return 'approved' if event.action == _APPROVED else 'pending'


def _notice(actor: User, recipient_id: int, event: AuditEvent, *, pending: bool) -> None:
    target_id = event.target_id
    if pending and not isinstance(target_id, str):
        raise ImportReviewDenied('The SSH import review target is not qualified.')
    action = (
        url_for(
            'platform_operations.infrastructure_automation_hosts.ssh_import_review',
            connection_id=int(target_id),
            review_id=event.id,
        )
        if pending and isinstance(target_id, str)
        else None
    )
    persist_notification(
        user_id=recipient_id,
        event_type=_PENDING_NOTIFICATION if pending else 'automation_ssh_import_review_approved',
        status='info' if pending else 'success',
        title='Review SSH import request' if pending else 'SSH import review approved',
        message=(
            'Review the public key fingerprint for the selected lab connection.'
            if pending
            else 'The request was approved. OpenBao import has not been performed.'
        ),
        action_url=action,
        evidence=NotificationPersistenceEvidence(
            actor=actor_snapshot_for_user(actor), metadata={'ssh_import_event_id': event.id}
        ),
        commit=False,
    )


def request_import_review(connection_id: int, *, actor_id: int, public_key: str) -> None:
    fingerprint = public_fingerprint(public_key)
    begin_security_review_transaction()
    cluster, source = _binding(connection_id, lock=True)
    actor = _actor(actor_id, lock=True)
    candidates = db.session.scalars(
        select(User.id)
        .where(
            User.id != actor_id,
            User.username == 'super',
            User.is_super_admin.is_(True),
            User.auth_source == 'database',
            User.account_is_active.is_(True),
            User.deleted_at.is_(None),
        )
        .limit(2)
    ).all()
    if len(candidates) != 1:
        raise ImportReviewDenied('An independent Super Admin account named super is required.')
    reviewer = _actor(candidates[0], lock=True)
    if not is_local_break_glass(reviewer) or reviewer.username != 'super':
        raise ImportReviewDenied('An independent Super Admin account named super is required.')
    now = datetime.now(UTC)
    previous = _latest(connection_id)
    if previous is not None and now < _expiry(previous.metadata_json or {}):
        raise ImportReviewDenied('This connection already has a current SSH import review.')
    event = AuditEvent(
        target_type=_TARGET,
        target_id=str(connection_id),
        action=_REQUESTED,
        actor_user_id=actor.id,
        summary='Requested review of an SSH public key fingerprint. No import occurred.',
        metadata_json={
            'requester': actor.id,
            'reviewer': candidates[0],
            'cluster': cluster,
            'source': source,
            'fingerprint': fingerprint,
            'maker_role': actor.role_id,
            'reviewer_role': reviewer.role_id,
            'expires': (now + timedelta(minutes=15)).isoformat(),
            'provider_write': False,
        },
    )
    db.session.add(event)
    db.session.flush()
    _notice(actor, candidates[0], event, pending=True)
    db.session.commit()


def _reviewable_import(connection_id, review_id, *, actor_id, lock):
    actor = _actor(actor_id, lock=lock)
    if not is_local_break_glass(actor) or actor.username != 'super':
        raise ImportReviewDenied('Only the assigned independent Super Admin can decide this request.')
    cluster, source = _binding(connection_id, lock=lock)
    event = _latest(connection_id)
    if event is None or event.id != review_id or event.action != _REQUESTED:
        raise ImportReviewDenied('This request was already decided or replaced.')
    data = event.metadata_json or {}
    if (
        type(data) is not dict
        or set(data)
        != {
            'requester',
            'reviewer',
            'cluster',
            'source',
            'fingerprint',
            'maker_role',
            'reviewer_role',
            'expires',
            'provider_write',
        }
        or data.get('provider_write') is not False
        or event.actor_user_id != data.get('requester')
        or not isinstance(data.get('fingerprint'), str)
        or re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', data['fingerprint']) is None
    ):
        raise ImportReviewDenied('Unexpected import authorization.')
    if any(
        type(data.get(k)) is not int or data[k] <= 0 for k in ('requester', 'reviewer', 'maker_role', 'reviewer_role')
    ):
        raise ImportReviewDenied('Unexpected import authorization.')
    encoded = data['fingerprint'][7:]
    try:
        decoded = base64.b64decode(encoded + '=', validate=True)
        if len(decoded) != 32 or base64.b64encode(decoded).decode('ascii').rstrip('=') != encoded:
            raise ValueError
    except (TypeError, ValueError):
        raise ImportReviewDenied('Invalid public fingerprint.') from None
    require_reviewable(data, actor=actor_id, cluster=cluster, source=source, now=datetime.now(UTC))
    maker = _actor(data['requester'], lock=lock)
    if maker.role_id != data.get('maker_role') or actor.role_id != data.get('reviewer_role'):
        raise ImportReviewDenied('Request a new review after a role change.')
    guard = payload_fingerprint(
        {
            'schema': 'kaori.ssh_import_review_confirmation.v1',
            'connection_id': connection_id,
            'review_id': review_id,
            'actor_id': actor_id,
            'request': data,
        }
    )
    return actor, maker, event, data, guard


def read_import_confirmation(connection_id: int, review_id: int, actor: User) -> dict | None:
    """Read exact pending public review in a rollback-only canonical transaction."""
    session = db.session()
    if session.new or session.dirty or session.deleted:
        return None
    if not (
        local_security_review_enabled()
        and actor.is_authenticated
        and actor.is_active
        and is_local_break_glass(actor)
        and actor.username == 'super'
        and type(connection_id) is int
        and 0 < connection_id < 10**9
        and type(review_id) is int
        and 0 < review_id < 10**18
        and all(actor.has_permission(key) for key in _PERMISSIONS)
    ):
        return None
    actor_id = int(actor.id)
    db.session.rollback()
    try:
        begin_security_review_transaction()
        _, maker, _, data, guard = _reviewable_import(connection_id, review_id, actor_id=actor_id, lock=True)
        return {
            'fingerprint': data['fingerprint'],
            'requester': maker.username,
            'expires': data['expires'],
            'guard': guard,
        }
    except (ImportReviewDenied, AutomationSecurityReviewDenied, SQLAlchemyError, ValueError, TypeError, KeyError):
        return None
    finally:
        db.session.rollback()


def import_confirmation_ref(connection_id: int, review_id: int, actor: User) -> str | None:
    review = read_import_confirmation(connection_id, review_id, actor)
    return review['guard'] if review else None


def review_import(
    connection_id: int, review_id: int, *, actor_id: int, approve: bool = False, expected_guard: str | None = None
) -> dict:
    if approve:
        begin_security_review_transaction()
    actor, maker, event, data, guard = _reviewable_import(connection_id, review_id, actor_id=actor_id, lock=approve)
    if expected_guard is not None and (
        not isinstance(expected_guard, str) or not compare_digest(guard, expected_guard)
    ):
        raise ImportReviewDenied('The SSH import review changed.')
    if approve:
        decision = AuditEvent(
            target_type=_TARGET,
            target_id=str(connection_id),
            action=_APPROVED,
            actor_user_id=actor_id,
            summary='Super Admin approved review of the SSH fingerprint. No import occurred.',
            metadata_json={**data, 'request_event_id': event.id, 'provider_write': False},
        )
        db.session.add(decision)
        inbox_url = url_for(
            'platform_operations.infrastructure_automation_hosts.ssh_import_review',
            connection_id=connection_id,
            review_id=review_id,
        )
        for item in Notification.query.filter_by(
            user_id=actor_id,
            event_type=_PENDING_NOTIFICATION,
            action_url=inbox_url,
        ).all():
            item.deck_visible = False
            item.read_at = datetime.now(UTC)
        db.session.flush()
        _notice(actor, maker.id, decision, pending=False)
        db.session.commit()
    return {'fingerprint': data['fingerprint'], 'requester': maker.username, 'expires': data['expires']}


def approved_broker_handoff(connection_id: int, *, fingerprint: str, now: datetime) -> dict:
    """Read the exact current UI approval; this does not grant a broker import."""
    try:
        if type(connection_id) is not int or connection_id <= 0 or now.utcoffset() != timedelta(0):
            raise ValueError()
        cluster, source = _binding(connection_id, lock=True)
        event = _latest(connection_id)
        if event is None or event.action != _APPROVED or not isinstance(event.metadata_json, dict):
            raise ValueError()
        data = dict(event.metadata_json)
        request_id = data.pop('request_event_id')
        maker_id, reviewer_id = data['requester'], data['reviewer']
        if (
            type(request_id) is not int
            or not 0 < request_id < event.id
            or any(type(value) is not int or value <= 0 for value in (maker_id, reviewer_id))
            or event.actor_user_id != reviewer_id
            or data.get('provider_write') is not False
            or not isinstance(fingerprint, str)
            or not isinstance(data.get('fingerprint'), str)
            or data['fingerprint'] != fingerprint
        ):
            raise ValueError()
        require_reviewable(data, actor=reviewer_id, cluster=cluster, source=source, now=now)
        original = db.session.get(AuditEvent, request_id, populate_existing=True, with_for_update=True)
        if (
            original is None
            or original.target_type != _TARGET
            or original.target_id != str(connection_id)
            or original.action != _REQUESTED
            or original.actor_user_id != maker_id
            or original.metadata_json != data
        ):
            raise ValueError()
        actors = {user_id: _actor(user_id, lock=True) for user_id in sorted({maker_id, reviewer_id})}
        maker, reviewer = actors[maker_id], actors[reviewer_id]
        if (
            maker.role_id != data.get('maker_role')
            or reviewer.role_id != data.get('reviewer_role')
            or reviewer.username != 'super'
            or not is_local_break_glass(reviewer)
        ):
            raise ValueError()
        return {
            'connection': connection_id,
            'request_event': request_id,
            'approval_event': event.id,
            'requester': maker.username,
            'checker': reviewer.username,
            'fingerprint': fingerprint,
            'cluster': cluster,
            'source': source,
            'expires': data['expires'],
            'provider_write': False,
        }
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ImportReviewDenied('No current SSH import approval matches this key and deployment.') from None
    finally:
        db.session.rollback()
