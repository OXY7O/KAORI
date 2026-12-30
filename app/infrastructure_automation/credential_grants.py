"""Governed automation credential lifecycle candidate (#5184).

Infrastructure Automation qualifies its exact committed target; Access owns
the canonical grant lifecycle primitives and mandatory Activity Audit.
Local activation is explicitly gated; no provider material or dispatch.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hmac import compare_digest
from uuid import uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import load_only

from app.access.scope_policy import lock_explicit_permissions
from app.access.scoped_grants import (
    ScopedGrantRejected,
    ScopeGrantValidity,
    commit_scope_grant_transition,
    qualify_scope_grant_validity,
    require_scope_grant_administrator,
    require_scope_grant_principal,
    stage_scope_grant_transition,
)
from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import (
    resolve_combined_remote_draft_credential_evidence,
    resolve_current_credential_evidence,
    resolve_remote_draft_credential_evidence,
    resolve_source_only_credential_evidence,
)
from app.infrastructure_automation.credential_policy_history import locked_credential_policy_history
from app.infrastructure_automation.credential_scope_target import (
    CREDENTIAL_USE_PERMISSION,
    READ_ONLY_FACTS_OPERATION,
    exact_combined_remote_draft_current,
    exact_credential_target_current,
    exact_remote_credential_draft_current,
    exact_source_only_credential_draft_current,
)
from app.infrastructure_automation.host_enrollment import get_scoped_host_assignment
from app.infrastructure_automation.kubernetes.source_policy import PROFILE_KEY, SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_PLAYBOOK
from app.infrastructure_automation.security_review import (
    begin_security_review_transaction,
    is_local_super_checker,
    local_security_review_enabled,
)
from app.models.automation import AutomationHostAccessBinding
from app.models.integration import IntegrationInstance
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.models.secrets_pki import SecretProviderRepresentation
from app.models.user import User
from app.platform_operations.notifications.service import stage_operational_activity
from app.secrets_pki.issuer_authority import TypedCredentialEvidence


@dataclass(frozen=True, slots=True, repr=False)
class CredentialGrantIntent:
    connection_id: int
    host_id: str
    expected_host_revision: str
    expected_reference_fingerprint: str


def request_automation_credential_grant(
    *,
    actor_user_id: int,
    principal_user_id: int,
    intent: CredentialGrantIntent,
    validity: ScopeGrantValidity,
    reason_code: str,
    allow_source_only_preparation: bool = False,
) -> ScopeAccessPolicy:
    """Record an exact draft and mandatory audit, never an active credential grant.

    The caller supplies authenticated identities and an opaque host selection,
    not a provider path, material, operation, scope or approval flag.
    """
    return _request_credential_grant(
        actor_user_id=actor_user_id,
        principal_user_id=principal_user_id,
        intent=intent,
        validity=validity,
        reason_code=reason_code,
        remote_candidate=False,
        allow_source_only_preparation=allow_source_only_preparation,
    )


def request_remote_credential_grant_draft(
    *,
    actor_user_id: int,
    principal_user_id: int,
    intent: CredentialGrantIntent,
    validity: ScopeGrantValidity,
    reason_code: str,
    allow_source_only_preparation: bool = False,
) -> ScopeAccessPolicy:
    """Record a distinct, disabled remote-operation candidate draft.

    Only the fixed source candidate is selectable. Existing grant approval
    and runtime review deliberately reject this operation/revision.
    """
    if not local_security_review_enabled():
        raise ScopedGrantRejected('Remote credential draft is unavailable.')
    return _request_credential_grant(
        actor_user_id=actor_user_id,
        principal_user_id=principal_user_id,
        intent=intent,
        validity=validity,
        reason_code=reason_code,
        remote_candidate=True,
        allow_source_only_preparation=allow_source_only_preparation,
    )


def request_combined_remote_credential_grant_draft(
    *,
    actor_user_id: int,
    principal_user_id: int,
    intent: CredentialGrantIntent,
    validity: ScopeGrantValidity,
    reason_code: str,
) -> ScopeAccessPolicy:
    """Distinct exact v4 draft only. It cannot use the existing approval or facts evaluator."""
    if not local_security_review_enabled():
        raise ScopedGrantRejected('Combined remote credential draft is unavailable.')
    return _request_credential_grant(
        actor_user_id=actor_user_id,
        principal_user_id=principal_user_id,
        intent=intent,
        validity=validity,
        reason_code=reason_code,
        remote_candidate=True,
        allow_source_only_preparation=True,
        combined_remote_candidate=True,
    )


def _request_credential_grant(
    *,
    actor_user_id: int,
    principal_user_id: int,
    intent: CredentialGrantIntent,
    validity: ScopeGrantValidity,
    reason_code: str,
    remote_candidate: bool,
    allow_source_only_preparation: bool,
    combined_remote_candidate: bool = False,
    _stage_only: bool = False,
) -> ScopeAccessPolicy:
    committed = False
    try:
        if (
            type(allow_source_only_preparation) is not bool
            or type(combined_remote_candidate) is not bool
            or type(_stage_only) is not bool
            or (_stage_only and not allow_source_only_preparation)
            or (combined_remote_candidate and not (remote_candidate and allow_source_only_preparation))
        ):
            raise ScopedGrantRejected('Grant intent is invalid.')
        if allow_source_only_preparation and not _stage_only:
            begin_security_review_transaction()
        if allow_source_only_preparation:
            required = {
                actor_user_id: {'roles.manage', 'users.manage'},
            }
            required.setdefault(principal_user_id, set()).update(
                {CREDENTIAL_USE_PERMISSION, 'secrets_pki.view', 'inventory.view', 'jobs.execute'}
            )
            for user_id, permissions in sorted(required.items()):
                if not lock_explicit_permissions(user_id, permissions):
                    raise ScopedGrantRejected('Grant actors are unavailable.')
        require_scope_grant_administrator(actor_user_id)
        for permission in (CREDENTIAL_USE_PERMISSION, 'secrets_pki.view', 'inventory.view', 'jobs.execute'):
            require_scope_grant_principal(principal_user_id, permission)
        if not isinstance(intent, CredentialGrantIntent):
            raise ScopedGrantRejected('Grant intent is invalid.')
        now = datetime.now(UTC)
        starts, ends = qualify_scope_grant_validity(validity, reason_code, now=now)
        assignment = get_scoped_host_assignment(intent.connection_id, intent.host_id)
        if assignment is None:
            raise ScopedGrantRejected('Grant target is unavailable.')
        binding = db.session.get(AutomationHostAccessBinding, assignment.id, populate_existing=True)
        if (
            binding is None
            or binding.host_revision != intent.expected_host_revision
            or binding.reference_fingerprint != intent.expected_reference_fingerprint
        ):
            raise ScopedGrantRejected('Grant target is unavailable.')
        representation = db.session.get(
            SecretProviderRepresentation,
            binding.secret_representation_id,
            populate_existing=True,
            options=[
                load_only(
                    SecretProviderRepresentation.id,
                    SecretProviderRepresentation.integration_instance_id,
                    SecretProviderRepresentation.provider_namespace,
                    SecretProviderRepresentation.mount,
                    SecretProviderRepresentation.secret_identity_id,
                )
            ],
        )
        if representation is None:
            raise ScopedGrantRejected('Grant target is unavailable.')
        policy = ScopeAccessPolicy()
        policy.id = str(uuid4())
        policy.principal_user_id = principal_user_id
        policy.permission_key = CREDENTIAL_USE_PERMISSION
        policy.integration_instance_id = representation.integration_instance_id
        policy.scope_level = 'automation_credential'
        policy.provider_namespace = representation.provider_namespace
        policy.mount = representation.mount
        policy.current_revision = 1
        target = AutomationCredentialScopeTarget()
        target.policy_id = policy.id
        target.ansible_connection_id = intent.connection_id
        target.assignment_id = assignment.id
        target.host_id = assignment.host_id
        target.host_revision = binding.host_revision
        target.reference_fingerprint = binding.reference_fingerprint
        target.secret_identity_id = representation.secret_identity_id
        target.secret_representation_id = representation.id
        target.secret_version = binding.secret_version
        target.source_revision = (
            TECHNICAL_CANDIDATE_SHA
            if combined_remote_candidate
            else (REMOTE_CANDIDATE_SHA if remote_candidate else SOURCE_CANDIDATE_SHA)
        )
        target.profile_key = PROFILE_KEY
        target.operation_key = (
            TECHNICAL_PLAYBOOK
            if combined_remote_candidate
            else (REMOTE_PLAYBOOK if remote_candidate else READ_ONLY_FACTS_OPERATION)
        )
        qualify_target = exact_remote_credential_draft_current if remote_candidate else exact_credential_target_current
        qualified = (
            exact_combined_remote_draft_current(policy, target, now=now)
            if combined_remote_candidate
            else (
                exact_source_only_credential_draft_current(policy, target, now=now, remote_candidate=remote_candidate)
                if allow_source_only_preparation
                else qualify_target(policy, target, now=now)
            )
        )
        if not qualified:
            raise ScopedGrantRejected('Grant target is unavailable.')
        if allow_source_only_preparation:
            # The local advisory lock and exact target locks are already held.
            # Reject overlapping current records, including older host revisions.
            existing = db.session.scalar(
                select(ScopeAccessPolicy.id)
                .join(
                    AutomationCredentialScopeTarget, AutomationCredentialScopeTarget.policy_id == ScopeAccessPolicy.id
                )
                .join(
                    ScopeAccessPolicyRevision,
                    (ScopeAccessPolicyRevision.policy_id == ScopeAccessPolicy.id)
                    & (ScopeAccessPolicyRevision.revision_number == ScopeAccessPolicy.current_revision),
                )
                .where(
                    ScopeAccessPolicy.principal_user_id == principal_user_id,
                    ScopeAccessPolicy.permission_key == CREDENTIAL_USE_PERMISSION,
                    ScopeAccessPolicy.scope_level == 'automation_credential',
                    AutomationCredentialScopeTarget.ansible_connection_id == intent.connection_id,
                    AutomationCredentialScopeTarget.assignment_id == assignment.id,
                    AutomationCredentialScopeTarget.source_revision == target.source_revision,
                    AutomationCredentialScopeTarget.operation_key == target.operation_key,
                    ScopeAccessPolicyRevision.lifecycle_status.in_(('draft', 'active')),
                    ScopeAccessPolicyRevision.effective_from < ends,
                    ScopeAccessPolicyRevision.effective_until > starts,
                )
                .limit(1)
            )
            if existing is not None:
                raise ScopedGrantRejected('An overlapping credential record already exists.')
        revision = ScopeAccessPolicyRevision()
        revision.policy = policy
        revision.revision_number = 1
        revision.lifecycle_status = 'draft'
        revision.effective_from = starts
        revision.effective_until = ends
        revision.requested_by_user_id = actor_user_id
        revision.change_reason = reason_code
        db.session.add_all((policy, revision))
        db.session.flush()
        db.session.add(target)
        db.session.flush()
        transition = stage_scope_grant_transition if _stage_only else commit_scope_grant_transition
        transition(
            actor_user_id=actor_user_id,
            policy=policy,
            revision_number=1,
            event_type='access_scope_grant_requested',
            label='Scoped Grant Requested',
        )
        committed = True
    finally:
        if not committed:
            db.session.rollback()
    return policy


def request_combined_credential_batch(
    *, actor_user_id: int, connection_id: int, expected_guard: str, validity: ScopeGrantValidity
) -> int:
    """Record one exact six-draft technical cohort, atomically with its six audit events."""
    from app.infrastructure_automation.pilot_access_progress import (
        combined_batch_guard,
        committed_pilot_access_progress,
        draft_selection_guard,
    )

    committed = False
    try:
        begin_security_review_transaction()
        if not lock_explicit_permissions(
            actor_user_id,
            {
                'roles.manage',
                'users.manage',
                'integrations.manage',
                CREDENTIAL_USE_PERMISSION,
                'secrets_pki.view',
                'inventory.view',
                'jobs.execute',
            },
        ):
            raise ScopedGrantRejected('Grant actors are unavailable.')
        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
        if connection is None:
            raise ScopedGrantRejected('Grant target is unavailable.')
        progress = committed_pilot_access_progress(connection, actor_id=actor_user_id, can_request_drafts=True)
        actual_guard = combined_batch_guard(progress)
        if actual_guard is None or type(expected_guard) is not str or not compare_digest(expected_guard, actual_guard):
            raise ScopedGrantRejected('Current access records require review.')
        now = datetime.now(UTC)
        starts, ends = qualify_scope_grant_validity(validity, 'operational_access', now=now)
        if (ends - starts).total_seconds() not in (900, 1800, 3600):
            raise ScopedGrantRejected('Grant intent is invalid.')
        # The native evidence intake permits exactly six drafts across this
        # connection, not a mixture of principals or old operation cohorts.
        existing = db.session.scalar(
            select(ScopeAccessPolicy.id)
            .join(AutomationCredentialScopeTarget, AutomationCredentialScopeTarget.policy_id == ScopeAccessPolicy.id)
            .join(
                ScopeAccessPolicyRevision,
                (ScopeAccessPolicyRevision.policy_id == ScopeAccessPolicy.id)
                & (ScopeAccessPolicyRevision.revision_number == ScopeAccessPolicy.current_revision),
            )
            .where(
                AutomationCredentialScopeTarget.ansible_connection_id == connection_id,
                or_(
                    ScopeAccessPolicyRevision.lifecycle_status == 'draft',
                    and_(
                        ScopeAccessPolicy.principal_user_id == actor_user_id,
                        ScopeAccessPolicyRevision.lifecycle_status == 'active',
                    ),
                ),
                ScopeAccessPolicyRevision.effective_until > now,
            )
            .limit(1)
        )
        if existing is not None:
            raise ScopedGrantRejected('A current credential cohort already exists.')
        cohort_selection = set()
        for row in progress['rows']:
            assignment = get_scoped_host_assignment(connection_id, row['host_id'], lock=True)
            if assignment is None:
                raise ScopedGrantRejected('Grant target is unavailable.')
            binding = db.session.get(
                AutomationHostAccessBinding, assignment.id, populate_existing=True, with_for_update=True
            )
            if binding is None or not compare_digest(
                row['draft_guard'],
                draft_selection_guard(
                    binding, actor_id=actor_user_id, connection_id=connection_id, host_id=row['host_id']
                ),
            ):
                raise ScopedGrantRejected('Grant target is unavailable.')
            cohort_selection.add((binding.secret_representation_id, binding.secret_version))
            if len(cohort_selection) != 1:
                raise ScopedGrantRejected('The current host references do not form one credential cohort.')
            intent = CredentialGrantIntent(
                connection_id, row['host_id'], binding.host_revision, binding.reference_fingerprint
            )
            for remote in (False, True):
                _request_credential_grant(
                    actor_user_id=actor_user_id,
                    principal_user_id=actor_user_id,
                    intent=intent,
                    validity=validity,
                    reason_code='operational_access',
                    remote_candidate=remote,
                    allow_source_only_preparation=True,
                    combined_remote_candidate=remote,
                    _stage_only=True,
                )
        db.session.commit()
        committed = True
        return 6
    finally:
        if not committed:
            db.session.rollback()


def _no_conflicting_active_grant(
    policy: ScopeAccessPolicy, target: AutomationCredentialScopeTarget, current: ScopeAccessPolicyRevision
) -> bool:
    # The activation writer serializes local approval transactions. Refuse
    # any overlapping active grant for this principal and assignment, even
    # when another grant has stale metadata or an unqualified proof.
    cohort = locked_credential_policy_history(
        actor_id=policy.principal_user_id,
        connection_id=target.ansible_connection_id,
        assignment_id=target.assignment_id,
        relevant_at=current.effective_from,
        exclude_policy_id=policy.id,
    )
    if cohort is None:
        return False
    for candidate, latest in cohort:
        if latest is None or latest.revision_number != candidate.current_revision:
            return False
        if latest.lifecycle_status == 'active' and (
            latest.effective_from.utcoffset() is None
            or latest.effective_until.utcoffset() is None
            or (latest.effective_from < current.effective_until and current.effective_from < latest.effective_until)
        ):
            return False
    return True


def review_credential_grant_approval(
    *, policy_id: str, approver_user_id: int, expected_revision: int, now: datetime
) -> TypedCredentialEvidence | None:
    return _review_credential_grant_approval(
        policy_id=policy_id,
        approver_user_id=approver_user_id,
        expected_revision=expected_revision,
        now=now,
        source_only=False,
    )


def _review_credential_grant_approval(
    *, policy_id: str, approver_user_id: int, expected_revision: int, now: datetime, source_only: bool
) -> TypedCredentialEvidence | None:
    """Locked maker/checker precondition for the audited approval writer.

    Does not append an active revision or establish runtime permission. The
    authenticated caller owns the transaction and must roll back on denial.
    """
    if (
        not isinstance(now, datetime)
        or now.utcoffset() is None
        or type(approver_user_id) is not int
        or approver_user_id <= 0
        or type(expected_revision) is not int
        or expected_revision <= 0
        or not lock_explicit_permissions(approver_user_id, {'roles.manage', 'users.manage'})
    ):
        return None
    if source_only:
        if not lock_explicit_permissions(
            approver_user_id, {'integrations.manage', 'inventory.view', 'secrets_pki.view'}
        ):
            return None
        reviewer = db.session.get(User, approver_user_id, populate_existing=True, with_for_update={'of': User})
        if not is_local_super_checker(reviewer):
            return None
    policy = db.session.execute(
        select(ScopeAccessPolicy)
        .where(ScopeAccessPolicy.id == policy_id)
        .with_for_update(of=ScopeAccessPolicy)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if (
        policy is None
        or policy.scope_level != 'automation_credential'
        or policy.permission_key != CREDENTIAL_USE_PERMISSION
        or policy.current_revision != expected_revision
        or approver_user_id == policy.principal_user_id
    ):
        return None
    current = _latest_revision(policy.id)
    if (
        current is None
        or current.revision_number != expected_revision
        or current.lifecycle_status != 'draft'
        or current.requested_by_user_id == approver_user_id
        or current.effective_from.utcoffset() is None
        or current.effective_until.utcoffset() is None
        or current.effective_until <= now
    ):
        return None
    if not lock_explicit_permissions(current.requested_by_user_id, {'roles.manage', 'users.manage'}):
        return None
    if not lock_explicit_permissions(
        policy.principal_user_id,
        {CREDENTIAL_USE_PERMISSION, 'secrets_pki.view', 'inventory.view', 'jobs.execute'},
    ):
        return None
    target = db.session.get(AutomationCredentialScopeTarget, policy.id, populate_existing=True, with_for_update=True)
    if target is None:
        return None
    if source_only:
        evidence = resolve_source_only_credential_evidence(policy, target, now=now, remote_candidate=False)
    else:
        if not exact_credential_target_current(policy, target, now=now):
            return None
        evidence = resolve_current_credential_evidence(policy, target, now=now)
    if evidence is None or current.effective_until > evidence.expires_at:
        return None
    if not _no_conflicting_active_grant(policy, target, current):
        return None
    return evidence


@dataclass(frozen=True, slots=True, repr=False)
class CurrentCredentialGrant:
    policy_id: str
    revision: int
    evidence: TypedCredentialEvidence
    expires_at: datetime


def _latest_revision(policy_id: str) -> ScopeAccessPolicyRevision | None:
    return db.session.execute(
        select(ScopeAccessPolicyRevision)
        .where(ScopeAccessPolicyRevision.policy_id == policy_id)
        .order_by(ScopeAccessPolicyRevision.revision_number.desc())
        .limit(1)
        .with_for_update(of=ScopeAccessPolicyRevision)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def approve_automation_credential_grant(*, policy_id: str, approver_user_id: int, expected_revision: int) -> int:
    return _approve_automation_credential_grant(
        policy_id=policy_id, approver_user_id=approver_user_id, expected_revision=expected_revision, source_only=False
    )


def source_only_credential_approval_ready(
    *, policy_id: str, approver_user_id: int, expected_revision: int, now: datetime
) -> bool:
    """Presentation-only check using the exact approval preconditions; no decision or audit write.

    The caller owns rollback. A successful read never substitutes for the writer's independent recheck.
    """
    if not local_security_review_enabled():
        return False
    return (
        _review_credential_grant_approval(
            policy_id=policy_id,
            approver_user_id=approver_user_id,
            expected_revision=expected_revision,
            now=now,
            source_only=True,
        )
        is not None
    )


def approve_source_only_credential_grant(*, policy_id: str, approver_user_id: int, expected_revision: int) -> int:
    """Record independently approved local preparation; never activate the connection."""
    return _approve_automation_credential_grant(
        policy_id=policy_id, approver_user_id=approver_user_id, expected_revision=expected_revision, source_only=True
    )


def _approve_automation_credential_grant(
    *, policy_id: str, approver_user_id: int, expected_revision: int, source_only: bool
) -> int:
    """Append independently approved active revision in local review only.

    This does not permit material retrieval or dispatch. All inputs are opaque
    canonical identifiers; no signature, path or proof is supplied by caller.
    """
    committed = False
    try:
        begin_security_review_transaction()
        now = datetime.now(UTC)
        evidence = _review_credential_grant_approval(
            policy_id=policy_id,
            approver_user_id=approver_user_id,
            expected_revision=expected_revision,
            now=now,
            source_only=source_only,
        )
        if evidence is None:
            raise ScopedGrantRejected('Credential grant approval is unavailable.')
        policy = db.session.get(ScopeAccessPolicy, policy_id)
        current = _latest_revision(policy_id)
        if policy is None or current is None:
            raise ScopedGrantRejected('Credential grant approval is unavailable.')
        approved_at = datetime.now(UTC)
        revision = ScopeAccessPolicyRevision()
        revision.policy_id = policy.id
        revision.revision_number = expected_revision + 1
        revision.lifecycle_status = 'active'
        revision.effective_from = current.effective_from
        revision.effective_until = current.effective_until
        revision.requested_by_user_id = current.requested_by_user_id
        revision.approved_by_user_id = approver_user_id
        revision.approved_at = approved_at
        revision.change_reason = current.change_reason
        revision.credential_evidence_ref = evidence.evidence_ref
        if approved_at >= current.effective_until or approved_at >= evidence.expires_at:
            raise ScopedGrantRejected('Credential grant approval is unavailable.')
        db.session.add(revision)
        policy.current_revision = revision.revision_number
        db.session.flush()
        stage_operational_activity(
            user_id=approver_user_id,
            event_type='access_scope_grant_approved',
            status='success',
            title='Scoped Grant Approved',
            message='A local automation credential grant was approved; execution remains blocked.',
            metadata={
                'actor_user_id': approver_user_id,
                'policy_ref': policy.id,
                'policy_revision': revision.revision_number,
                'permission_key': policy.permission_key,
                'scope_level': policy.scope_level,
                'integration_instance_id': policy.integration_instance_id,
                'audit_contract': 'scoped_policy.v1',
                'source_only_preparation': source_only,
                'execution_authorized': False,
            },
        )
        target = db.session.get(AutomationCredentialScopeTarget, policy.id)
        if target is None:
            raise ScopedGrantRejected('Credential grant evidence changed.')
        final_now = datetime.now(UTC)
        final_evidence = (
            resolve_source_only_credential_evidence(policy, target, now=final_now, remote_candidate=False)
            if source_only
            else resolve_current_credential_evidence(policy, target, now=final_now)
        )
        if final_evidence != evidence or final_now >= current.effective_until:
            raise ScopedGrantRejected('Credential grant evidence changed.')
        db.session.commit()
        committed = True
        return expected_revision + 1
    finally:
        if not committed:
            db.session.rollback()


def review_current_credential_grant(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime
) -> CurrentCredentialGrant | None:
    return _review_current_credential_grant(
        actor_user_id=actor_user_id,
        connection_id=connection_id,
        assignment_id=assignment_id,
        now=now,
        source_only=False,
    )


def review_source_only_credential_grant(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime
) -> CurrentCredentialGrant | None:
    """Resolve the exact prepared local grant; not runtime authority."""
    return _review_current_credential_grant(
        actor_user_id=actor_user_id, connection_id=connection_id, assignment_id=assignment_id, now=now, source_only=True
    )


def _review_current_credential_grant(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime, source_only: bool
) -> CurrentCredentialGrant | None:
    """Resolve one current approved exact grant, never a transferable permit.

    Caller owns the transaction and must independently qualify operation,
    target, worker, trust, audit and provider before any material use.
    """
    if (
        not local_security_review_enabled()
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or any(type(value) is not int or value <= 0 for value in (actor_user_id, connection_id, assignment_id))
        or not lock_explicit_permissions(
            actor_user_id,
            {CREDENTIAL_USE_PERMISSION, 'secrets_pki.view', 'inventory.view', 'jobs.execute'},
        )
    ):
        return None
    cohort = locked_credential_policy_history(
        actor_id=actor_user_id, connection_id=connection_id, assignment_id=assignment_id, relevant_at=now
    )
    if cohort is None:
        return None
    matches = []
    for policy, current in cohort:
        if current is None or current.revision_number != policy.current_revision:
            return None
        if current.lifecycle_status != 'active':
            continue
        if current.effective_from.utcoffset() is None or current.effective_until.utcoffset() is None:
            return None
        if current.effective_from <= now < current.effective_until:
            matches.append((policy, current))
    if len(matches) != 1:
        return None
    policy, current = matches[0]
    checker = current.approved_by_user_id
    if (
        checker is None
        or checker in (current.requested_by_user_id, actor_user_id)
        or current.approved_at is None
        or current.approved_at.utcoffset() is None
        or current.approved_at > now
        or current.credential_evidence_ref is None
        or not lock_explicit_permissions(checker, {'roles.manage', 'users.manage'})
        or not lock_explicit_permissions(current.requested_by_user_id, {'roles.manage', 'users.manage'})
    ):
        return None
    if source_only:
        reviewer = db.session.get(User, checker, populate_existing=True, with_for_update={'of': User})
        if not is_local_super_checker(reviewer):
            return None
    target = db.session.get(AutomationCredentialScopeTarget, policy.id, populate_existing=True, with_for_update=True)
    if target is None:
        return None
    evidence = (
        resolve_source_only_credential_evidence(policy, target, now=now, remote_candidate=False)
        if source_only
        else resolve_current_credential_evidence(policy, target, now=now)
    )
    if (
        evidence is None
        or evidence.evidence_ref != current.credential_evidence_ref
        or not evidence.issued_at <= current.approved_at <= now < current.effective_until <= evidence.expires_at
    ):
        return None
    return CurrentCredentialGrant(policy.id, current.revision_number, evidence, current.effective_until)


@dataclass(frozen=True, slots=True, repr=False)
class RemoteCredentialDraftReview:
    policy_id: str
    revision: int
    evidence: TypedCredentialEvidence
    expires_at: datetime
    execution_authorized: bool = False


def review_remote_credential_draft(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime
) -> RemoteCredentialDraftReview | None:
    return _review_remote_credential_draft(
        actor_user_id=actor_user_id,
        connection_id=connection_id,
        assignment_id=assignment_id,
        now=now,
        source_only=False,
    )


def review_source_only_remote_credential_draft(
    *, actor_user_id: int, connection_id: int, assignment_id: int, now: datetime
) -> RemoteCredentialDraftReview | None:
    """Resolve the remote draft only in the disabled preparation scope."""
    return _review_remote_credential_draft(
        actor_user_id=actor_user_id, connection_id=connection_id, assignment_id=assignment_id, now=now, source_only=True
    )


def review_combined_source_only_remote_credential_draft(
    *,
    actor_user_id: int,
    connection_id: int,
    assignment_id: int,
    now: datetime,
) -> RemoteCredentialDraftReview | None:
    """Current disabled v4 draft only, never the earlier facts operation draft."""
    return _review_remote_credential_draft(
        actor_user_id=actor_user_id,
        connection_id=connection_id,
        assignment_id=assignment_id,
        now=now,
        source_only=True,
        combined_remote_candidate=True,
    )


def _review_remote_credential_draft(
    *,
    actor_user_id: int,
    connection_id: int,
    assignment_id: int,
    now: datetime,
    source_only: bool,
    combined_remote_candidate: bool = False,
) -> RemoteCredentialDraftReview | None:
    """Qualify one exact current remote draft without activating or using it.

    The remote source is disabled. A local active grant remains necessary
    for the existing review but cannot stand in for the remote draft.
    """
    if (
        not local_security_review_enabled()
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or any(type(value) is not int or value <= 0 for value in (actor_user_id, connection_id, assignment_id))
        or not lock_explicit_permissions(
            actor_user_id, {CREDENTIAL_USE_PERMISSION, 'secrets_pki.view', 'inventory.view', 'jobs.execute'}
        )
    ):
        return None
    cohort = locked_credential_policy_history(
        actor_id=actor_user_id,
        connection_id=connection_id,
        assignment_id=assignment_id,
        relevant_at=now,
        remote_only=not combined_remote_candidate,
        **({'combined_remote_only': True} if combined_remote_candidate else {}),
    )
    if cohort is None:
        return None
    candidates = []
    expired_active = []
    for policy, revision in cohort:
        if revision is None or revision.revision_number != policy.current_revision:
            return None
        if revision.lifecycle_status == 'active':
            # Only source-only preparation may retain historical remote
            # activations. The full locked history stays intact. A current,
            # future, malformed or overlapping active interval still denies.
            if (
                not source_only
                or revision.effective_from.utcoffset() is None
                or revision.effective_until.utcoffset() is None
                or not revision.effective_from < revision.effective_until <= now
            ):
                return None
            expired_active.append(revision)
            continue
        if revision.lifecycle_status != 'draft':
            continue
        if revision.effective_from.utcoffset() is None or revision.effective_until.utcoffset() is None:
            return None
        if revision.effective_from <= now < revision.effective_until:
            candidates.append((policy, revision))
    if len(candidates) != 1:
        return None
    policy, revision = candidates[0]
    if (
        any(old.effective_until > revision.effective_from for old in expired_active)
        or revision.approved_by_user_id is not None
        or revision.approved_at is not None
        or revision.credential_evidence_ref is not None
        or not lock_explicit_permissions(revision.requested_by_user_id, {'roles.manage', 'users.manage'})
    ):
        return None
    target = db.session.get(AutomationCredentialScopeTarget, policy.id, populate_existing=True, with_for_update=True)
    if target is None:
        return None
    evidence = (
        resolve_combined_remote_draft_credential_evidence(policy, target, now=now)
        if combined_remote_candidate
        else (
            resolve_source_only_credential_evidence(policy, target, now=now, remote_candidate=True)
            if source_only
            else resolve_remote_draft_credential_evidence(policy, target, now=now)
        )
    )
    if evidence is None or not evidence.issued_at <= now < revision.effective_until <= evidence.expires_at:
        return None
    return RemoteCredentialDraftReview(policy.id, revision.revision_number, evidence, revision.effective_until)
