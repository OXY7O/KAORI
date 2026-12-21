"""Committed local automation credential review work (#5184).

Only the existing policy revision and checker route own decisions. Inbox is a
read-only projection; no provider I/O, Notification row, grant or execution.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from flask import url_for
from sqlalchemy import select

from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION, READ_ONLY_FACTS_OPERATION
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.source_policy import PROFILE_KEY, SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.security_review import is_local_super_checker, local_security_review_enabled
from app.models.automation import AutomationHostAccessBinding, AutomationHostAsset, AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.user import User

def checker_candidates(connection_id: int | None, checker_id: int, *, drafts_only: bool = False):
    """Only current local-operation records; bounded and metadata-only."""
    policy, target, revision = ScopeAccessPolicy, AutomationCredentialScopeTarget, ScopeAccessPolicyRevision
    now = datetime.now(UTC)
    query = (
        select(policy, target, revision, AutomationHostAsset.name, User.username)
        .select_from(policy)
        .join(target, target.policy_id == policy.id)
        .join(revision, (revision.policy_id == policy.id) & (revision.revision_number == policy.current_revision))
        .join(AutomationInventoryAssignment, AutomationInventoryAssignment.id == target.assignment_id)
        .join(AutomationHostAsset, AutomationHostAsset.id == AutomationInventoryAssignment.host_id)
        .join(AutomationHostAccessBinding, AutomationHostAccessBinding.assignment_id == target.assignment_id)
        .join(User, User.id == policy.principal_user_id)
        .where(
            policy.scope_level == 'automation_credential',
            policy.permission_key == CREDENTIAL_USE_PERMISSION,
            policy.principal_user_id != checker_id,
            revision.requested_by_user_id != checker_id,
            AutomationInventoryAssignment.integration_instance_id == target.ansible_connection_id,
            AutomationInventoryAssignment.enabled.is_(True),
            AutomationInventoryAssignment.host_id == target.host_id,
            AutomationHostAsset.lifecycle_status == 'registered',
            User.account_is_active.is_(True),
            User.deleted_at.is_(None),
            target.host_revision == AutomationHostAccessBinding.host_revision,
            target.reference_fingerprint == AutomationHostAccessBinding.reference_fingerprint,
            target.secret_representation_id == AutomationHostAccessBinding.secret_representation_id,
            target.secret_version == AutomationHostAccessBinding.secret_version,
            target.profile_key == PROFILE_KEY,
            target.source_revision == SOURCE_CANDIDATE_SHA,
            target.operation_key == READ_ONLY_FACTS_OPERATION,
            revision.lifecycle_status.in_(('draft', 'active')),
            revision.effective_from <= now,
            revision.effective_until > now,
        )
    )
    if connection_id is not None:
        query = query.where(target.ansible_connection_id == connection_id)
    if drafts_only:
        query = query.join(IntegrationInstance, IntegrationInstance.id == target.ansible_connection_id).where(
            revision.lifecycle_status == 'draft',
            IntegrationInstance.enabled.is_(False),
            IntegrationInstance.integration_type == 'configuration_automation',
            IntegrationInstance.provider_key == 'ansible',
            IntegrationInstance.environment.in_(('development', 'testing', 'laboratory', 'sandbox')),
            IntegrationInstance.lifecycle_status == 'active',
            IntegrationInstance.readiness_status == 'validation_required',
        )
    return db.session.execute(query.order_by(AutomationHostAsset.name, policy.id).limit(33)).all()


def get_local_credential_work_inbox(*, user_id: int) -> dict[str, Any]:
    empty: dict[str, Any] = {'items': [], 'pending_count': 0, 'total_count': 0}
    if (
        type(user_id) is not int
        or user_id <= 0
        or not local_security_review_enabled()
        or not is_local_super_checker(db.session.get(User, user_id))
    ):
        return empty
    candidates = checker_candidates(None, user_id, drafts_only=True)
    if len(candidates) > 32:
        return empty  # The bounded checker cannot safely process an overflow.
    groups: dict[int, dict[str, Any]] = {}
    for _, target, _, _, _ in candidates:
        connection_id = target.ansible_connection_id
        if connection_id not in groups:
            connection = db.session.get(IntegrationInstance, connection_id)
            if connection is None or not is_source_only_inventory_preparation(connection):
                continue
            groups[connection_id] = {
                'connection_name': connection.name,
                'pending_count': 0,
                'action_url': url_for(
                    'platform_operations.infrastructure_automation_hosts.access_checker',
                    connection_id=connection_id,
                ),
            }
        groups[connection_id]['pending_count'] += 1
    pending = sum(item['pending_count'] for item in groups.values())
    return {'items': list(groups.values())[:8], 'pending_count': pending, 'total_count': pending}
