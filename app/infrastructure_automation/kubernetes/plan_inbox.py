"""Kubespray Plan decisions projected into the shared Work Inbox.

JobExecution and Plan acknowledgement AuditEvents remain authoritative.
No per-reviewer Notification, provider request, or Run is created here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from flask import url_for
from sqlalchemy import func, select

from app.extensions.db import db
from app.infrastructure_automation.kubernetes.plan_approval import plan_acknowledgement_posture
from app.infrastructure_automation.kubernetes.plan_currentness import committed_kubespray_plan_currentness
from app.infrastructure_automation.kubernetes.plan_review import PLAN_OPERATION
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.models.rbac import Permission, Role, RolePermission
from app.models.user import User

_PERMISSION_KEYS = {'integrations.manage', 'inventory.view', 'jobs.execute'}
_CANDIDATE_LIMIT = 12
_INBOX_LIMIT = 8
_STATES = {'review_required': 'Pending review', 'acknowledgement_recorded': 'Acknowledged', 'revoked': 'Withdrawn'}


def _eligible_viewer(user_id: int) -> bool:
    granted = set(
        db.session.scalars(
            select(Permission.key)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .join(Role, Role.id == RolePermission.role_id)
            .join(User, User.role_id == Role.id)
            .where(
                User.id == user_id,
                User.account_is_active.is_(True),
                User.deleted_at.is_(None),
                Role.is_active.is_(True),
                Permission.key.in_(_PERMISSION_KEYS),
            )
        )
    )
    return granted == _PERMISSION_KEYS


def _candidate_plans() -> list[tuple[IntegrationInstance, JobExecution]]:
    # Rank every attempt, not only successful ones, so a failed replacement
    # cannot resurrect a previous Plan in Inbox.
    latest = (
        select(
            JobExecution.id.label('job_id'),
            func.row_number()
            .over(
                partition_by=JobExecution.integration_instance_id,
                order_by=(JobExecution.created_at.desc(), JobExecution.id.desc()),
            )
            .label('recency'),
        )
        .where(JobExecution.operation == PLAN_OPERATION, JobExecution.integration_type == 'configuration_automation')
        .subquery()
    )
    rows = db.session.execute(
        select(IntegrationInstance, JobExecution)
        .join(JobExecution, JobExecution.integration_instance_id == IntegrationInstance.id)
        .join(latest, latest.c.job_id == JobExecution.id)
        .where(
            latest.c.recency == 1,
            JobExecution.status == 'succeeded',
            IntegrationInstance.integration_type == 'configuration_automation',
            IntegrationInstance.provider_key == 'ansible',
            IntegrationInstance.enabled.is_(True),
            IntegrationInstance.lifecycle_status == 'active',
            IntegrationInstance.environment.in_(('development', 'testing', 'laboratory', 'sandbox')),
        )
        .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
        .limit(_CANDIDATE_LIMIT)
    ).all()
    return [(connection, job) for connection, job in rows]


def get_kubespray_plan_work_inbox(*, user_id: int) -> dict[str, Any]:
    if type(user_id) is not int or user_id <= 0 or not local_security_review_enabled() or not _eligible_viewer(user_id):
        return {'items': [], 'pending_count': 0, 'total_count': 0}
    now = datetime.now(UTC)
    items: list[dict[str, Any]] = []
    for connection, job in _candidate_plans():
        plan = committed_kubespray_plan_currentness(connection)
        if plan.state != 'current_for_review' or plan.job_public_id != job.public_id or not plan.plan_fingerprint:
            continue
        evidence = plan_acknowledgement_posture(
            connection=connection, plan=plan.presentation(), actor_id=user_id, now=now
        )
        if evidence is None:
            continue
        state = evidence['state']
        if state not in _STATES:
            continue
        pending = state == 'review_required'
        if pending and (job.requested_by_user_id == user_id or evidence['can_acknowledge'] is not True):
            continue
        if not pending and job.requested_by_user_id != user_id:
            continue
        items.append(
            {
                'connection_name': connection.name,
                'state': _STATES[state],
                'is_pending': pending,
                'action_url': url_for(
                    'platform_operations.infrastructure_automation.index',
                    tab='plans',
                    connection_id=connection.id,
                    review_plan=plan.plan_fingerprint,
                    _anchor='kubespray-plan-review',
                ),
            }
        )
    items.sort(key=lambda item: not item['is_pending'])
    return {
        'items': items[:_INBOX_LIMIT],
        'pending_count': sum(item['is_pending'] for item in items),
        'total_count': len(items),
    }
