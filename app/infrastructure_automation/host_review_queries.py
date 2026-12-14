"""Read-only scoped host credential preparation queries."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION, READ_ONLY_FACTS_OPERATION
from app.infrastructure_automation.kubernetes.source_policy import PROFILE_KEY, SOURCE_CANDIDATE_SHA
from app.models.automation import AutomationHostAccessBinding, AutomationHostAsset, AutomationInventoryAssignment
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.user import User


def load_draft_access_binding(assignment_id: int) -> AutomationHostAccessBinding | None:
    """Read the binding for an already scoped assignment; the writer revalidates it."""
    return db.session.get(AutomationHostAccessBinding, assignment_id)


def checker_candidates(connection_id: int, checker_id: int):
    """Only current local-operation records on this exact connection; bounded and metadata-only."""
    policy, target, revision = ScopeAccessPolicy, AutomationCredentialScopeTarget, ScopeAccessPolicyRevision
    now = datetime.now(UTC)
    return db.session.execute(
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
            target.ansible_connection_id == connection_id,
            AutomationInventoryAssignment.integration_instance_id == connection_id,
            AutomationInventoryAssignment.enabled.is_(True),
            AutomationInventoryAssignment.host_id == target.host_id,
            AutomationHostAsset.lifecycle_status == 'registered',
            User.account_is_active.is_(True),
            User.deleted_at.is_(None),
            target.host_revision == AutomationHostAccessBinding.host_revision,
            target.reference_fingerprint == AutomationHostAccessBinding.reference_fingerprint,
            target.profile_key == PROFILE_KEY,
            target.source_revision == SOURCE_CANDIDATE_SHA,
            target.operation_key == READ_ONLY_FACTS_OPERATION,
            revision.lifecycle_status.in_(('draft', 'active')),
            revision.effective_from <= now,
            revision.effective_until > now,
        )
        .order_by(AutomationHostAsset.name, policy.id)
        .limit(33)
    ).all()
