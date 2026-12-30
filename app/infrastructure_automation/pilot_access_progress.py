"""Permission-scoped pilot progress from committed records, not execution authority (#4801)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.common.pagination import paginate_sequence
from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION, READ_ONLY_FACTS_OPERATION
from app.infrastructure_automation.host_enrollment import host_revision
from app.infrastructure_automation.host_registry import preview_inventory_intent
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.source_policy import PROFILE_KEY, SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.models.automation import (
    AutomationHostAccessBinding,
    AutomationHostTrustRevision,
    AutomationInventoryAssignment,
)
from app.models.integration import IntegrationInstance
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.platform_operations.jobs.fingerprint import payload_fingerprint


def _grant_record(
    binding: AutomationHostAccessBinding,
    *,
    actor_id: int,
    connection_id: int,
    host_id: str,
    source: str,
    operation: str,
    now: datetime,
) -> str:
    """Only the signed-in principal's exact current lifecycle records; no evidence approval."""
    target = AutomationCredentialScopeTarget
    policy = ScopeAccessPolicy
    revision = ScopeAccessPolicyRevision
    rows = db.session.scalars(
        select(revision.lifecycle_status)
        .select_from(target)
        .join(policy, policy.id == target.policy_id)
        .join(revision, (revision.policy_id == policy.id) & (revision.revision_number == policy.current_revision))
        .where(
            policy.principal_user_id == actor_id,
            policy.permission_key == CREDENTIAL_USE_PERMISSION,
            policy.scope_level == 'automation_credential',
            target.ansible_connection_id == connection_id,
            target.assignment_id == binding.assignment_id,
            target.host_id == host_id,
            target.host_revision == binding.host_revision,
            target.reference_fingerprint == binding.reference_fingerprint,
            target.secret_representation_id == binding.secret_representation_id,
            target.secret_version == binding.secret_version,
            target.profile_key == PROFILE_KEY,
            target.source_revision == source,
            target.operation_key == operation,
            revision.effective_from <= now,
            revision.effective_until > now,
            revision.lifecycle_status.in_(('draft', 'active')),
        )
        .limit(2)
    ).all()
    if len(rows) > 1:
        return 'Review Required'
    if not rows:
        return 'No Current Record'
    return 'Draft Recorded' if rows[0] == 'draft' else 'Active Record'


def draft_selection_guard(
    binding: AutomationHostAccessBinding, *, actor_id: int, connection_id: int, host_id: str
) -> str:
    """Opaque stale-selection digest; not authorization or credential material."""
    return payload_fingerprint(
        {
            'actor_id': actor_id,
            'connection_id': connection_id,
            'host_id': host_id,
            'host_revision': binding.host_revision,
            'reference': binding.reference_fingerprint,
        }
    )


