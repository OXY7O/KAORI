"""Append-only local inventory review. Does not start work or contact OpenBao."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from app.access.scope_policy import lock_explicit_permissions
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.inventory_publication_review import (
    InventoryPublicationReviewDenied,
    approve_inventory_publication_request,
    make_inventory_publication_request,
)
from app.infrastructure_automation.kubernetes.inventory_store import (
    LocalInventoryStoreIntent,
    reference_for_inventory_review,
)
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.models.audit import AuditEvent
from app.models.user import User

_TARGET = 'automation_inventory_publication_review'
_REQUESTED = 'automation.inventory.publication_requested'
_REVIEWED = 'automation.inventory.publication_reviewed'
_PERMISSIONS = {'integrations.manage', 'inventory.view'}


def _deny() -> InventoryPublicationReviewDenied:
    return InventoryPublicationReviewDenied('Inventory review could not be recorded for the current snapshot.')


def _current_actor(actor_id: int) -> User:
    if type(actor_id) is not int or actor_id <= 0 or not lock_explicit_permissions(actor_id, _PERMISSIONS):
        raise _deny()
    actor = db.session.get(User, actor_id, with_for_update=True, populate_existing=True)
    if actor is None or not actor.is_active:
        raise _deny()
    return actor


def _actor_scope(actor: User) -> list[Any]:
    return [actor.role_id, actor.auth_source, bool(actor.is_super_admin)]


def _latest(connection_id: int, *, lock: bool = True) -> AuditEvent | None:
    query = (
        AuditEvent.query.filter_by(target_type=_TARGET, target_id=str(connection_id))
        .order_by(AuditEvent.id.desc())
        .populate_existing()
    )
    return (query.with_for_update() if lock else query).first()


def _utc(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise _deny()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise _deny() from None
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise _deny()
    return parsed


def _read_actor(actor_id: int) -> User | None:
    actor = db.session.get(User, actor_id, populate_existing=True)
    return actor if actor is not None and actor.is_active else None


def pending_inventory_review_inputs(connection_id: int, *, viewer_id: int) -> tuple[str, str, str] | None:
    """Read only non-secret review inputs for an independent current local Super Admin."""
    viewer = _read_actor(viewer_id)
    if viewer is None or viewer.auth_source != 'database' or viewer.is_super_admin is not True:
        return None
    event = _latest(connection_id, lock=False)
    if event is None or event.action != _REQUESTED or event.actor_user_id == viewer_id:
        return None
    record = event.metadata_json or {}
    if record.get('state') != 'pending' or record.get('requester_id') != event.actor_user_id:
        return None
    try:
        if not _utc(record.get('requested_at')) <= datetime.now(UTC) < _utc(record.get('expires_at')):
            return None
    except InventoryPublicationReviewDenied:
        return None
    pod_cidr, service_cidr, fingerprint = (
        record.get('pod_cidr'),
        record.get('service_cidr'),
        record.get('request_fingerprint'),
    )
    if (
        not isinstance(pod_cidr, str)
        or not 1 <= len(pod_cidr) <= 18
        or not isinstance(service_cidr, str)
        or not 1 <= len(service_cidr) <= 18
        or not isinstance(fingerprint, str)
        or re.fullmatch(r'[a-f0-9]{64}', fingerprint) is None
    ):
        return None
    return pod_cidr, service_cidr, fingerprint


def inventory_review_status(intent: LocalInventoryStoreIntent, *, viewer_id: int) -> str | None:
    """Expose a read-only status to its requester or a current local Super Admin."""
    event = _latest(intent.connection_id, lock=False)
    if event is None or event.action not in (_REQUESTED, _REVIEWED):
        return None
    record = event.metadata_json or {}
    maker_id = record.get('requester_id')
    if type(maker_id) is not int or maker_id <= 0:
        return None
    viewer = _read_actor(viewer_id)
    if viewer is None or (
        viewer_id != maker_id and not (viewer.auth_source == 'database' and viewer.is_super_admin is True)
    ):
        return None
    maker = viewer if viewer_id == maker_id else _read_actor(maker_id)
    try:
        expires = _utc(record.get('expires_at'))
        requested_at = _utc(record.get('requested_at'))
        reference = reference_for_inventory_review(intent)
        rebuilt = make_inventory_publication_request(reference, requester_id=maker_id, now=requested_at)
    except InventoryPublicationReviewDenied:
        return 'changed'
    now = datetime.now(UTC)
    if now >= expires:
        return 'expired'
    if (
        now < requested_at
        or maker is None
        or _actor_scope(maker) != record.get('requester_access')
        or rebuilt.fingerprint != record.get('request_fingerprint')
        or rebuilt.expires_at != expires
        or record.get('inventory_fingerprint') != reference.fingerprint
        or record.get('publication_authorized') is not False
        or record.get('execution_authorized') is not False
    ):
        return 'changed'
    if event.action == _REQUESTED and record.get('state') == 'pending' and event.actor_user_id == maker_id:
        return 'pending'
    reviewer_id = record.get('reviewer_id')
    if (
        event.action == _REVIEWED
        and record.get('state') == 'reviewed'
        and type(reviewer_id) is int
        and (reviewer_id != maker_id and reviewer_id == event.actor_user_id)
    ):
        reviewer = viewer if viewer_id == reviewer_id else _read_actor(reviewer_id)
        if reviewer is not None and reviewer.is_super_admin is True and reviewer.auth_source == 'database':
            return 'reviewed'
    return 'changed'


def record_inventory_review_request(
    intent: LocalInventoryStoreIntent, *, actor_id: int, expected_snapshot: str
) -> dict[str, Any]:
    """Append an exact pending request; the authenticated caller supplies its own actor ID."""
    committed = False
    try:
        begin_security_review_transaction()
        reference = reference_for_inventory_review(intent)
        actor = _current_actor(actor_id)
        now = datetime.now(UTC)
        if reference.fingerprint != expected_snapshot:
            raise _deny()
        event = _latest(intent.connection_id)
        if event is not None and (
            event.action not in (_REQUESTED, _REVIEWED) or now < _utc((event.metadata_json or {}).get('expires_at'))
        ):
            raise _deny()
        request = make_inventory_publication_request(reference, requester_id=actor_id, now=now)
        record = {
            'state': 'pending',
            'requester_id': actor_id,
            'requester_access': _actor_scope(actor),
            'request_fingerprint': request.fingerprint,
            'inventory_fingerprint': reference.fingerprint,
            'pod_cidr': intent.pod_cidr,
            'service_cidr': intent.service_cidr,
            'requested_at': request.requested_at.isoformat(),
            'expires_at': request.expires_at.isoformat(),
            'publication_authorized': False,
            'execution_authorized': False,
        }
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(intent.connection_id),
                action=_REQUESTED,
                summary='Requested independent review of an exact inventory snapshot.',
                metadata_json=record,
            )
        )
        db.session.commit()
        committed = True
        return record
    finally:
        if not committed:
            db.session.rollback()


def record_inventory_review_decision(
    intent: LocalInventoryStoreIntent, *, actor_id: int, expected_request: str
) -> dict[str, Any]:
    """Append an independent local Super Admin decision; never publish inventory."""
    committed = False
    try:
        begin_security_review_transaction()
        reference = reference_for_inventory_review(intent)
        event = _latest(intent.connection_id)
        if event is None or event.action != _REQUESTED:
            raise _deny()
        pending = event.metadata_json or {}
        maker_id = pending.get('requester_id')
        if (
            type(maker_id) is not int
            or maker_id == actor_id
            or maker_id != event.actor_user_id
            or pending.get('state') != 'pending'
            or pending.get('request_fingerprint') != expected_request
            or pending.get('inventory_fingerprint') != reference.fingerprint
            or pending.get('publication_authorized') is not False
            or pending.get('execution_authorized') is not False
        ):
            raise _deny()
        actors = {user_id: _current_actor(user_id) for user_id in sorted({actor_id, maker_id})}
        checker = actors[actor_id]
        if _actor_scope(actors[maker_id]) != pending.get('requester_access'):
            raise _deny()
        request = make_inventory_publication_request(
            reference, requester_id=maker_id, now=_utc(pending.get('requested_at'))
        )
        if request.fingerprint != expected_request or request.expires_at != _utc(pending.get('expires_at')):
            raise _deny()
        review = approve_inventory_publication_request(
            request,
            current_reference=reference,
            reviewer_id=actor_id,
            reviewer_is_super_admin=checker.is_super_admin is True and checker.auth_source == 'database',
            now=datetime.now(UTC),
        )
        record = {
            **pending,
            'state': 'reviewed',
            'reviewer_id': review.reviewer_id,
            'reviewed_at': review.reviewed_at.isoformat(),
            'request_event_id': event.id,
            'publication_authorized': False,
            'execution_authorized': False,
        }
        db.session.add(
            AuditEvent(
                actor_user_id=actor_id,
                target_type=_TARGET,
                target_id=str(intent.connection_id),
                action=_REVIEWED,
                summary='Reviewed exact inventory snapshot; publication remains disabled.',
                metadata_json=record,
            )
        )
        db.session.commit()
        committed = True
        return record
    finally:
        if not committed:
            db.session.rollback()
