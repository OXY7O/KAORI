"""Non-authorizing, rollback-only intake for an exact Development SSH evidence cohort.

This produces an internal metadata selection only. It cannot read secret data,
issue a token, sign, publish, approve a grant, or admit worker execution.
The provider-side operation and independent installer must requalify the
selection under their own separately authorized custody boundaries.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import (
    READ_ONLY_FACTS_OPERATION,
    exact_source_only_credential_draft_current,
)
from app.infrastructure_automation.remote_preflight_source import REMOTE_PLAYBOOK
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision


@dataclass(frozen=True, slots=True, repr=False)
class DraftCohort:
    secret_representation_id: int
    secret_identity_id: str
    secret_version: int
    latest_draft_expiry: datetime
    host_count: int


def _deny() -> ValueError:
    return ValueError('Exact credential evidence cohort is unavailable.')


def qualify_draft_cohort(rows, *, connection_id: int, now: datetime) -> DraftCohort:
    """Require exactly two distinct candidate operations for each of three hosts."""
    if type(connection_id) is not int or connection_id <= 0 or now.utcoffset() is None or len(rows) != 6:
        raise _deny()
    identities = set()
    principals = set()
    policies = set()
    members = {}
    deadlines = []
    allowed = {READ_ONLY_FACTS_OPERATION, REMOTE_PLAYBOOK}
    for policy, target, revision in rows:
        if (
            target.ansible_connection_id != connection_id
            or policy.id != target.policy_id
            or policy.id != revision.policy_id
            or policy.id in policies
            or policy.current_revision != revision.revision_number
            or revision.lifecycle_status != 'draft'
            or target.operation_key not in allowed
            or target.secret_version != 1
            or policy.provider_namespace != ''
            or policy.mount != 'kaori-automation'
            or revision.requested_by_user_id != policy.principal_user_id
            or revision.effective_from.utcoffset() is None
            or revision.effective_until.utcoffset() is None
            or not revision.effective_from <= now < revision.effective_until
        ):
            raise _deny()
        policies.add(policy.id)
        identities.add(
            (
                policy.integration_instance_id,
                target.secret_identity_id,
                target.secret_representation_id,
                target.secret_version,
            )
        )
        principals.add(policy.principal_user_id)
        binding = (target.assignment_id, target.host_revision, target.reference_fingerprint)
        original, operations = members.setdefault(target.host_id, (binding, set()))
        if original != binding or target.operation_key in operations:
            raise _deny()
        operations.add(target.operation_key)
        deadlines.append(revision.effective_until)
    if (
        len(identities) != 1
        or len(principals) != 1
        or len(members) != 3
        or any(ops != allowed for _, ops in members.values())
        or len({binding[0] for binding, _ in members.values()}) != 3
    ):
        raise _deny()
    _, identity, representation, version = next(iter(identities))
    return DraftCohort(representation, identity, version, max(deadlines), len(members))


def qualify_current_draft_cohort(*, connection_id: int, now: datetime) -> DraftCohort:
    """Lock committed current drafts and reuse the canonical target classifier.

    The caller owns the rollback-only transaction. Never invoke native authority
    or retain a DB lock across an operator interaction.
    """
    if not local_security_review_enabled():
        raise _deny()
    policy, target, revision = ScopeAccessPolicy, AutomationCredentialScopeTarget, ScopeAccessPolicyRevision
    rows = db.session.execute(
        select(policy, target, revision)
        .join(target, target.policy_id == policy.id)
        .join(revision, (revision.policy_id == policy.id) & (revision.revision_number == policy.current_revision))
        .where(
            target.ansible_connection_id == connection_id,
            revision.lifecycle_status == 'draft',
            revision.effective_until > now,
        )
        .order_by(policy.id)
        .limit(7)
        .with_for_update(of=(policy, target, revision))
        .execution_options(populate_existing=True)
    ).all()
    cohort = qualify_draft_cohort(rows, connection_id=connection_id, now=now)
    if not all(
        exact_source_only_credential_draft_current(p, t, now=now, remote_candidate=t.operation_key == REMOTE_PLAYBOOK)
        for p, t, _ in rows
    ):
        raise _deny()
    return cohort