def committed_pilot_access_progress(
    connection: IntegrationInstance, *, actor_id: int, can_request_drafts: bool = False
) -> dict[str, Any] | None:
    """Show record presence for the exact three-host pilot, without secret or authority details."""
    if type(actor_id) is not int or actor_id <= 0:
        return None
    assignments = (
        AutomationInventoryAssignment.query.options(joinedload(AutomationInventoryAssignment.host))
        .filter_by(integration_instance_id=connection.id, enabled=True)
        .order_by(AutomationInventoryAssignment.id.asc())
        .limit(4)
        .all()
    )
    if (
        len(assignments) != 3
        or sum(item.role == 'control_plane' for item in assignments) != 1
        or preview_inventory_intent(connection, assignments).state != 'requires_trust_admission'
    ):
        return None
    rows = []
    allow_drafts = (
        can_request_drafts and local_security_review_enabled() and is_source_only_inventory_preparation(connection)
    )
    now = datetime.now(UTC)
    for assignment in assignments:
        binding = db.session.get(AutomationHostAccessBinding, assignment.id)
        matching = binding is not None and binding.host_revision == host_revision(assignment)
        local = remote = combined = 'Reference Required'
        trust = 'Reference Required'
        if binding is not None and matching:
            trust = 'No Record'
            local = _grant_record(
                binding,
                actor_id=actor_id,
                connection_id=connection.id,
                host_id=assignment.host_id,
                source=SOURCE_CANDIDATE_SHA,
                operation=READ_ONLY_FACTS_OPERATION,
                now=now,
            )
            remote = _grant_record(
                binding,
                actor_id=actor_id,
                connection_id=connection.id,
                host_id=assignment.host_id,
                source=REMOTE_CANDIDATE_SHA,
                operation=REMOTE_PLAYBOOK,
                now=now,
            )
            if allow_drafts:
                combined = _grant_record(
                    binding,
                    actor_id=actor_id,
                    connection_id=connection.id,
                    host_id=assignment.host_id,
                    source=TECHNICAL_CANDIDATE_SHA,
                    operation=TECHNICAL_PLAYBOOK,
                    now=now,
                )
            latest = db.session.execute(
                select(
                    AutomationHostTrustRevision.lifecycle_status,
                    AutomationHostTrustRevision.host_revision,
                    AutomationHostTrustRevision.reference_fingerprint,
                    AutomationHostTrustRevision.effective_until,
                )
                .where(AutomationHostTrustRevision.assignment_id == assignment.id)
                .order_by(AutomationHostTrustRevision.revision_number.desc())
                .limit(1)
            ).first()
            if latest is not None:
                if (
                    latest.host_revision != binding.host_revision
                    or latest.reference_fingerprint != binding.reference_fingerprint
                ):
                    trust = 'Review Required'
                elif latest.lifecycle_status == 'active':
                    expiry = latest.effective_until
                    expiry = expiry.replace(tzinfo=UTC) if expiry.tzinfo is None else expiry
                    trust = 'Active Record' if expiry > now else 'Expired Record'
                else:
                    trust = latest.lifecycle_status.capitalize() + ' Record'
        row = {
            'name': assignment.host.name,
            'role': assignment.role,
            'reference': 'Recorded' if matching else ('Review Required' if binding is not None else 'Not Recorded'),
            'local_grant': local,
            'remote_grant': remote,
            'trust': trust,
        }
        if allow_drafts:
            row['combined_grant'] = combined
        if allow_drafts and binding is None:
            row['link_host_id'] = assignment.host_id
        if allow_drafts and binding is not None and matching and 'No Current Record' in (local, remote, combined):
            row['host_id'] = assignment.host_id
            row['draft_guard'] = draft_selection_guard(
                binding, actor_id=actor_id, connection_id=connection.id, host_id=assignment.host_id
            )
        rows.append(row)
    result = {
        'rows': rows,
        'reference_count': sum(row['reference'] == 'Recorded' for row in rows),
        'execution_authorized': False,
        'combined_batch_available': allow_drafts,
    }
    result['combined_batch_guard'] = combined_batch_guard(result) if allow_drafts else None
    return result


def project_pilot_access_registry(
    progress: dict[str, Any],
    *,
    page: int = 1,
    per_page: int = 5,
    query: str = '',
    role_filter: str = '',
    reference_filter: str = '',
) -> dict[str, Any]:
    """Paginate committed presentation rows only; do not qualify hosts or expand authority."""
    if role_filter not in {'', 'control_plane', 'worker'}:
        raise ValueError('Unsupported host access role filter.')
    labels = {'': '', 'recorded': 'Recorded', 'not_recorded': 'Not Recorded', 'review_required': 'Review Required'}
    if reference_filter not in labels:
        raise ValueError('Unsupported host access reference filter.')
    search = str(query or '').strip()[:80]
    needle = search.casefold()
    rows = progress['rows']
    matching = [
        row
        for row in rows
        if (not role_filter or row['role'] == role_filter)
        and (not reference_filter or row['reference'] == labels[reference_filter])
        and (
            not needle
            or needle in str(row['name']).casefold()
            or needle in str(row['role']).replace('_', ' ').casefold()
        )
    ]
    visible, pagination = paginate_sequence(matching, page=page, per_page=per_page)
    return {
        'rows': visible,
        'pagination': pagination,
        'query': search,
        'role_filter': role_filter,
        'reference_filter': reference_filter,
        'host_count': len(rows),
        'reference_count': progress['reference_count'],
        'execution_authorized': False,
    }


def combined_batch_guard(progress: dict[str, Any] | None) -> str | None:
    """Only a complete, fresh three-host selection may start a new technical cohort."""
    if not progress or len(progress['rows']) != 3:
        return None
    rows = progress['rows']
    if any(
        row.get('reference') != 'Recorded'
        or not row.get('draft_guard')
        or any(row.get(key) != 'No Current Record' for key in ('local_grant', 'remote_grant', 'combined_grant'))
        for row in rows
    ):
        return None
    return payload_fingerprint({'operation': TECHNICAL_PLAYBOOK, 'guards': sorted(row['draft_guard'] for row in rows)})
