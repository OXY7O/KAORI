"""Project committed local runtime requests, never runtime approval (#5468).

The notification read transaction must not acquire security-review locks or
resolve live provider authority. The existing Runtime Preparation route
requalifies the complete current request before allowing a decision.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from flask import url_for
from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import aliased

from app.extensions.db import db
from app.infrastructure_automation import remote_activation_request as ledger
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.security_review import is_local_super_checker
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.user import User

_CANDIDATE_LIMIT = 32
_INBOX_LIMIT = 8


def _runtime_permissions(user: User | None) -> bool:
    return bool(
        user is not None
        and user.is_active
        and user.role_record is not None
        and user.role_record.is_active
        and ledger._PERMISSIONS.issubset(user.role_record.permission_keys())
    )


def _candidate_requests(user_id: int, now: datetime):
    # Select the latest ledger event irrespective of its action; never
    # revive an earlier request or acknowledgement after a replacement.
    request_history = aliased(AuditEvent)
    acknowledgement = aliased(AuditEvent)
    ack_history = aliased(AuditEvent)
    latest_request = (
        select(func.max(request_history.id))
        .where(request_history.target_type == ledger._TARGET, request_history.target_id == AuditEvent.target_id)
        .correlate(AuditEvent)
        .scalar_subquery()
    )
    latest_ack = (
        select(func.max(ack_history.id))
        .where(ack_history.target_type == ledger._ACK_TARGET, ack_history.target_id == AuditEvent.target_id)
        .correlate(AuditEvent)
        .scalar_subquery()
    )
    return db.session.execute(
        select(AuditEvent, IntegrationInstance, User, acknowledgement)
        .select_from(AuditEvent)
        .join(IntegrationInstance, cast(IntegrationInstance.id, String) == AuditEvent.target_id)
        .join(User, User.id == AuditEvent.actor_user_id)
        .outerjoin(acknowledgement, acknowledgement.id == latest_ack)
        .where(
            AuditEvent.target_type == ledger._TARGET,
            AuditEvent.id == latest_request,
            AuditEvent.action == ledger._ACTION,
            AuditEvent.created_at >= now - ledger._MAX_VALIDITY,
            AuditEvent.actor_user_id != user_id,
            IntegrationInstance.enabled.is_(False),
            IntegrationInstance.integration_type == 'configuration_automation',
            IntegrationInstance.provider_key == 'ansible',
            IntegrationInstance.environment.in_(('development', 'testing', 'laboratory', 'sandbox')),
            IntegrationInstance.lifecycle_status == 'active',
            IntegrationInstance.readiness_status == 'validation_required',
        )
        .order_by(AuditEvent.id.desc())
        .limit(_CANDIDATE_LIMIT + 1)
    ).all()


def _pending_expiry(row, connection, maker, acknowledgement, *, now: datetime) -> str | None:
    """Validate recorded scope and decision state, not live access eligibility."""
    record = row.metadata_json
    if (
        not is_source_only_inventory_preparation(connection)
        or not _runtime_permissions(maker)
        or row.action != ledger._ACTION
        or row.actor_user_id != maker.id
        or row.target_id != str(connection.id)
        or not isinstance(record, dict)
        or record.get('connection_id') != connection.id
        or record.get('requested_by') != maker.id
    ):
        return None
    issued, expiry = (ledger._time(record.get(key)) for key in ('issued_at', 'expires_at'))
    if issued is None or expiry is None or not issued <= now < expiry:
        return None
    metadata = connection.metadata_json
    if metadata.get('source_sha') != record.get('profile_sha') or metadata.get(
        'execution_environment_digest'
    ) != record.get('execution_environment_digest'):
        return None
    profile, ee, inventory, hosts, access = (
        record.get(key)
        for key in (
            'profile_sha',
            'execution_environment_digest',
            'inventory_fingerprint',
            'host_registry_fingerprint',
            'access_fingerprint',
        )
    )
    if not (
        isinstance(profile, str)
        and isinstance(ee, str)
        and isinstance(inventory, str)
        and isinstance(hosts, str)
        and isinstance(access, str)
    ):
        return None
    try:
        intent = ledger.SourceOnlyActivationIntent(
            connection.id,
            maker.id,
            profile,
            ee,
            inventory,
            hosts,
            access,
            expiry,
        )
        expected = ledger._record(intent, issued_at=issued, expires_at=expiry)
    except ledger.RemoteActivationRequestDenied:
        return None
    if ledger.payload_fingerprint(record) != ledger.payload_fingerprint(expected):
        return None
    if acknowledgement is not None:
        previous = ledger._previous_ack(acknowledgement, connection_id=connection.id)
        if previous is None or previous['request_fingerprint'] == record['request_fingerprint']:
            return None
        previous_expiry = ledger._time(previous['expires_at'])
        if previous_expiry is None or now < previous_expiry:
            return None
    return expiry.isoformat()


def get_runtime_review_work_inbox(*, user_id: int) -> dict[str, Any]:
    empty: dict[str, Any] = {'items': [], 'pending_count': 0, 'total_count': 0}
    if type(user_id) is not int or user_id <= 0 or not ledger.review_enabled():
        return empty
    viewer = db.session.get(User, user_id)
    if not is_local_super_checker(viewer) or not _runtime_permissions(viewer):
        return empty
    now = datetime.now(UTC)
    candidates = _candidate_requests(user_id, now)
    if len(candidates) > _CANDIDATE_LIMIT:
        return empty
    items: list[dict[str, Any]] = []
    for row, connection, maker, acknowledgement in candidates:
        if maker.id == user_id:
            continue
        expiry = _pending_expiry(row, connection, maker, acknowledgement, now=now)
        if expiry is None:
            continue
        items.append(
            {
                'connection_name': connection.name,
                'expires_at': expiry,
                'action_url': url_for(
                    'platform_operations.infrastructure_automation_hosts.runtime_preparation',
                    connection_id=connection.id,
                ),
            }
        )
    return {'items': items[:_INBOX_LIMIT], 'pending_count': len(items), 'total_count': len(items)}
