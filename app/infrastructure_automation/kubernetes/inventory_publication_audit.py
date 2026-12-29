"""Append-only local inventory review. Does not start work or contact OpenBao."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from flask import url_for
from sqlalchemy import select, text
from sqlalchemy.orm import load_only

from app.access.scope_policy import lock_explicit_permissions
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publication_review import (
    InventoryPublicationRequest,
    InventoryPublicationReview,
    InventoryPublicationReviewDenied,
    approve_inventory_publication_request,
    make_inventory_publication_request,
)
from app.infrastructure_automation.kubernetes.inventory_store import (
    LocalInventoryStoreIntent,
    reference_and_topology_for_inventory_review,
    reference_for_inventory_review,
)
from app.infrastructure_automation.security_review import (
    begin_security_review_transaction,
    local_security_review_enabled,
)
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.notification import Notification
from app.models.rbac import Permission, Role, RolePermission
from app.models.user import User
from app.platform_operations.notifications.actors import actor_snapshot_for_user
from app.platform_operations.notifications.writer import NotificationPersistenceEvidence, persist_notification
from app.security.inventory_reviewer_locks import reviewer_lock_inventory_review, uses_reviewer_lock_boundary

_TARGET = 'automation_inventory_publication_review'
_REQUESTED = 'automation.inventory.publication_requested'
_REVIEWED = 'automation.inventory.publication_reviewed'
_PERMISSIONS = {'integrations.manage', 'inventory.view'}
_AUDIT_OBSERVATION = load_only(
    AuditEvent.id,
    AuditEvent.actor_user_id,
    AuditEvent.target_type,
    AuditEvent.target_id,
    AuditEvent.action,
    AuditEvent.metadata_json,
)


def _deny() -> InventoryPublicationReviewDenied:
    return InventoryPublicationReviewDenied('Inventory review could not be recorded for the current snapshot.')


def _current_actor(actor_id: int) -> User:
    if type(actor_id) is not int or actor_id <= 0 or not lock_explicit_permissions(actor_id, _PERMISSIONS):
        raise _deny()
    # User eagerly loads its optional role; PostgreSQL may only lock the user here.
    actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
    if actor is None or not actor.is_active:
        raise _deny()
    return actor


@dataclass(frozen=True, slots=True)
class _ObservedActor:
    role_id: int
    auth_source: str
    is_super_admin: bool


def _actor_scope(actor: User | _ObservedActor) -> list[Any]:
    return [actor.role_id, actor.auth_source, bool(actor.is_super_admin)]


def _latest(connection_id: int, *, lock: bool = True) -> AuditEvent | None:
    query = (
        AuditEvent.query.filter_by(target_type=_TARGET, target_id=str(connection_id))
        .order_by(AuditEvent.id.desc())
        .populate_existing()
    )
    if lock and uses_reviewer_lock_boundary():
        event_id = reviewer_lock_inventory_review(connection_id)
        return query.filter(AuditEvent.id == event_id).one_or_none() if event_id is not None else None
    return (query.with_for_update() if lock else query.options(_AUDIT_OBSERVATION)).first()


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


def _assigned_reviewer_id(requester_id: int) -> int | None:
    # With no explicit assignee, only an unambiguous independent reviewer qualifies.
    ids = db.session.scalars(
        select(User.id)
        .where(
            User.id != requester_id,
            User.account_is_active.is_(True),
            User.deleted_at.is_(None),
            User.is_super_admin.is_(True),
            User.auth_source == 'database',
        )
        .order_by(User.id)
        .limit(2)
    ).all()
    return ids[0] if len(ids) == 1 else None


def _notify_inventory_review(
    event: AuditEvent, *, actor: User, recipient_id: int, pending: bool, connection_id: int
) -> None:
    db.session.flush()
    persist_notification(
        user_id=recipient_id,
        event_type='automation_inventory_review_pending' if pending else 'automation_inventory_review_completed',
        status='info' if pending else 'success',
        title='Review inventory configuration' if pending else 'Inventory review recorded',
        message=(
            'Open the saved inventory snapshot for independent review.'
            if pending
            else 'Your snapshot was reviewed. Inventory publication and provisioning are still separate.'
        ),
        action_url=(
            url_for(
                'platform_operations.infrastructure_automation.index',
                tab='inventory',
                connection_id=connection_id,
                review_event=event.id,
            )
            if pending
            else None
        ),
        evidence=NotificationPersistenceEvidence(
            metadata={'inventory_review_event_id': event.id}, actor=actor_snapshot_for_user(actor)
        ),
        commit=False,
    )


def pending_inventory_review_inputs(
    connection_id: int, *, viewer_id: int, expected_event_id: int | None = None
) -> tuple[str, str, str] | None:
    """Read only non-secret review inputs for an independent current local Super Admin."""
    viewer = _read_actor(viewer_id)
    if viewer is None or viewer.auth_source != 'database' or viewer.is_super_admin is not True:
        return None
    event = _latest(connection_id, lock=False)
    if event is None or event.action != _REQUESTED or event.actor_user_id == viewer_id:
        return None
    record = event.metadata_json or {}
    if (
        (expected_event_id is not None and event.id != expected_event_id)
        or record.get('state') != 'pending'
        or record.get('requester_id') != event.actor_user_id
        or (
            'assigned_reviewer_id' in record
            and (record['assigned_reviewer_id'] != viewer_id or record.get('reviewer_access') != _actor_scope(viewer))
        )
    ):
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


def inventory_review_status_inputs(connection_id: int, *, viewer_id: int) -> tuple[int, str, str] | None:
    """Retrieve snapshot inputs only for its maker or a current local Super Admin."""
    event = _latest(connection_id, lock=False)
    if event is None or event.action not in (_REQUESTED, _REVIEWED):
        return None
    record = event.metadata_json
    if not isinstance(record, dict):
        return None
    maker_id = record.get('requester_id')
    viewer = _read_actor(viewer_id)
    if (
        type(maker_id) is not int
        or maker_id <= 0
        or viewer is None
        or (viewer_id != maker_id and not (viewer.auth_source == 'database' and viewer.is_super_admin is True))
    ):
        return None
    pod_cidr, service_cidr = record.get('pod_cidr'), record.get('service_cidr')
    if not isinstance(pod_cidr, str) or not 1 <= len(pod_cidr) <= 18:
        return None
    if not isinstance(service_cidr, str) or not 1 <= len(service_cidr) <= 18:
        return None
    return event.id, pod_cidr, service_cidr


class InventorySnapshotAlreadyVerified(InventoryPublicationReviewDenied):
    """The exact historical published and parser-verified snapshot is intact."""


def _snapshot_already_verified(intent: LocalInventoryStoreIntent, reference: InventoryStoreReference) -> bool:
    """Read the committed historical projection, not a new publication or lease."""
    from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review

    connection = db.session.get(IntegrationInstance, intent.connection_id, populate_existing=True)
    if connection is None or reference.connection_id != connection.id:
        return False
    receipt = committed_inventory_receipt_review(connection)
    return (
        receipt.state == 'historical_aligned'
        and receipt.parser_verified is True
        and receipt.execution_authorized is False
        and receipt.fingerprint == reference.fingerprint
    )


def inventory_review_status(
    intent: LocalInventoryStoreIntent, *, viewer_id: int, expected_event_id: int | None = None
) -> str | None:
    """Expose a read-only status to its requester or a current local Super Admin."""
    event = _latest(intent.connection_id, lock=False)
    if event is None or event.action not in (_REQUESTED, _REVIEWED):
        return None
    if expected_event_id is not None and event.id != expected_event_id:
        return 'changed'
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
    expired = now >= expires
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
        return 'expired' if expired else 'changed'
    if event.action == _REQUESTED and record.get('state') == 'pending' and event.actor_user_id == maker_id:
        return 'expired' if expired else 'pending'
    reviewer_id = record.get('reviewer_id')
    if (
        event.action == _REVIEWED
        and record.get('state') == 'reviewed'
        and type(reviewer_id) is int
        and (reviewer_id != maker_id and reviewer_id == event.actor_user_id)
    ):
        reviewer = viewer if viewer_id == reviewer_id else _read_actor(reviewer_id)
        if reviewer is not None and reviewer.is_super_admin is True and reviewer.auth_source == 'database':
            if _snapshot_already_verified(intent, reference):
                return 'verified'
            return 'expired' if expired else 'reviewed'
    return 'changed'


def inventory_maker_confirmation_context(
    intent: LocalInventoryStoreIntent, *, actor_id: int, generation: int, expected_snapshot: str
) -> dict[str, Any]:
    """Derive the same locked maker eligibility as the request writer without writes."""
    reference, control_planes, workers = reference_and_topology_for_inventory_review(intent)
    reviewer_id = _assigned_reviewer_id(actor_id)
    if reviewer_id is None or reviewer_id == actor_id or reference.fingerprint != expected_snapshot:
        raise _deny()
    actors = {user_id: _current_actor(user_id) for user_id in sorted({actor_id, reviewer_id})}
    maker, reviewer = actors[actor_id], actors[reviewer_id]
    if (
        maker.auth_source != 'database'
        or maker.auth_session_version != generation
        or reviewer.auth_source != 'database'
        or reviewer.is_super_admin is not True
    ):
        raise _deny()
    event = _latest(intent.connection_id)
    if event is not None:
        if event.action not in (_REQUESTED, _REVIEWED):
            raise _deny()
        record = event.metadata_json or {}
        if datetime.now(UTC) < _utc(record.get('expires_at')):
            raise _deny()
        if (
            event.action == _REVIEWED
            and record.get('inventory_fingerprint') == reference.fingerprint
            and _snapshot_already_verified(intent, reference)
        ):
            raise _deny()
    return {
        'actor_id': actor_id,
        'maker_scope': _actor_scope(maker),
        'reviewer_id': reviewer_id,
        'reviewer_scope': _actor_scope(reviewer),
        'connection_id': intent.connection_id,
        'snapshot': reference.fingerprint,
        'previous_event': event.id if event is not None else None,
        'previous_record': event.metadata_json if event is not None else None,
        'preview': {'control_planes': control_planes, 'workers': workers},
    }


def record_inventory_review_request(
    intent: LocalInventoryStoreIntent, *, actor_id: int, expected_snapshot: str
) -> dict[str, Any]:
    """Append an exact pending request; the authenticated caller supplies its own actor ID."""
    committed = False
    try:
        begin_security_review_transaction()
        reference = reference_for_inventory_review(intent)
        reviewer_id = _assigned_reviewer_id(actor_id)
        if reviewer_id is None or reviewer_id == actor_id:
            raise _deny()
        actors = {user_id: _current_actor(user_id) for user_id in sorted({actor_id, reviewer_id})}
        actor, reviewer = actors[actor_id], actors[reviewer_id]
        if reviewer.auth_source != 'database' or reviewer.is_super_admin is not True:
            raise _deny()
        now = datetime.now(UTC)
        if reference.fingerprint != expected_snapshot:
            raise _deny()
        event = _latest(intent.connection_id)
        if (
            event is not None
            and event.action == _REVIEWED
            and isinstance(event.metadata_json, dict)
            and event.metadata_json.get('inventory_fingerprint') == reference.fingerprint
            and _snapshot_already_verified(intent, reference)
        ):
            raise InventorySnapshotAlreadyVerified('The exact inventory snapshot is already published and verified.')
        if event is not None and (
            event.action not in (_REQUESTED, _REVIEWED) or now < _utc((event.metadata_json or {}).get('expires_at'))
        ):
            raise _deny()
        request = make_inventory_publication_request(reference, requester_id=actor_id, now=now)
        record = {
            'state': 'pending',
            'requester_id': actor_id,
            'requester_access': _actor_scope(actor),
            'assigned_reviewer_id': reviewer_id,
            'reviewer_access': _actor_scope(reviewer),
            'request_fingerprint': request.fingerprint,
            'inventory_fingerprint': reference.fingerprint,
            'pod_cidr': intent.pod_cidr,
            'service_cidr': intent.service_cidr,
            'requested_at': request.requested_at.isoformat(),
            'expires_at': request.expires_at.isoformat(),
            'publication_authorized': False,
            'execution_authorized': False,
        }
        audit = AuditEvent(
            actor_user_id=actor_id,
            target_type=_TARGET,
            target_id=str(intent.connection_id),
            action=_REQUESTED,
            summary='Requested independent review of an exact inventory snapshot.',
            metadata_json=record,
        )
        db.session.add(audit)
        _notify_inventory_review(
            audit, actor=actor, recipient_id=reviewer_id, pending=True, connection_id=intent.connection_id
        )
        db.session.commit()
        committed = True
        return record
    finally:
        if not committed:
            db.session.rollback()


def _stage_inventory_review_decision(
    intent: LocalInventoryStoreIntent,
    *,
    actor_id: int,
    expected_request: str,
    expected_request_event_id: int | None = None,
) -> dict[str, Any]:
    """Stage the canonical decision and notice in the caller's authorized transaction.

    The caller must establish the review transaction and commit before treating
    the allocated event ID as durable. This function never grants publication.
    """
    reference = reference_for_inventory_review(intent)
    event = _latest(intent.connection_id)
    if event is None or event.action != _REQUESTED:
        raise _deny()
    if expected_request_event_id is not None and (
        type(expected_request_event_id) is not int
        or expected_request_event_id < 1
        or event.id != expected_request_event_id
    ):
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
    if _actor_scope(actors[maker_id]) != pending.get('requester_access') or (
        'assigned_reviewer_id' in pending
        and (pending['assigned_reviewer_id'] != actor_id or pending.get('reviewer_access') != _actor_scope(checker))
    ):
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
    audit = AuditEvent(
        actor_user_id=actor_id,
        target_type=_TARGET,
        target_id=str(intent.connection_id),
        action=_REVIEWED,
        summary='Reviewed exact inventory snapshot; publication remains disabled.',
        metadata_json=record,
    )
    db.session.add(audit)
    _notify_inventory_review(
        audit, actor=checker, recipient_id=maker_id, pending=False, connection_id=intent.connection_id
    )
    return {**record, 'review_event_id': audit.id}


def record_inventory_review_decision(
    intent: LocalInventoryStoreIntent, *, actor_id: int, expected_request: str
) -> dict[str, Any]:
    """Append an independent local Super Admin decision and return its committed event ID."""
    committed = False
    try:
        begin_security_review_transaction()
        decision = _stage_inventory_review_decision(intent, actor_id=actor_id, expected_request=expected_request)
        db.session.commit()
        committed = True
        return decision
    finally:
        if not committed:
            db.session.rollback()


def load_inventory_publication_approval(
    reference: InventoryStoreReference,
    *,
    requester_id: int,
    expected_review_id: int,
    now: datetime,
    expected_request_event_id: int | None = None,
) -> tuple[InventoryPublicationRequest, InventoryPublicationReview]:
    """Resolve a current approval under the caller's canonical connection lock.

    This neither grants provider access nor consumes an approval. Keep the
    transaction and actor locks through the caller's bounded publication.
    """
    return _resolve_committed_inventory_approval(
        reference,
        requester_id=requester_id,
        expected_review_id=expected_review_id,
        expected_request_event_id=expected_request_event_id,
        now=now,
        lock=True,
    )


def observe_committed_inventory_approval(
    reference: InventoryStoreReference,
    *,
    requester_id: int,
    expected_review_id: int,
    expected_request_event_id: int,
    now: datetime,
) -> tuple[InventoryPublicationRequest, InventoryPublicationReview]:
    """Observe exact correlation in the caller's consistent read-only snapshot.

    Not a publication capability. The writer must independently take its
    existing locks and repeat its checks before any provider operation.
    """
    session = db.session()
    if (
        type(expected_request_event_id) is not int
        or expected_request_event_id <= 0
        or not session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or db.engine.dialect.name != 'postgresql'
        or session.execute(text('SHOW transaction_read_only')).scalar_one() != 'on'
        or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'repeatable read'
    ):
        raise _deny()
    return _resolve_committed_inventory_approval(
        reference,
        requester_id=requester_id,
        expected_review_id=expected_review_id,
        expected_request_event_id=expected_request_event_id,
        now=now,
        lock=False,
    )


def _observe_review_actor(actor_id: int) -> _ObservedActor:
    # A scalar projection prevents ORM relationship loading and does not
    # require the receiver to read credentials or external identity data.
    actor = db.session.execute(
        select(User.role_id, User.auth_source, User.is_super_admin)
        .join(Role, Role.id == User.role_id)
        .where(
            User.id == actor_id, User.account_is_active.is_(True), User.deleted_at.is_(None), Role.is_active.is_(True)
        )
    ).one_or_none()
    if actor is None or actor.role_id is None:
        raise _deny()
    keys = set(
        db.session.scalars(
            select(Permission.key)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .where(RolePermission.role_id == actor.role_id, Permission.key.in_(_PERMISSIONS))
        )
    )
    if keys != _PERMISSIONS:
        raise _deny()
    return _ObservedActor(actor.role_id, actor.auth_source, actor.is_super_admin)


def _resolve_committed_inventory_approval(
    reference: InventoryStoreReference,
    *,
    requester_id: int,
    expected_review_id: int,
    expected_request_event_id: int | None,
    now: datetime,
    lock: bool,
) -> tuple[InventoryPublicationRequest, InventoryPublicationReview]:
    if (
        type(requester_id) is not int
        or requester_id < 1
        or type(expected_review_id) is not int
        or expected_review_id < 1
        or (
            expected_request_event_id is not None
            and (type(expected_request_event_id) is not int or not 0 < expected_request_event_id < expected_review_id)
        )
        or not isinstance(now, datetime)
        or now.utcoffset() != timedelta(0)
    ):
        raise _deny()
    event = _latest(reference.connection_id) if lock else _latest(reference.connection_id, lock=False)
    if event is None or event.id != expected_review_id or event.action != _REVIEWED:
        raise _deny()
    data = event.metadata_json
    if not isinstance(data, dict):
        raise _deny()
    reviewer_id = data.get('reviewer_id')
    original_id = data.get('request_event_id')
    if (
        type(reviewer_id) is not int
        or reviewer_id < 1
        or reviewer_id == requester_id
        or reviewer_id != event.actor_user_id
        or data.get('assigned_reviewer_id') != reviewer_id
        or type(original_id) is not int
        or not 0 < original_id < event.id
        or (expected_request_event_id is not None and original_id != expected_request_event_id)
        or data.get('requester_id') != requester_id
        or data.get('state') != 'reviewed'
        or data.get('inventory_fingerprint') != reference.fingerprint
        or data.get('publication_authorized') is not False
        or data.get('execution_authorized') is not False
    ):
        raise _deny()
    if lock:
        original = db.session.get(AuditEvent, original_id, populate_existing=True, with_for_update=True)
    else:
        original = db.session.get(AuditEvent, original_id, populate_existing=True, options=(_AUDIT_OBSERVATION,))

    requested_data = {
        key: value for key, value in data.items() if key not in {'reviewer_id', 'reviewed_at', 'request_event_id'}
    }
    requested_data['state'] = 'pending'
    if (
        original is None
        or original.target_type != _TARGET
        or original.target_id != str(reference.connection_id)
        or original.action != _REQUESTED
        or original.actor_user_id != requester_id
        or original.metadata_json != requested_data
    ):
        raise _deny()
    read_actor = _current_actor if lock else _observe_review_actor
    actors = {user_id: read_actor(user_id) for user_id in sorted({requester_id, reviewer_id})}
    maker, checker = actors[requester_id], actors[reviewer_id]
    if _actor_scope(maker) != data.get('requester_access') or _actor_scope(checker) != data.get('reviewer_access'):
        raise _deny()
    requested_at = _utc(data.get('requested_at'))
    reviewed_at = _utc(data.get('reviewed_at'))
    expires_at = _utc(data.get('expires_at'))
    request = make_inventory_publication_request(reference, requester_id=requester_id, now=requested_at)
    if (
        request.fingerprint != data.get('request_fingerprint')
        or request.expires_at != expires_at
        or not requested_at <= reviewed_at <= now < expires_at
    ):
        raise _deny()
    review = approve_inventory_publication_request(
        request,
        current_reference=reference,
        reviewer_id=reviewer_id,
        reviewer_is_super_admin=checker.is_super_admin is True and checker.auth_source == 'database',
        now=reviewed_at,
    )
    return request, review


def dispatch_inventory_approval(
    connection_id: int, *, requester_id: int, expected_review_id: int, now: datetime
) -> tuple[str, str, str, datetime]:
    """Read the exact candidate fields; caller must still run locked approval checks."""
    event = _latest(connection_id, lock=False)
    if event is None or event.id != expected_review_id or event.action != _REVIEWED:
        raise _deny()
    data = event.metadata_json
    if (
        not isinstance(data, dict)
        or data.get('state') != 'reviewed'
        or data.get('requester_id') != requester_id
        or data.get('publication_authorized') is not False
        or data.get('execution_authorized') is not False
    ):
        raise _deny()
    expiry = _utc(data.get('expires_at'))
    fingerprint = data.get('inventory_fingerprint')
    pod, service = data.get('pod_cidr'), data.get('service_cidr')
    if (
        not _utc(data.get('reviewed_at')) <= now < expiry
        or not isinstance(fingerprint, str)
        or re.fullmatch(r'[a-f0-9]{64}', fingerprint) is None
        or not isinstance(pod, str)
        or not 1 <= len(pod) <= 18
        or not isinstance(service, str)
        or not 1 <= len(service) <= 18
    ):
        raise _deny()
    return fingerprint, pod, service, expiry


def _closed_notice(title: str, message: str, *, reviewed: bool = False) -> dict[str, Any]:
    return {
        'title': title,
        'message': message,
        'status': 'success' if reviewed else 'warning',
        'status_label': 'Reviewed' if reviewed else 'Action closed',
        'action_url': None,
    }


def project_inventory_review_notification(notification: Notification) -> dict[str, Any] | None:
    """Keep Inbox history but close actions no longer valid in this local workflow."""
    pending_notice = notification.event_type == 'automation_inventory_review_pending'
    if not pending_notice and notification.event_type != 'automation_inventory_review_completed':
        return None
    unavailable = _closed_notice('Inventory review unavailable', 'This item no longer has a review action.')
    event_id = (notification.metadata_json or {}).get('inventory_review_event_id')
    if not local_security_review_enabled() or type(event_id) is not int or event_id <= 0:
        return unavailable
    event = db.session.get(AuditEvent, event_id)
    if (
        event is None
        or event.action != (_REQUESTED if pending_notice else _REVIEWED)
        or event.target_type != _TARGET
        or not isinstance(event.target_id, str)
        or re.fullmatch(r'[1-9][0-9]{0,17}', event.target_id) is None
    ):
        return unavailable
    record = event.metadata_json or {}
    maker_id, reviewer_id = record.get('requester_id'), record.get('assigned_reviewer_id')
    if (
        type(maker_id) is not int
        or type(reviewer_id) is not int
        or min(maker_id, reviewer_id) <= 0
        or maker_id == reviewer_id
        or notification.user_id != (reviewer_id if pending_notice else maker_id)
    ):
        return unavailable
    current = _latest(int(event.target_id), lock=False)
    if current is None:
        return unavailable
    latest = current.metadata_json or {}
    completed = (
        current.action == _REVIEWED
        and latest.get('state') == 'reviewed'
        and current.actor_user_id == reviewer_id
        and latest.get('requester_id') == maker_id
        and (latest.get('request_event_id') == event.id if pending_notice else current.id == event.id)
    )
    if not completed and (not pending_notice or current.id != event.id or record.get('state') != 'pending'):
        return _closed_notice('Inventory review superseded', 'This item does not open the newer request.')
    try:
        if not _utc(record.get('requested_at')) <= datetime.now(UTC) < _utc(record.get('expires_at')):
            return _closed_notice('Inventory review expired', 'A new review is needed for the current configuration.')
    except InventoryPublicationReviewDenied:
        return unavailable
    maker, reviewer = _read_actor(maker_id), _read_actor(reviewer_id)
    if (
        maker is None
        or reviewer is None
        or reviewer.is_super_admin is not True
        or reviewer.auth_source != 'database'
        or _actor_scope(maker) != record.get('requester_access')
        or _actor_scope(reviewer) != record.get('reviewer_access')
        or not all(actor.has_permission(key) for actor in (maker, reviewer) for key in _PERMISSIONS)
    ):
        return _closed_notice('Inventory review access changed', 'Open the configuration to start a new review.')
    if completed and pending_notice:
        return _closed_notice(
            'Inventory reviewed', 'Review was recorded. No provisioning is authorized.', reviewed=True
        )
    return None
