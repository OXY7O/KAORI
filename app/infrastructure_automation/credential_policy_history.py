"""Locked, paged automation-credential history; no grant or provider authority.

Keep expired immutable records, validate every latest pointer and preserve the
32-record bound on potentially relevant drafts/active records. Read in stable
policy-id order, then lock latest revisions in the same order. A database
failure or inconsistent pointer is a refusal, never a truncated success.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import and_, func, select
from sqlalchemy.orm import lazyload

from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision

# Paging is a transport optimization only. The independent eligibility
# cardinality limit must not grow with retained immutable history.
_PAGE = 64
_MAX_RELEVANT = 32


def locked_credential_policy_history(
    *,
    actor_id: int,
    connection_id: int,
    assignment_id: int,
    relevant_at: datetime,
    remote_only: bool = False,
    combined_remote_only: bool = False,
    exclude_policy_id: str | None = None,
) -> list[tuple[ScopeAccessPolicy, ScopeAccessPolicyRevision]] | None:
    """Full immutable cohort, batched latest revision locks; caller owns transaction.

    No lifecycle/operation eligibility is inferred here. All history remains
    visible to the caller's overlap, remote-active, and exact-selector checks.
    The bound applies to active or draft intervals that have not ended at the
    caller's evaluation boundary, including future-dated records.
    """
    if (
        not isinstance(relevant_at, datetime)
        or relevant_at.utcoffset() is None
        or type(combined_remote_only) is not bool
        or (remote_only and combined_remote_only)
    ):
        return None
    query = (
        select(ScopeAccessPolicy)
        .join(AutomationCredentialScopeTarget, AutomationCredentialScopeTarget.policy_id == ScopeAccessPolicy.id)
        .where(
            ScopeAccessPolicy.principal_user_id == actor_id,
            ScopeAccessPolicy.permission_key == CREDENTIAL_USE_PERMISSION,
            ScopeAccessPolicy.scope_level == 'automation_credential',
            AutomationCredentialScopeTarget.ansible_connection_id == connection_id,
            AutomationCredentialScopeTarget.assignment_id == assignment_id,
        )
        .options(lazyload(ScopeAccessPolicy.revisions))
        .order_by(ScopeAccessPolicy.id)
        .limit(_PAGE)
        .with_for_update(of=ScopeAccessPolicy)
        .execution_options(populate_existing=True)
    )
    if remote_only:
        query = query.where(
            AutomationCredentialScopeTarget.source_revision == REMOTE_CANDIDATE_SHA,
            AutomationCredentialScopeTarget.operation_key == REMOTE_PLAYBOOK,
        )
    if combined_remote_only:
        query = query.where(
            AutomationCredentialScopeTarget.source_revision == TECHNICAL_CANDIDATE_SHA,
            AutomationCredentialScopeTarget.operation_key == TECHNICAL_PLAYBOOK,
        )
    if exclude_policy_id is not None:
        query = query.where(ScopeAccessPolicy.id != exclude_policy_id)
    policies = []
    cursor = None
    while True:
        page = db.session.scalars(query if cursor is None else query.where(ScopeAccessPolicy.id > cursor)).all()
        policies.extend(page)
        if len(page) < _PAGE:
            break
        next_cursor = page[-1].id
        if cursor is not None and next_cursor <= cursor:
            return None
        cursor = next_cursor

    result = []
    relevant = 0
    for offset in range(0, len(policies), _PAGE):
        batch = policies[offset : offset + _PAGE]
        ids = [policy.id for policy in batch]
        newest = (
            select(
                ScopeAccessPolicyRevision.policy_id.label('policy_id'),
                func.max(ScopeAccessPolicyRevision.revision_number).label('revision_number'),
            )
            .where(ScopeAccessPolicyRevision.policy_id.in_(ids))
            .group_by(ScopeAccessPolicyRevision.policy_id)
            .subquery()
        )
        rows = db.session.scalars(
            select(ScopeAccessPolicyRevision)
            .join(
                newest,
                and_(
                    ScopeAccessPolicyRevision.policy_id == newest.c.policy_id,
                    ScopeAccessPolicyRevision.revision_number == newest.c.revision_number,
                ),
            )
            .order_by(ScopeAccessPolicyRevision.policy_id)
            .with_for_update(of=ScopeAccessPolicyRevision)
            .execution_options(populate_existing=True)
        ).all()
        by_id = {row.policy_id: row for row in rows}
        if len(rows) != len(batch) or set(by_id) != set(ids):
            return None
        for policy in batch:
            revision = by_id[policy.id]
            if (
                revision.revision_number != policy.current_revision
                or revision.effective_from.utcoffset() is None
                or revision.effective_until.utcoffset() is None
                or revision.effective_from >= revision.effective_until
            ):
                return None
            if revision.lifecycle_status in ('active', 'draft') and revision.effective_until > relevant_at:
                relevant += 1
                if relevant > _MAX_RELEVANT:
                    return None
            result.append((policy, revision))
    return result
