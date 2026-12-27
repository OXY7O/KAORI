"""Review-only exact remote credential grant replacement candidate (#5562).

Retain one active grant per actor/assignment. A future independently admitted
transaction may replace the local active grant with the remote draft atomically.
This module does not write revisions, authorize material or admit a source.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import select

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.credential_grants import (
    _latest_revision,
    review_source_only_credential_grant,
    review_source_only_remote_credential_draft,
)
from app.infrastructure_automation.credential_scope_target import (
    CREDENTIAL_USE_PERMISSION,
    READ_ONLY_FACTS_OPERATION,
)
from app.infrastructure_automation.kubernetes.source_policy import PROFILE_KEY, SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_access_evidence import _AccessBundle, review_source_only_access_preparation
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK
from app.infrastructure_automation.remote_preflight_target import _SourceOnlyRuntimeScope
from app.infrastructure_automation.remote_runtime_preparation import (
    RemoteRuntimePreparation,
    resolve_current_runtime_preparation,
)
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision


@dataclass(frozen=True, slots=True, repr=False)
class _ReplacementMember:
    asset_id: str
    assignment_id: int
    local_policy_id: str
    local_revision: int
    remote_policy_id: str
    remote_revision: int
    fingerprint: str
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class RemoteCredentialTransitionReview:
    fingerprint: str
    preparation_fingerprint: str
    members: tuple[_ReplacementMember, ...]
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _identity(policy: ScopeAccessPolicy, target: AutomationCredentialScopeTarget) -> tuple[object, ...]:
    return (
        policy.principal_user_id,
        policy.integration_instance_id,
        policy.provider_namespace,
        policy.mount,
        policy.scope_level,
        policy.permission_key,
        target.ansible_connection_id,
        target.assignment_id,
        target.host_id,
        target.host_revision,
        target.reference_fingerprint,
        target.secret_identity_id,
        target.secret_representation_id,
        target.secret_version,
        target.profile_key,
    )


def _transition_targets_match(
    local_policy: ScopeAccessPolicy,
    remote_policy: ScopeAccessPolicy,
    local_target: AutomationCredentialScopeTarget | None,
    remote_target: AutomationCredentialScopeTarget | None,
    asset_id: str,
    assignment_id: int,
    connection_id: int,
    actor_id: int,
) -> bool:
    return not (
        local_target is None
        or remote_target is None
        or local_target.policy_id != local_policy.id
        or remote_target.policy_id != remote_policy.id
        or _identity(local_policy, local_target) != _identity(remote_policy, remote_target)
        or local_target.host_id != asset_id
        or local_target.assignment_id != assignment_id
        or local_target.ansible_connection_id != connection_id
        or local_policy.principal_user_id != actor_id
        or local_target.profile_key != PROFILE_KEY
        or (local_target.source_revision, local_target.operation_key)
        != (SOURCE_CANDIDATE_SHA, READ_ONLY_FACTS_OPERATION)
        or (remote_target.source_revision, remote_target.operation_key) != (REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK)
    )


def _replacement_revisions_current(
    revisions: dict[str, ScopeAccessPolicyRevision | None], by_id: dict[str, ScopeAccessPolicy]
) -> bool:
    return not any(
        revision is None
        or revision.revision_number != by_id[policy_id].current_revision
        or revision.effective_from.utcoffset() is None
        or revision.effective_until.utcoffset() is None
        or revision.effective_from >= revision.effective_until
        for policy_id, revision in revisions.items()
    )


def _overlapping_active_revision(
    revisions: dict[str, ScopeAccessPolicyRevision | None],
    excluded_policy_id: str,
    replacement: ScopeAccessPolicyRevision,
) -> bool:
    for policy_id, revision in revisions.items():
        if (
            policy_id != excluded_policy_id
            and revision is not None
            and revision.lifecycle_status == 'active'
            and revision.effective_from < replacement.effective_until
            and replacement.effective_from < revision.effective_until
        ):
            return True
    return False


def _review_member(
    *,
    actor_id: int,
    checker_id: int,
    connection_id: int,
    member: RemoteFactsTarget,
    now: datetime,
    _bundle: _AccessBundle | None = None,
) -> _ReplacementMember | None:
    assignment_id = int(member.alias.removeprefix('kaori-'))
    if _bundle is None:
        access = review_source_only_access_preparation(
            actor_user_id=actor_id, connection_id=connection_id, assignment_id=assignment_id, now=now
        )
        local = review_source_only_credential_grant(
            actor_user_id=actor_id, connection_id=connection_id, assignment_id=assignment_id, now=now
        )
        remote = review_source_only_remote_credential_draft(
            actor_user_id=actor_id, connection_id=connection_id, assignment_id=assignment_id, now=now
        )
    else:
        if (_bundle.actor_user_id, _bundle.connection_id, _bundle.assignment_id) != (
            actor_id,
            connection_id,
            assignment_id,
        ):
            return None
        access, local, remote = _bundle.access, _bundle.local, _bundle.remote
    if (
        access is None
        or local is None
        or remote is None
        or access.execution_authorized is not False
        or remote.execution_authorized is not False
        or local.policy_id == remote.policy_id
        or local.evidence != remote.evidence
    ):
        return None

    # Do not filter by operation before examining the complete bounded
    # policy set. Future overlapping active grants also block replacement.
    policies = (
        db.session.execute(
            select(ScopeAccessPolicy)
            .join(AutomationCredentialScopeTarget, AutomationCredentialScopeTarget.policy_id == ScopeAccessPolicy.id)
            .where(
                ScopeAccessPolicy.principal_user_id == actor_id,
                ScopeAccessPolicy.permission_key == CREDENTIAL_USE_PERMISSION,
                ScopeAccessPolicy.scope_level == 'automation_credential',
                AutomationCredentialScopeTarget.ansible_connection_id == connection_id,
                AutomationCredentialScopeTarget.assignment_id == assignment_id,
            )
            .order_by(ScopeAccessPolicy.id)
            .limit(33)
            .with_for_update(of=ScopeAccessPolicy)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    by_id = {policy.id: policy for policy in policies}
    if len(policies) > 32 or local.policy_id not in by_id or remote.policy_id not in by_id:
        return None
    local_policy, remote_policy = by_id[local.policy_id], by_id[remote.policy_id]
    local_target = db.session.get(
        AutomationCredentialScopeTarget, local.policy_id, populate_existing=True, with_for_update=True
    )
    remote_target = db.session.get(
        AutomationCredentialScopeTarget, remote.policy_id, populate_existing=True, with_for_update=True
    )
    if not _transition_targets_match(
        local_policy,
        remote_policy,
        local_target,
        remote_target,
        member.asset_id,
        assignment_id,
        connection_id,
        actor_id,
    ):
        return None

    revisions = {policy.id: _latest_revision(policy.id) for policy in policies}
    if not _replacement_revisions_current(revisions, by_id):
        return None
    local_revision, remote_revision = revisions[local.policy_id], revisions[remote.policy_id]
    if (
        local_revision is None
        or remote_revision is None
        or local_revision.lifecycle_status != 'active'
        or remote_revision.lifecycle_status != 'draft'
        or local_revision.revision_number != local.revision
        or remote_revision.revision_number != remote.revision
        or checker_id in (actor_id, remote_revision.requested_by_user_id)
        or remote_revision.approved_by_user_id is not None
        or remote_revision.approved_at is not None
        or remote_revision.credential_evidence_ref is not None
        or not remote_revision.effective_from <= now < remote_revision.effective_until
    ):
        return None
    if _overlapping_active_revision(revisions, local.policy_id, remote_revision):
        return None
    expires = min(access.expires_at, local.expires_at, remote.expires_at, local.evidence.expires_at)
    if expires <= now:
        return None
    fingerprint = sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.remote_credential_replacement_member.v1',
                'actor_id': actor_id,
                'checker_id': checker_id,
                'connection_id': connection_id,
                'assignment_id': assignment_id,
                'asset_id': member.asset_id,
                'role': member.role,
                'access_fingerprint': access.fingerprint,
                'local_policy_id': local.policy_id,
                'local_revision': local.revision,
                'remote_policy_id': remote.policy_id,
                'remote_revision': remote.revision,
                'expires_at': expires.isoformat(),
            }
        )
    ).hexdigest()
    return _ReplacementMember(
        member.asset_id,
        assignment_id,
        local.policy_id,
        local.revision,
        remote.policy_id,
        remote.revision,
        fingerprint,
        expires,
    )


def _review_prepared_replacement_pass(
    preparation: RemoteRuntimePreparation,
    *,
    maker_id: int,
    checker_id: int,
    connection_id: int,
    _scope: _SourceOnlyRuntimeScope | None = None,
) -> RemoteCredentialTransitionReview | None:
    """One complete replacement evaluation for this same locked preparation."""
    if not lock_explicit_permissions(checker_id, {'roles.manage', 'users.manage'}):
        return None
    targets = _qualified_targets(preparation.targets)
    bundles = {}
    if _scope is not None:
        if (
            not _scope._same_transaction()
            or _scope.intent.actor_id != maker_id
            or _scope.intent.connection_id != connection_id
            or _qualified_targets(_scope.targets) != targets
            or len(_scope.access_bundles) != len(targets)
        ):
            return None
        bundles = {bundle.assignment_id: bundle for bundle in _scope.access_bundles}
        if set(bundles) != {int(alias.removeprefix('kaori-')) for alias in targets}:
            return None
    members = []
    now = datetime.now(UTC)
    for alias in sorted(targets):
        member = _review_member(
            actor_id=maker_id,
            checker_id=checker_id,
            connection_id=connection_id,
            member=targets[alias],
            now=now,
            **({'_bundle': bundles[int(alias.removeprefix('kaori-'))]} if _scope is not None else {}),
        )
        if member is None:
            return None
        members.append(member)
    policy_ids = {identity for member in members for identity in (member.local_policy_id, member.remote_policy_id)}
    if len(policy_ids) != 6:
        return None
    expires = min(preparation.expires_at, *(member.expires_at for member in members))
    if expires <= datetime.now(UTC):
        return None
    fingerprint = sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.remote_credential_transition_review.v1',
                'preparation_fingerprint': preparation.fingerprint,
                'members': [member.fingerprint for member in members],
                'expires_at': expires.isoformat(),
            }
        )
    ).hexdigest()
    return RemoteCredentialTransitionReview(fingerprint, preparation.fingerprint, tuple(members), expires)


def review_remote_credential_transition(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> RemoteCredentialTransitionReview | None:
    """Resolve the exact three replacement pairs under existing preparation locks.

    The caller owns a clean read-committed PostgreSQL transaction and
    authenticated actor/deployment identities. Never mutate local/draft grants.
    Independent accepted source, operation authority and a separate admitted
    revision transition/currentness contract remain required.
    """
    try:
        if (
            type(maker_id) is not int
            or type(checker_id) is not int
            or maker_id <= 0
            or checker_id <= 0
            or maker_id == checker_id
        ):
            return None
        preparation = resolve_current_runtime_preparation(
            connection_id=connection_id,
            maker_id=maker_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
        )
        if preparation is None:
            return None
        first = _review_prepared_replacement_pass(
            preparation, maker_id=maker_id, checker_id=checker_id, connection_id=connection_id
        )
        if first is None:
            return None
        final_preparation = resolve_current_runtime_preparation(
            connection_id=connection_id,
            maker_id=maker_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
        )
        if final_preparation is None or final_preparation != preparation:
            return None
        final = _review_prepared_replacement_pass(
            final_preparation, maker_id=maker_id, checker_id=checker_id, connection_id=connection_id
        )
        if final is None or final != first or final.expires_at <= datetime.now(UTC):
            return None
        return final
    except Exception:
        return None
