"""Committed local automation credential review work (#5184).

Only the existing policy revision and checker route own decisions. Inbox is a
read-only projection; no provider I/O, Notification row, grant or execution.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from os import getenv
from typing import Any

from flask import url_for
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from app.access.scope_policy import KUBESPRAY_METADATA_REVIEW_REASON
from app.common.kubespray_inventory_contracts import digest
from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION, READ_ONLY_FACTS_OPERATION
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.source_policy import PROFILE_KEY, SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.security_review import (
    LOCAL_SUPER_CHECKER_PERMISSIONS,
    is_local_super_checker,
    local_security_review_enabled,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    current_local_inventory_source,
)
from app.models.automation import (
    AutomationHostAccessBinding,
    AutomationHostAsset,
    AutomationHostTrustRevision,
    AutomationInventoryAssignment,
)
from app.models.integration import IntegrationInstance
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.user import User


def metadata_provider_id() -> int | None:
    raw = getenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', '')
    if re.fullmatch(r'[1-9][0-9]{0,8}', raw) is None:
        return None
    identity = db.session.get(IntegrationInstance, int(raw))
    scope = current_local_inventory_source(identity, namespace='', mount='kaori-automation', lock=False)
    return int(raw) if scope is not None and scope.ownership == 'internal' else None


def metadata_draft_rows(instance_id: int, *, principal_id: int | None = None, checker_id: int | None = None):
    query = (
        select(
            ScopeAccessPolicy.id,
            ScopeAccessPolicyRevision.revision_number,
            ScopeAccessPolicyRevision.effective_until,
            User.username,
        )
        .join(
            ScopeAccessPolicyRevision,
            (
                (ScopeAccessPolicyRevision.policy_id == ScopeAccessPolicy.id)
                & (ScopeAccessPolicyRevision.revision_number == ScopeAccessPolicy.current_revision)
            ),
        )
        .join(User, User.id == ScopeAccessPolicy.principal_user_id)
        .where(
            ScopeAccessPolicy.integration_instance_id == instance_id,
            ScopeAccessPolicy.permission_key == 'secrets_pki.view',
            ScopeAccessPolicy.scope_level == 'openbao_mount',
            ScopeAccessPolicy.provider_namespace == '',
            ScopeAccessPolicy.mount == 'kaori-automation',
            ScopeAccessPolicyRevision.change_reason == KUBESPRAY_METADATA_REVIEW_REASON,
            ScopeAccessPolicyRevision.lifecycle_status == 'draft',
            ScopeAccessPolicyRevision.requested_by_user_id == ScopeAccessPolicy.principal_user_id,
            ScopeAccessPolicyRevision.effective_until > datetime.now(UTC),
            User.account_is_active.is_(True),
            User.deleted_at.is_(None),
        )
        .order_by(ScopeAccessPolicyRevision.id)
        .limit(33)
    )
    if principal_id is not None:
        query = query.where(ScopeAccessPolicy.principal_user_id == principal_id)
    elif checker_id is not None:
        query = query.where(ScopeAccessPolicy.principal_user_id != checker_id)
    else:
        return []
    return list(db.session.execute(query).mappings())


def metadata_work_item(checker_id: int) -> dict[str, Any] | None:
    """One provider-wide review entry; never duplicate it per host or connection."""
    instance_id = metadata_provider_id()
    if instance_id is None:
        return None
    rows = metadata_draft_rows(instance_id, checker_id=checker_id)
    if not rows or len(rows) > 32:
        return None
    connections = db.session.scalars(
        select(IntegrationInstance)
        .where(
            IntegrationInstance.integration_type == 'configuration_automation',
            IntegrationInstance.provider_key == 'ansible',
            IntegrationInstance.enabled.is_(False),
            IntegrationInstance.lifecycle_status == 'active',
            IntegrationInstance.readiness_status == 'validation_required',
        )
        .order_by(IntegrationInstance.id)
        .limit(33)
    ).all()
    if len(connections) > 32:
        return None
    eligible = [connection for connection in connections if is_source_only_inventory_preparation(connection)]
    if not eligible:
        return None
    action_url = (
        url_for('platform_operations.infrastructure_automation_hosts.access_checker', connection_id=eligible[0].id)
        if len(eligible) == 1
        else url_for('platform_operations.infrastructure_automation.index', tab='plans', choose_scope=1)
    )
    return {
        'kind': 'metadata',
        'pending_count': len(rows),
        'action_url': action_url,
    }


def checker_candidates(connection_id: int | None, checker_id: int, *, drafts_only: bool = False, refresh: bool = False):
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
    if refresh:
        query = query.execution_options(populate_existing=True)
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
    metadata = metadata_work_item(user_id)
    items = ([metadata] if metadata else []) + list(groups.values())
    pending = sum(item['pending_count'] for item in items)
    return {'items': items[:8], 'pending_count': pending, 'total_count': pending}


def expired_checker_trust_rows(connection_id: int, checker_id: int, *, now: datetime) -> list[dict]:
    """Bounded metadata-only fallback for exact expired trust with no current credential row."""
    trust = AutomationHostTrustRevision
    other = aliased(AutomationHostTrustRevision)
    assignment = AutomationInventoryAssignment
    latest = select(func.max(other.revision_number)).where(other.assignment_id == trust.assignment_id).scalar_subquery()
    candidates = db.session.execute(
        select(assignment.id, AutomationHostAsset.name, User.username, trust.revision_number, trust.effective_until)
        .select_from(assignment)
        .join(AutomationHostAsset, AutomationHostAsset.id == assignment.host_id)
        .join(trust, trust.assignment_id == assignment.id)
        .join(AutomationHostAccessBinding, AutomationHostAccessBinding.assignment_id == assignment.id)
        .join(User, User.id == trust.requested_by_user_id)
        .where(
            assignment.integration_instance_id == connection_id,
            assignment.enabled.is_(True),
            AutomationHostAsset.lifecycle_status == 'registered',
            trust.lifecycle_status == 'active',
            trust.revision_number == latest,
            trust.effective_until <= now,
            trust.source_kind == 'independent_console',
            trust.requested_by_user_id != checker_id,
            AutomationHostAccessBinding.recorded_by_user_id != checker_id,
            trust.host_revision == AutomationHostAccessBinding.host_revision,
            trust.reference_fingerprint == AutomationHostAccessBinding.reference_fingerprint,
            trust.host_key_digest == AutomationHostAccessBinding.host_key_digest,
            User.account_is_active.is_(True),
            User.deleted_at.is_(None),
        )
        .order_by(AutomationHostAsset.name, assignment.id)
        .limit(33)
    ).all()
    if len(candidates) > 32:
        raise ValueError('Access review queue exceeds its bound.')
    return [
        dict(
            assignment_id=assignment_id,
            host=host,
            principal=requester,
            state='trust_only',
            trust_revision=revision,
            trust_expires=expiry,
            trust_expired=True,
            trust_available=False,
            revision=0,
            expires=None,
            approval_ready=False,
            trust_ready=False,
            renewal_ready=False,
        )
        for assignment_id, host, requester, revision, expiry in candidates
    ]


def access_confirmation_ref(connection_id: int, actor: User) -> str | None:
    """Bind same-account confirmation to the exact current local review queue.

    This is a read-only context digest, not a decision token. Every actual
    approval still requires the existing fresh session, CSRF, actor, scope,
    evidence and revision checks in its independent writer.
    """
    if not (
        local_security_review_enabled()
        and actor.is_authenticated
        and actor.is_active
        and actor.auth_source == 'database'
        and all(actor.has_permission(key) for key in LOCAL_SUPER_CHECKER_PERMISSIONS)
    ):
        return None
    try:
        from app.infrastructure_automation.ssh_trust_lifecycle import expired_console_trust, latest_host_trust_revision

        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True)
        if connection is None or not is_source_only_inventory_preparation(connection):
            return None
        now = datetime.now(UTC)
        super_checker = is_local_super_checker(actor)
        candidates = checker_candidates(connection_id, int(actor.id), refresh=True)
        if len(candidates) > 32:
            return None
        rows = []
        for policy, target, revision, _, _ in candidates:
            if revision.lifecycle_status == 'draft' and not super_checker:
                continue
            trust = latest_host_trust_revision(target.assignment_id)
            rows.append(
                [
                    str(policy.id),
                    target.assignment_id,
                    revision.revision_number,
                    revision.lifecycle_status,
                    int(revision.requested_by_user_id),
                    revision.effective_until.isoformat(),
                    target.host_revision,
                    target.reference_fingerprint,
                    target.secret_representation_id,
                    target.secret_version,
                    [
                        trust.revision_number,
                        trust.lifecycle_status,
                        trust.effective_until.isoformat(),
                        expired_console_trust(trust, now=now),
                    ]
                    if trust
                    else None,
                ]
            )
        provider_id = metadata_provider_id() if super_checker else None
        metadata = metadata_draft_rows(provider_id, checker_id=int(actor.id)) if provider_id else []
        retired = expired_checker_trust_rows(connection_id, int(actor.id), now=now) if super_checker else []
        active_assignments = {row[1] for row in rows if row[3] == 'active'}
        retired = [row for row in retired if row['assignment_id'] not in active_assignments]
        if len(metadata) > 32 or len(rows) + len(retired) > 32:
            return None
        return digest(
            {
                'schema': 'kaori.access_checker_confirmation.v1',
                'actor_id': int(actor.id),
                'super_checker': super_checker,
                'connection_id': connection.id,
                'environment': connection.environment,
                'source_revision': SOURCE_CANDIDATE_SHA,
                'profile': PROFILE_KEY,
                'connection_metadata': connection.metadata_json,
                'provider_id': provider_id,
                'credentials': rows,
                'metadata_requests': [
                    [str(row['id']), row['revision_number'], row['effective_until'].isoformat()] for row in metadata
                ],
                'expired_console_trust': [
                    [row['assignment_id'], row['trust_revision'], row['trust_expires'].isoformat()] for row in retired
                ],
            }
        )
    except (SQLAlchemyError, TypeError, ValueError, AttributeError):
        db.session.rollback()
        return None
