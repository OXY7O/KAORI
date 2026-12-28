"""Non-authorizing post-replacement consistency candidate (#5562).

A future admitted transaction owner must supply its freshly reviewed, locked
predecessor scope, stage all six revisions and mandatory audit, and call this
reader before commit. No source acceptance, grant writer or material access.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import select, text, tuple_

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import (
    resolve_combined_remote_draft_credential_evidence,
    resolve_source_only_credential_evidence,
)
from app.infrastructure_automation.credential_policy_history import locked_credential_policy_history
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION, READ_ONLY_FACTS_OPERATION
from app.infrastructure_automation.kubernetes.source_policy import PROFILE_KEY, SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_attempt_authority import ConsumedAttemptAuthority, consumed_attempt_current
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_credential_transition import (
    RemoteCredentialTransitionReview,
    _identity,
    _overlapping_active_revision,
    _replacement_revisions_current,
    _ReplacementMember,
)
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK
from app.infrastructure_automation.ssh_trust_authority import ConsoleEvidence
from app.infrastructure_automation.ssh_trust_lifecycle import review_source_only_console_trust
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.secrets_pki.issuer_authority import TypedCredentialEvidence


@dataclass(frozen=True, slots=True, repr=False)
class _ReplacementMemberSelection:
    """Exact public evidence from this one fully qualified locked pass."""

    assignment_id: int
    asset_id: str
    local_policy_id: str
    remote_policy_id: str
    remote_active_revision: int
    proof: TypedCredentialEvidence
    trust: ConsoleEvidence


@dataclass(frozen=True, slots=True, repr=False)
class _ReplacementReadback:
    fingerprint: str
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False
    members: tuple[_ReplacementMemberSelection, ...] = ()


def _locked_replacement_rows(
    local_id: str, remote_id: str, local_revision: int, remote_revision: int
) -> (
    tuple[
        AutomationCredentialScopeTarget,
        AutomationCredentialScopeTarget,
        ScopeAccessPolicyRevision,
        ScopeAccessPolicyRevision,
    ]
    | None
):
    """Two exact locked reads in stable policy order, within one existing pass.

    The complete history cohort was already locked by the caller. Preserve
    separate target and predecessor revision locks, and require the exact
    two row sets; no state filter or missing-row substitution.
    """
    if (
        not isinstance(local_id, str)
        or not isinstance(remote_id, str)
        or not local_id
        or not remote_id
        or local_id == remote_id
        or type(local_revision) is not int
        or type(remote_revision) is not int
        or local_revision <= 0
        or remote_revision <= 0
    ):
        return None
    ids = {local_id, remote_id}
    targets = db.session.scalars(
        select(AutomationCredentialScopeTarget)
        .where(AutomationCredentialScopeTarget.policy_id.in_(sorted(ids)))
        .order_by(AutomationCredentialScopeTarget.policy_id)
        .with_for_update(of=AutomationCredentialScopeTarget)
        .execution_options(populate_existing=True)
    ).all()
    by_target = {row.policy_id: row for row in targets}
    if len(targets) != 2 or set(by_target) != ids:
        return None
    identities = {(local_id, local_revision), (remote_id, remote_revision)}
    revisions = db.session.scalars(
        select(ScopeAccessPolicyRevision)
        .where(
            tuple_(ScopeAccessPolicyRevision.policy_id, ScopeAccessPolicyRevision.revision_number).in_(
                sorted(identities)
            )
        )
        .order_by(ScopeAccessPolicyRevision.policy_id, ScopeAccessPolicyRevision.revision_number)
        .with_for_update(of=ScopeAccessPolicyRevision)
        .execution_options(populate_existing=True)
    ).all()
    by_revision = {(row.policy_id, row.revision_number): row for row in revisions}
    if len(revisions) != 2 or set(by_revision) != identities:
        return None
    return (
        by_target[local_id],
        by_target[remote_id],
        by_revision[(local_id, local_revision)],
        by_revision[(remote_id, remote_revision)],
    )


def _window(row: ScopeAccessPolicyRevision) -> tuple[datetime, datetime]:
    return row.effective_from, row.effective_until


def _readback_targets_match(
    local: ScopeAccessPolicy,
    remote: ScopeAccessPolicy,
    local_target: AutomationCredentialScopeTarget,
    remote_target: AutomationCredentialScopeTarget,
    member: _ReplacementMember,
    actor_id: int,
    connection_id: int,
    *,
    _combined_candidate: bool = False,
) -> bool:
    return not (
        local_target.policy_id != local.id
        or remote_target.policy_id != remote.id
        or _identity(local, local_target) != _identity(remote, remote_target)
        or local.principal_user_id != actor_id
        or local.permission_key != CREDENTIAL_USE_PERMISSION
        or local.scope_level != 'automation_credential'
        or local_target.ansible_connection_id != connection_id
        or local_target.assignment_id != member.assignment_id
        or local_target.host_id != member.asset_id
        or local_target.profile_key != PROFILE_KEY
        or (local_target.source_revision, local_target.operation_key)
        != (SOURCE_CANDIDATE_SHA, READ_ONLY_FACTS_OPERATION)
        or (remote_target.source_revision, remote_target.operation_key)
        != (
            (TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK)
            if _combined_candidate
            else (REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK)
        )
    )


def _readback_revisions_match(
    old_local: ScopeAccessPolicyRevision,
    old_remote: ScopeAccessPolicyRevision,
    revoked: ScopeAccessPolicyRevision,
    active: ScopeAccessPolicyRevision,
    member: _ReplacementMember,
    actor_id: int,
    checker_id: int,
    now: datetime,
) -> bool:
    return not (
        old_local.lifecycle_status != 'active'
        or old_remote.lifecycle_status != 'draft'
        or revoked.lifecycle_status != 'revoked'
        or active.lifecycle_status != 'active'
        or revoked.revision_number != member.local_revision + 1
        or active.revision_number != member.remote_revision + 1
        or _window(revoked) != _window(old_local)
        or _window(active) != _window(old_remote)
        or revoked.requested_by_user_id != checker_id
        or revoked.change_reason != 'revocation'
        or revoked.approved_by_user_id != old_local.approved_by_user_id
        or revoked.approved_at != old_local.approved_at
        or revoked.credential_evidence_ref is not None
        or old_remote.approved_by_user_id is not None
        or old_remote.approved_at is not None
        or old_remote.credential_evidence_ref is not None
        or active.requested_by_user_id != old_remote.requested_by_user_id
        or active.change_reason != old_remote.change_reason
        or active.approved_by_user_id != checker_id
        or checker_id in (actor_id, active.requested_by_user_id)
        or active.approved_at is None
        or active.approved_at.utcoffset() is None
        or not active.effective_from <= active.approved_at <= now < active.effective_until
        or not old_local.effective_from <= active.approved_at < old_local.effective_until
        or not lock_explicit_permissions(active.requested_by_user_id, {'roles.manage', 'users.manage'})
    )


def _review_replaced_member(
    *,
    member: _ReplacementMember,
    actor_id: int,
    checker_id: int,
    connection_id: int,
    now: datetime,
    _combined_candidate: bool = False,
) -> _ReplacementReadback | None:
    cohort = locked_credential_policy_history(
        actor_id=actor_id, connection_id=connection_id, assignment_id=member.assignment_id, relevant_at=now
    )
    if cohort is None:
        return None
    by_id = {policy.id: policy for policy, _ in cohort}
    if (
        member.local_policy_id == member.remote_policy_id
        or member.local_policy_id not in by_id
        or member.remote_policy_id not in by_id
    ):
        return None
    local, remote = by_id[member.local_policy_id], by_id[member.remote_policy_id]
    rows = _locked_replacement_rows(local.id, remote.id, member.local_revision, member.remote_revision)
    if rows is None:
        return None
    local_target, remote_target, old_local, old_remote = rows
    if not _readback_targets_match(
        local,
        remote,
        local_target,
        remote_target,
        member,
        actor_id,
        connection_id,
        _combined_candidate=_combined_candidate,
    ):
        return None

    latest = {policy.id: revision for policy, revision in cohort}
    if not _replacement_revisions_current(latest, by_id):
        return None
    revoked, active = latest[local.id], latest[remote.id]
    if revoked is None or active is None:
        return None
    if not _readback_revisions_match(old_local, old_remote, revoked, active, member, actor_id, checker_id, now):
        return None
    if active.approved_at is None:
        return None

    if _overlapping_active_revision(latest, remote.id, active):
        return None
    # The draft proof reader qualifies only the fixed remote selector and
    # independent typed provider evidence, not the policy's lifecycle state.
    proof = (
        resolve_combined_remote_draft_credential_evidence(remote, remote_target, now=now)
        if _combined_candidate
        else resolve_source_only_credential_evidence(remote, remote_target, now=now, remote_candidate=True)
    )
    # Console trust is independent of local grant activation. The local
    # predecessor is used only for its exact immutable reference selector.
    trust = review_source_only_console_trust(local, local_target, now=now)
    if (
        proof is None
        or trust is None
        or proof.evidence_ref != active.credential_evidence_ref
        or proof.evidence_ref != old_local.credential_evidence_ref
        or not proof.issued_at <= active.approved_at <= now < active.effective_until <= proof.expires_at
    ):
        return None
    expires = min(member.expires_at, active.effective_until, proof.expires_at, trust.expires_at)
    if expires <= now:
        return None
    fingerprint = sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_credential_replacement_readback_member.v1'
                if _combined_candidate
                else 'kaori.automation.remote_credential_replacement_readback_member.v1',
                'predecessor_fingerprint': member.fingerprint,
                'actor_id': actor_id,
                'checker_id': checker_id,
                'connection_id': connection_id,
                'assignment_id': member.assignment_id,
                'asset_id': member.asset_id,
                'local_policy_id': local.id,
                'local_revoked_revision': revoked.revision_number,
                'remote_policy_id': remote.id,
                'remote_active_revision': active.revision_number,
                'credential_evidence_ref': proof.evidence_ref,
                'trust_revision': trust.target.revision_number,
                'trust_evidence_ref': trust.evidence_ref,
                'expires_at': expires.isoformat(),
            }
        )
    ).hexdigest()
    return _ReplacementReadback(
        fingerprint,
        expires,
        members=(
            _ReplacementMemberSelection(
                member.assignment_id, member.asset_id, local.id, remote.id, active.revision_number, proof, trust
            ),
        ),
    )


def _replacement_scope_current(
    review: RemoteCredentialTransitionReview,
    actor_id: int,
    checker_id: int,
    connection_id: int,
    now: datetime,
    _consumed: ConsumedAttemptAuthority | None = None,
) -> bool:
    return not (
        type(review) is not RemoteCredentialTransitionReview
        or review.execution_authorized is not False
        or review.mutation_authorized is not False
        or len(review.members) != 3
        or len({member.assignment_id for member in review.members}) != 3
        or len({member.asset_id for member in review.members}) != 3
        or len(
            {identity for member in review.members for identity in (member.local_policy_id, member.remote_policy_id)}
        )
        != 6
        or (review.expires_at <= now if _consumed is None else not consumed_attempt_current(_consumed, now=now))
        or any(type(value) is not int or value <= 0 for value in (actor_id, checker_id, connection_id))
        or actor_id == checker_id
    )


def _review_replacement_readback(
    *,
    review: RemoteCredentialTransitionReview,
    actor_id: int,
    checker_id: int,
    connection_id: int,
    _consumed: ConsumedAttemptAuthority | None = None,
) -> _ReplacementReadback | None:
    """Verify an initial replacement inside its caller-owned transaction.

    Historical review must originate from the same locked transaction;
    this reader cannot prove that provenance or serve as admission.
    Caller must roll back on denial. No automatic recovery or resurrection.
    """
    try:
        session = db.session()
        now = datetime.now(UTC)
        if (
            not _replacement_scope_current(review, actor_id, checker_id, connection_id, now, _consumed)
            or not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
            or not lock_explicit_permissions(
                actor_id, {CREDENTIAL_USE_PERMISSION, 'secrets_pki.view', 'inventory.view', 'jobs.execute'}
            )
            or not lock_explicit_permissions(checker_id, {'roles.manage', 'users.manage'})
        ):
            return None
        results = []
        for member in sorted(review.members, key=lambda item: item.assignment_id):
            result = _review_replaced_member(
                member=member,
                actor_id=actor_id,
                checker_id=checker_id,
                connection_id=connection_id,
                now=datetime.now(UTC),
            )
            if result is None or (_consumed is not None and _consumed.expires_at > result.expires_at):
                return None
            results.append(result)
        expires = min(review.expires_at, *(result.expires_at for result in results))
        if (
            expires <= datetime.now(UTC)
            if _consumed is None
            else not consumed_attempt_current(_consumed, now=datetime.now(UTC))
        ):
            return None
        fingerprint = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.remote_credential_replacement_readback.v1',
                    'transition_review_fingerprint': review.fingerprint,
                    'members': [result.fingerprint for result in results],
                    'expires_at': expires.isoformat(),
                }
            )
        ).hexdigest()
        return _ReplacementReadback(
            fingerprint, expires, members=tuple(member for result in results for member in result.members)
        )
    except Exception:
        return None
