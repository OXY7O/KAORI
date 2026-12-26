"""X300-style local issuer setup review; never grants credential or Run authority."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from flask import abort, url_for
from sqlalchemy import and_, or_, select

from app.access.scope_policy import CredentialIssuerScope
from app.extensions.db import db
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.notification import Notification
from app.models.user import User
from app.platform_operations.notifications.actors import resolve_operational_actor
from app.platform_operations.notifications.writer import NotificationPersistenceEvidence, persist_notification
from app.secrets_pki.issuer_authority import resolve_deployment_authority

_TARGET = 'automation_issuer_setup_review'
_ACTIONS = {state: f'automation.issuer_setup.{state}' for state in ('pending', 'approved', 'verified')}
_EVENT_TYPES = {state: f'automation_issuer_setup_{state}' for state in _ACTIONS}
_TTL = timedelta(hours=24)
_RESTARTABLE = {'expired', 'access_changed', 'receipt_expired'}


def next_review_status(record, *, now, actors_eligible):
    state = record.get('state')
    if state not in _ACTIONS:
        return 'unavailable'
    if state != 'verified':
        try:
            deadline = datetime.fromisoformat(record.get('expires_at'))
        except (TypeError, ValueError):
            return 'expired'
        if deadline.utcoffset() != timedelta(0) or now >= deadline:
            return 'expired'
    return state if actors_eligible else 'access_changed'


def _actor_snapshot(user):
    return [user.role_id, user.auth_source, bool(user.is_super_admin)]


def _access_matches(user, recorded):
    # Older lab requests included a fourth field for cookie generation. A
    # deliberate sign-out rolls that generation, not the account's authority.
    return isinstance(recorded, list) and len(recorded) in (3, 4) and _actor_snapshot(user) == recorded[:3]


def _participants_current(record, *, lock=False):
    ids = [record.get('requester_id'), record.get('reviewer_id')]
    if any(type(user_id) is not int or user_id <= 0 for user_id in ids) or ids[0] == ids[1]:
        return False
    query = select(User).where(User.id.in_(ids)).order_by(User.id).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update(of=User)
    by_id = {user.id: user for user in db.session.scalars(query)}
    requester, reviewer = (by_id.get(user_id) for user_id in ids)
    boundary = record.get('request_audit_id')
    if type(boundary) is not int or boundary <= 0:
        return False
    role_ids = [str(user.role_id) for user in (requester, reviewer) if user is not None and user.role_id is not None]
    access_changed = (
        db.session.scalar(
            select(AuditEvent.id)
            .where(
                AuditEvent.id > boundary,
                or_(
                    and_(
                        AuditEvent.target_type == 'user',
                        AuditEvent.target_id.in_(str(user_id) for user_id in ids),
                        AuditEvent.action.in_(
                            {
                                'user.updated',
                                'user.activated',
                                'user.deactivated',
                                'user.deleted',
                                'user.password_reset',
                            }
                        ),
                    ),
                    and_(
                        AuditEvent.target_type == 'role',
                        AuditEvent.target_id.in_(role_ids),
                        AuditEvent.action.in_({'role.updated', 'role.deleted'}),
                    ),
                ),
            )
            .limit(1)
        )
        is not None
    )
    return (
        not access_changed
        and requester is not None
        and reviewer is not None
        and requester.is_active
        and requester.has_permission('integrations.manage')
        and _super_admin(reviewer)
        and _access_matches(requester, record.get('requester_access'))
        and _access_matches(reviewer, record.get('reviewer_access'))
    )


def _current_review(event, scope, *, lock=False):
    if event is None:
        return None, None
    record = event.metadata_json or {}
    status = next_review_status(record, now=datetime.now(UTC), actors_eligible=_participants_current(record, lock=lock))
    if status not in ('approved', 'verified'):
        return status, None
    receipt = _matching_receipt(scope, record.get('requester_id'), record.get('reviewer_id'))
    if status == 'verified' and (receipt is None or receipt.evidence_ref != record.get('deployment_evidence_ref')):
        return 'receipt_expired', None
    return status, receipt


def next_setup_state(action, state, actor, requester, reviewer, super_admin, receipt):
    if actor == requester and actor != reviewer and action == 'request' and (state is None or state in _RESTARTABLE):
        return 'pending'
    if actor != reviewer or actor == requester or not super_admin:
        return None
    if action == 'approve' and state == 'pending':
        return 'approved'
    if action == 'verify' and state == 'approved' and receipt:
        return 'verified'
    return None


def local_connection(connection):
    return (
        connection is not None
        and connection.integration_type == 'configuration_automation'
        and connection.provider_key == 'ansible'
        and connection.lifecycle_status == 'active'
        and connection.environment == 'development'
    )


def _super_admin(user):
    return user.is_active and user.is_super_admin and user.auth_source == 'database'


def _reviewer():
    # An ambiguous assignment fails closed. The current X300 has one local Super Admin.
    ids = db.session.scalars(
        select(User.id)
        .where(
            User.account_is_active.is_(True),
            User.deleted_at.is_(None),
            User.is_super_admin.is_(True),
            User.auth_source == 'database',
        )
        .order_by(User.id)
        .limit(2)
    ).all()
    return ids[0] if len(ids) == 1 else None


def _latest(connection_id: int, scope: CredentialIssuerScope):
    return db.session.scalar(
        select(AuditEvent)
        .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == f'{connection_id}:{scope.deployment_ref}')
        .order_by(AuditEvent.id.desc())
        .limit(1)
    )


def _participants(event):
    if event is None:
        return None, None, _reviewer()
    record = event.metadata_json or {}
    return record.get('state'), record.get('requester_id'), record.get('reviewer_id')


def _matching_receipt(scope, requester, reviewer):
    """A valid signature alone cannot satisfy a different approved maker/checker pair."""
    authority = resolve_deployment_authority(scope, now=datetime.now(UTC))
    if authority is None or authority.source_owner_id != requester or authority.checker_id != reviewer:
        return None
    return authority


def setup_review_posture(connection, scope, actor):
    if not local_connection(connection) or not actor.is_active:
        return None
    event = _latest(connection.id, scope)
    _, requester, reviewer = _participants(event)
    state, receipt = _current_review(event, scope)
    if event is not None and actor.id not in (requester, reviewer) and state not in _RESTARTABLE:
        return None
    is_reviewer = actor.id == reviewer and _super_admin(actor)
    next_reviewer = _reviewer() if state in _RESTARTABLE else reviewer
    can_request = (state is None or state in _RESTARTABLE) and next_reviewer is not None and actor.id != next_reviewer
    return {
        'state': state,
        'revision': event.id if event is not None else 0,
        'deployment_ref': scope.deployment_ref,
        'expires_at': (event.metadata_json or {}).get('expires_at') if event is not None else None,
        'can_request': can_request,
        'can_approve': state == 'pending' and is_reviewer and actor.id != requester,
        'can_verify': state == 'approved' and is_reviewer and actor.id != requester,
        'reviewer_missing': next_reviewer is None,
        'receipt_verified': receipt is not None,
    }


def _require_postgresql() -> None:
    if db.session.get_bind().dialect.name != 'postgresql':
        abort(409)


def record_setup_review(*, connection_id, scope, actor_id, action, revision):
    """Serialize transitions and notifications on the non-production connection row."""
    _require_postgresql()
    connection = db.session.get(IntegrationInstance, connection_id, with_for_update=True, populate_existing=True)
    if not local_connection(connection):
        abort(404)
    event = _latest(connection_id, scope)
    _, requester, reviewer = _participants(event)
    if revision != (event.id if event is not None else 0):
        abort(409)
    state, authority = _current_review(event, scope, lock=True)
    if action == 'request' and (state is None or state in _RESTARTABLE):
        requester, reviewer = actor_id, _reviewer()
    if reviewer is None:
        abort(409)
    ids = sorted({user_id for user_id in (actor_id, requester, reviewer) if type(user_id) is int})
    actors = {
        user.id: user
        for user in db.session.scalars(
            select(User)
            .where(User.id.in_(ids))
            .order_by(User.id)
            .with_for_update(of=User)
            .execution_options(populate_existing=True)
        )
    }
    actor = actors.get(actor_id)
    if actor is None or not actor.is_active or not actor.has_permission('integrations.manage'):
        abort(403)
    selected_reviewer = actors.get(reviewer)
    if selected_reviewer is None or not _super_admin(selected_reviewer):
        abort(409)
    if action != 'request' and (actor_id != reviewer or not _super_admin(actor) or actor_id == requester):
        abort(403)
    if action == 'request' and actor_id == reviewer:
        abort(403)
    next_state = next_setup_state(
        action, state, actor_id, requester, reviewer, _super_admin(actor), authority is not None
    )
    if next_state is None:
        abort(409)
    if action == 'request':
        metadata = {
            'request_id': uuid4().hex,
            'requester_access': _actor_snapshot(actor),
            'reviewer_access': _actor_snapshot(selected_reviewer),
            'expires_at': (datetime.now(UTC) + _TTL).isoformat(),
        }
    else:
        if event is None:
            abort(409)
        metadata = dict(event.metadata_json or {})
    metadata.update(
        state=next_state,
        requester_id=requester,
        reviewer_id=reviewer,
        deployment_ref=scope.deployment_ref,
    )
    if next_state == 'verified' and authority is not None:
        metadata['deployment_evidence_ref'] = authority.evidence_ref
    audit = AuditEvent(
        actor_user_id=actor_id,
        target_type=_TARGET,
        target_id=f'{connection_id}:{scope.deployment_ref}',
        action=_ACTIONS[next_state],
        summary=f'Local OpenBao issuer setup: {next_state}',
        metadata_json=metadata,
    )
    db.session.add(audit)
    db.session.flush()
    if action == 'request':
        audit.metadata_json = {**metadata, 'request_audit_id': audit.id}
    title, message = {
        'pending': (
            'Review OpenBao issuer setup',
            'Open OpenBao Issuer Setup under Readiness Gates to review the request.',
        ),
        'approved': (
            'OpenBao setup request approved',
            'The deployment receipt still needs to be signed, installed and verified.',
        ),
        'verified': (
            'OpenBao deployment receipt verified',
            'The installed receipt passed verification. Enrollment and Run remain separate.',
        ),
    }[next_state]
    persist_notification(
        user_id=reviewer if next_state == 'pending' else requester,
        event_type=_EVENT_TYPES[next_state],
        status='info',
        title=title,
        message=message,
        action_url=url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=connection_id,
            _anchor='automation-issuer-setup-entry',
        ),
        evidence=NotificationPersistenceEvidence(
            metadata={'setup_review_event_id': audit.id}, actor=resolve_operational_actor()
        ),
        commit=False,
    )
    db.session.commit()
    return setup_review_posture(connection, scope, actor)


def project_setup_review_notification(notification: Notification) -> dict | None:
    """Keep Inbox history, but replace obsolete review actions with current state."""
    if notification.event_type not in _EVENT_TYPES.values():
        return None
    from app.secrets_pki.issuer_web import local_issuer_setup_review_scope

    unavailable = {
        'title': 'OpenBao setup request no longer available',
        'message': 'This request no longer has a review action.',
        'action_url': None,
    }
    event_id = (notification.metadata_json or {}).get('setup_review_event_id')
    if type(event_id) is not int or event_id <= 0:
        return unavailable
    event = db.session.get(AuditEvent, event_id)
    if event is None or event.target_type != _TARGET or not event.target_id:
        return unavailable
    match = re.fullmatch(r'([1-9][0-9]{0,9}):([a-f0-9]{64})', event.target_id)
    if match is None:
        return unavailable
    record = event.metadata_json or {}
    is_review = notification.event_type == _EVENT_TYPES['pending']
    if notification.user_id != record.get('reviewer_id' if is_review else 'requester_id'):
        return unavailable
    scope = local_issuer_setup_review_scope()
    connection_id = int(match[1])
    if (
        scope is None
        or scope.deployment_ref != match[2]
        or not local_connection(db.session.get(IntegrationInstance, connection_id))
    ):
        return unavailable
    event_current = _latest(connection_id, scope)
    if event_current is None or (event_current.metadata_json or {}).get('request_id') != record.get('request_id'):
        return {
            'title': 'OpenBao setup request superseded',
            'message': 'A new setup request replaced this one.',
            'action_url': None,
        }
    status, _ = _current_review(event_current, scope)
    if status == 'pending':
        return None
    labels = {
        'approved': ('OpenBao setup approved', 'Approval was recorded. Signed evidence is still required.'),
        'verified': ('OpenBao deployment receipt verified', 'The signed receipt is current. Run remains separate.'),
        'expired': ('OpenBao setup request expired', 'Start a new request. The expired request cannot be approved.'),
        'access_changed': (
            'OpenBao setup access changed',
            'The original access is no longer current. A new request is required.',
        ),
        'receipt_expired': ('OpenBao deployment receipt no longer current', 'New approved evidence is required.'),
    }
    if status not in labels:
        return unavailable
    title, message = labels[status]
    return {
        'title': title,
        'message': message,
        'status': 'success' if status == 'verified' else ('info' if status == 'approved' else 'warning'),
        'status_label': 'Verified'
        if status == 'verified'
        else ('Approved' if status == 'approved' else 'Action closed'),
        'action_url': notification.action_url if not is_review and status in ('approved', 'verified') else None,
    }
