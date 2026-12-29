"""Bounded, nonlocking projection of committed technical review requests.

The modal requalifies every current target and decision independently. The
Inbox never consults protected source, takes locks, or grants authority.
"""

from __future__ import annotations

from datetime import UTC, datetime

from flask import url_for
from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import aliased

from app.extensions.db import db
from app.infrastructure_automation import remote_combined_technical_request as ledger
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.remote_job_review import review_enabled
from app.infrastructure_automation.security_review import is_local_super_checker, local_security_review_enabled
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.models.user import User

_CANDIDATE_LIMIT = 32
_INBOX_LIMIT = 8


def _permissions(user):
    return bool(
        user is not None
        and user.is_active
        and user.role_record is not None
        and user.role_record.is_active
        and ledger._PERMISSIONS.issubset(user.role_record.permission_keys())
    )


def _candidate_requests(user_id, now):
    history, decision, decision_history = aliased(AuditEvent), aliased(AuditEvent), aliased(AuditEvent)
    latest = (
        select(func.max(history.id))
        .where(
            history.target_type == ledger._REQUEST_TARGET,
            history.target_id == AuditEvent.target_id,
        )
        .correlate(AuditEvent)
        .scalar_subquery()
    )
    latest_decision = (
        select(func.max(decision_history.id))
        .where(
            decision_history.target_type == ledger._DECISION_TARGET,
            decision_history.target_id == AuditEvent.target_id,
        )
        .correlate(AuditEvent)
        .scalar_subquery()
    )
    return db.session.execute(
        select(AuditEvent, IntegrationInstance, User, decision)
        .select_from(AuditEvent)
        .join(IntegrationInstance, cast(IntegrationInstance.id, String) == AuditEvent.target_id)
        .join(User, User.id == AuditEvent.actor_user_id)
        .outerjoin(decision, decision.id == latest_decision)
        .where(
            AuditEvent.target_type == ledger._REQUEST_TARGET,
            AuditEvent.id == latest,
            AuditEvent.action == ledger._REQUEST_ACTION,
            AuditEvent.created_at >= now - ledger._MAX_WINDOW,
            AuditEvent.actor_user_id != user_id,
            IntegrationInstance.enabled.is_(False),
            IntegrationInstance.integration_type == 'configuration_automation',
            IntegrationInstance.provider_key == 'ansible',
            IntegrationInstance.environment == 'development',
            IntegrationInstance.lifecycle_status == 'active',
            IntegrationInstance.readiness_status == 'validation_required',
        )
        .order_by(AuditEvent.id.desc())
        .limit(_CANDIDATE_LIMIT + 1)
    ).all()


def _pending(row, connection, maker, decision, *, now):
    if not is_source_only_inventory_preparation(connection) or not _permissions(maker):
        return None
    try:
        request = ledger._historical(row, connection.id)
        if (
            request is None
            or request.actor_id != maker.id
            or row.target_id != str(connection.id)
            or not request.issued_at <= now < request.expires_at
        ):
            return None
        if decision is not None:
            value = decision.metadata_json
            if (
                decision.action not in (ledger._DECISION_ACTION, ledger._REVOKE_ACTION)
                or type(value) is not dict
                or not ledger._digest(value.get('request_fingerprint'))
                or value['request_fingerprint'] == request.request_fingerprint
            ):
                return None
        return request
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def get_combined_technical_review_work_inbox(*, user_id):
    empty = {'items': [], 'pending_count': 0, 'total_count': 0}
    if type(user_id) is not int or user_id <= 0 or not review_enabled() or not local_security_review_enabled():
        return empty
    viewer = db.session.get(User, user_id)
    if (
        not is_local_super_checker(viewer)
        or not _permissions(viewer)
        or 'jobs.view' not in viewer.role_record.permission_keys()
    ):
        return empty
    now = datetime.now(UTC)
    candidates = _candidate_requests(user_id, now)
    if len(candidates) > _CANDIDATE_LIMIT:
        return empty
    pending = []
    for row, connection, maker, decision in candidates:
        if maker.id != user_id:
            request = _pending(row, connection, maker, decision, now=now)
            if request is not None:
                pending.append((connection, request))
    if not pending:
        return empty
    recorded = set(
        db.session.execute(
            select(JobExecution.public_id).where(JobExecution.public_id.in_([r.job_public_id for _, r in pending]))
        )
        .scalars()
        .all()
    )
    items = [
        {
            'connection_name': connection.name,
            'expires_at': req.expires_at.isoformat(),
            'action_url': url_for(
                'platform_operations.infrastructure_automation.index',
                tab='plans',
                connection_id=connection.id,
                technical_review='1',
                review_ref=req.request_fingerprint,
            ),
        }
        for connection, req in pending
        if req.job_public_id not in recorded
    ]
    return {'items': items[:_INBOX_LIMIT], 'pending_count': len(items), 'total_count': len(items)}
