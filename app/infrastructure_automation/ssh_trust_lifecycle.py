"""Internal SSH trust revocation and latest-revision resolution (#5185).

Revocation does not require the candidate or console evidence to remain current.
Local trust activation is explicitly gated; no execution authority.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.access.scope_policy import lock_explicit_permissions
from app.access.scoped_grants import require_scope_grant_administrator
from app.extensions.db import db
from app.infrastructure_automation.credential_grants import _latest_revision, review_source_only_credential_grant
from app.infrastructure_automation.credential_scope_target import (
    exact_credential_target_current,
    exact_source_only_credential_draft_current,
)
from app.infrastructure_automation.host_enrollment import get_scoped_host_assignment
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.security_review import (
    begin_security_review_transaction,
    is_local_super_checker,
    local_security_review_enabled,
)
from app.infrastructure_automation.ssh_trust_authority import ConsoleEvidence, console_target, resolve_console_evidence
from app.infrastructure_automation.ssh_trust_candidate import trust_revision_candidate_matches
from app.models.automation import (
    AutomationHostAccessBinding,
    AutomationHostTrustRevision,
    AutomationInventoryAssignment,
)
from app.models.integration import IntegrationInstance
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy
from app.models.user import User
from app.platform_operations.notifications.service import stage_operational_activity


class SSHTrustTransitionDenied(ValueError):
    """Generic denial of an unavailable or unauthorized trust transition."""


def latest_host_trust_revision(assignment_id: int, *, lock: bool = False) -> AutomationHostTrustRevision | None:
    """Resolve the latest revision regardless of state, never an older active row.

    The caller must enforce scope; for a writer, hold the assignment lock
    before this query, including when no revision exists.
    """
    query = (
        AutomationHostTrustRevision.query.filter_by(assignment_id=assignment_id)
        .order_by(AutomationHostTrustRevision.revision_number.desc())
        .populate_existing()
    )
    if lock:
        query = query.with_for_update()
    return query.first()


def _locked_revocation_target(
    *, actor_id: int, connection_id: int, assignment_id: int
) -> AutomationInventoryAssignment:
    actor = require_scope_grant_administrator(actor_id)
    role = actor.role_record
    if role is None or not {'integrations.manage', 'inventory.view'}.issubset(role.permission_keys()):
        raise SSHTrustTransitionDenied('SSH trust revocation is not available.')
    connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
    assignment = db.session.get(
        AutomationInventoryAssignment,
        assignment_id,
        populate_existing=True,
        with_for_update={'of': AutomationInventoryAssignment},
    )
    if (
        connection is None
        or connection.integration_type != 'configuration_automation'
        or connection.provider_key != 'ansible'
        or assignment is None
        or assignment.integration_instance_id != connection.id
    ):
        raise SSHTrustTransitionDenied('SSH trust revocation is not available.')
    return assignment


def _revoked_revision(current: AutomationHostTrustRevision, actor_id: int) -> AutomationHostTrustRevision:
    record = AutomationHostTrustRevision()
    record.assignment_id = current.assignment_id
    record.revision_number = current.revision_number + 1
    record.lifecycle_status = 'revoked'
    record.host_revision = current.host_revision
    record.reference_fingerprint = current.reference_fingerprint
    record.address = current.address
    record.ssh_port = current.ssh_port
    record.algorithm = current.algorithm
    record.public_key = current.public_key
    record.host_key_digest = current.host_key_digest
    record.source_kind = current.source_kind
    record.evidence_ref = current.evidence_ref
    record.requested_by_user_id = current.requested_by_user_id
    record.verified_by_user_id = current.verified_by_user_id
    record.verified_at = current.verified_at
    record.effective_until = current.effective_until
    record.recorded_at = datetime.now(UTC)
    record.recorded_by_user_id = actor_id
    return record


def expired_console_trust(revision: AutomationHostTrustRevision | None, *, now: datetime) -> bool:
    """Expired active record is history, not current proof or execution trust."""
    return bool(
        revision is not None
        and revision.lifecycle_status == 'active'
        and now.utcoffset() is not None
        and revision.effective_until.utcoffset() is not None
        and revision.effective_until <= now
    )


def _expired_renewal_target_current(
    assignment: AutomationInventoryAssignment,
    current: AutomationHostTrustRevision | None,
    *,
    actor_id: int,
    now: datetime,
) -> bool:
    if current is None or not expired_console_trust(current, now=now) or not local_security_review_enabled():
        return False
    connection = db.session.get(
        IntegrationInstance,
        assignment.integration_instance_id,
        populate_existing=True,
        with_for_update={'of': IntegrationInstance},
    )
    actor = db.session.get(User, actor_id, populate_existing=True, with_for_update={'of': User})
    if connection is None or not is_source_only_inventory_preparation(connection) or not is_local_super_checker(actor):
        return False
    scoped = get_scoped_host_assignment(connection.id, assignment.host_id, lock=True)
    if scoped is None or scoped.id != assignment.id:
        return False
    binding = db.session.get(AutomationHostAccessBinding, assignment.id, populate_existing=True, with_for_update=True)
    if (
        binding is None
        or current.recorded_at.utcoffset() is None
        or current.verified_at is None
        or current.verified_at.utcoffset() is None
        or binding.recorded_at.utcoffset() is None
        or current.verified_at < binding.recorded_at
        or not _console_actors_current(current.requested_by_user_id, actor_id)
        or not lock_explicit_permissions(actor_id, {'secrets_pki.view'})
        or console_target(
            scoped,
            binding,
            revision_number=current.revision_number + 2,
            requester_id=current.requested_by_user_id,
            verifier_id=actor_id,
        )
        is None
    ):
        return False
    # Check the committed record's exact shape at the instant it was recorded.
    # This is not a current-proof check; the signed console evidence expired.
    return trust_revision_candidate_matches(latest=current, assignment=scoped, binding=binding, now=current.recorded_at)


def expired_console_renewal_ready(
    *, actor_id: int, connection_id: int, assignment_id: int, expected_revision: int, now: datetime
) -> bool:
    """Read-only projection of the same scoped expired-history writer guard."""
    if any(
        type(value) is not int or value <= 0 for value in (actor_id, connection_id, assignment_id, expected_revision)
    ):
        return False
    assignment = _locked_revocation_target(actor_id=actor_id, connection_id=connection_id, assignment_id=assignment_id)
    current = latest_host_trust_revision(assignment.id, lock=True)
    return bool(
        current is not None
        and current.revision_number == expected_revision
        and _expired_renewal_target_current(assignment, current, actor_id=actor_id, now=now)
    )


def revoke_host_trust(
    *,
    actor_id: int,
    connection_id: int,
    assignment_id: int,
    expected_revision: int,
    expired_console_renewal: bool = False,
) -> int:
    """Append a terminal revocation and mandatory audit atomically.

    No provider or SSH operation is performed. Expired evidence and disabled
    inventory are intentionally revocable; no old active row is modified.
    """
    committed = False
    try:
        if any(
            type(value) is not int or value <= 0
            for value in (actor_id, connection_id, assignment_id, expected_revision)
        ):
            raise SSHTrustTransitionDenied('SSH trust revocation is not available.')
        if type(expired_console_renewal) is not bool:
            raise SSHTrustTransitionDenied('SSH trust revocation is not available.')
        if expired_console_renewal:
            begin_security_review_transaction()
        assignment = _locked_revocation_target(
            actor_id=actor_id, connection_id=connection_id, assignment_id=assignment_id
        )
        current = latest_host_trust_revision(assignment.id, lock=True)
        if current is None or current.revision_number != expected_revision or current.lifecycle_status != 'active':
            raise SSHTrustTransitionDenied('SSH trust revocation is not available.')
        if expired_console_renewal and not _expired_renewal_target_current(
            assignment, current, actor_id=actor_id, now=datetime.now(UTC)
        ):
            raise SSHTrustTransitionDenied('Expired SSH trust renewal is not available.')
        record = _revoked_revision(current, actor_id)
        db.session.add(record)
        db.session.flush()
        if expired_console_renewal:
            from app.infrastructure_automation.managed_console_renewal import stage_console_renewal_request

            try:
                stage_console_renewal_request(assignment, current, record, checker_id=actor_id)
            except ValueError as exc:
                raise SSHTrustTransitionDenied('Expired SSH trust renewal is not available.') from exc
        stage_operational_activity(
            user_id=actor_id,
            event_type='automation_host_trust_revoked',
            status='success',
            title='SSH Host Trust Revoked',
            message='The latest SSH host trust revision was revoked. Execution remains blocked.',
            metadata={
                'actor_user_id': actor_id,
                'integration_instance_id': connection_id,
                'assignment_id': assignment.id,
                'trust_revision': record.revision_number,
                'execution_authorized': False,
                **({'renewal_preparation': True} if expired_console_renewal else {}),
            },
        )
        revision = record.revision_number
        db.session.commit()
        committed = True
        return revision
    finally:
        if not committed:
            db.session.rollback()


def _current_console_context(
    policy: ScopeAccessPolicy, target: AutomationCredentialScopeTarget, *, now: datetime, source_only: bool = False
) -> tuple[AutomationInventoryAssignment, AutomationHostAccessBinding, AutomationHostTrustRevision | None] | None:
    # Caller owns locked canonical policy and target; re-use the complete
    # reference/collection/source qualification rather than a second classifier.
    qualified = (
        exact_source_only_credential_draft_current(policy, target, now=now, remote_candidate=False)
        if source_only
        else exact_credential_target_current(policy, target, now=now)
    )
    if not qualified:
        return None
    assignment = db.session.get(
        AutomationInventoryAssignment, target.assignment_id, populate_existing=True, with_for_update=True
    )
    binding = db.session.get(
        AutomationHostAccessBinding, target.assignment_id, populate_existing=True, with_for_update=True
    )
    if assignment is None or binding is None:
        return None
    return assignment, binding, latest_host_trust_revision(assignment.id, lock=True)


def _console_actors_current(requester_id: int, verifier_id: int) -> bool:
    if (
        type(requester_id) is not int
        or requester_id <= 0
        or type(verifier_id) is not int
        or verifier_id <= 0
        or requester_id == verifier_id
    ):
        return False
    # Proposed verifier authority follows the existing administrative trust
    # revocation boundary. Do not infer authorization from console evidence.
    for actor_id in sorted((requester_id, verifier_id)):
        permissions = {'integrations.manage', 'inventory.view'}
        if actor_id == verifier_id:
            permissions.update(('roles.manage', 'users.manage'))
        if not lock_explicit_permissions(actor_id, permissions):
            return False
    return True


def review_console_trust_activation(
    policy: ScopeAccessPolicy,
    target: AutomationCredentialScopeTarget,
    *,
    requester_id: int,
    verifier_id: int,
    expected_revision: int,
    now: datetime,
    source_only: bool = False,
) -> ConsoleEvidence | None:
    """Review proposed next trust revision, without writing or granting trust."""
    if type(expected_revision) is not int or expected_revision < 0:
        return None
    context = _current_console_context(policy, target, now=now, source_only=source_only)
    if context is None or not _console_actors_current(requester_id, verifier_id):
        return None
    assignment, binding, latest = context
    if latest is None:
        if expected_revision != 0:
            return None
    elif latest.revision_number != expected_revision or latest.lifecycle_status != 'revoked':
        # Never overwrite existing trust or revive an old active revision.
        return None
    selected = console_target(
        assignment,
        binding,
        revision_number=expected_revision + 1,
        requester_id=requester_id,
        verifier_id=verifier_id,
    )
    if selected is None:
        return None
    evidence = resolve_console_evidence(selected, now=now)
    if evidence is None or binding.recorded_at.utcoffset() is None or evidence.verified_at < binding.recorded_at:
        return None
    return evidence


def review_current_console_trust(
    policy: ScopeAccessPolicy, target: AutomationCredentialScopeTarget, *, now: datetime
) -> ConsoleEvidence | None:
    return _review_current_console_trust(policy, target, now=now, source_only=False)


def review_source_only_console_trust(
    policy: ScopeAccessPolicy, target: AutomationCredentialScopeTarget, *, now: datetime
) -> ConsoleEvidence | None:
    """Requalify independent console evidence for disabled preparation only."""
    return _review_current_console_trust(policy, target, now=now, source_only=True)


def _review_current_console_trust(
    policy: ScopeAccessPolicy, target: AutomationCredentialScopeTarget, *, now: datetime, source_only: bool
) -> ConsoleEvidence | None:
    """Re-read latest persisted trust and exact current independent artifact.

    This is still an internal evidence review, not SSH or material authorization.
    The caller owns the transaction and operation authorization.
    """
    context = _current_console_context(policy, target, now=now, source_only=source_only)
    if context is None:
        return None
    assignment, binding, latest = context
    if latest is None or not trust_revision_candidate_matches(
        latest=latest, assignment=assignment, binding=binding, now=now
    ):
        return None
    verifier_id = latest.verified_by_user_id
    if verifier_id is None or not _console_actors_current(latest.requested_by_user_id, verifier_id):
        return None
    selected = console_target(
        assignment,
        binding,
        revision_number=latest.revision_number,
        requester_id=latest.requested_by_user_id,
        verifier_id=verifier_id,
    )
    if selected is None:
        return None
    evidence = resolve_console_evidence(selected, now=now)
    if (
        evidence is None
        or latest.verified_at is None
        or evidence.verified_at != latest.verified_at
        or binding.recorded_at.utcoffset() is None
        or evidence.verified_at < binding.recorded_at
        or evidence.expires_at != latest.effective_until
        or evidence.evidence_ref != latest.evidence_ref
        or evidence.public_key != latest.public_key
    ):
        return None
    return evidence


def activate_host_console_trust(*, policy_id: str, requester_id: int, verifier_id: int, expected_revision: int) -> int:
    return _activate_host_console_trust(
        policy_id=policy_id,
        requester_id=requester_id,
        verifier_id=verifier_id,
        expected_revision=expected_revision,
        source_only=False,
    )


def record_source_only_console_trust(
    *,
    policy_id: str,
    requester_id: int,
    verifier_id: int,
    expected_revision: int,
    expected_policy_revision: int | None = None,
) -> int:
    """Persist independently verified trust for disabled local preparation only."""
    return _activate_host_console_trust(
        policy_id=policy_id,
        requester_id=requester_id,
        verifier_id=verifier_id,
        expected_revision=expected_revision,
        source_only=True,
        expected_policy_revision=expected_policy_revision,
    )


def _source_only_policy_current(
    policy: ScopeAccessPolicy,
    target: AutomationCredentialScopeTarget,
    *,
    requester_id: int,
    verifier_id: int,
    expected_policy_revision: int,
    now: datetime,
) -> bool:
    revision = _latest_revision(policy.id)
    if (
        type(expected_policy_revision) is not int
        or expected_policy_revision <= 0
        or policy.current_revision != expected_policy_revision
        or revision is None
        or revision.revision_number != expected_policy_revision
        or revision.requested_by_user_id != requester_id
        or verifier_id == policy.principal_user_id
        or not lock_explicit_permissions(
            verifier_id,
            {'integrations.manage', 'inventory.view', 'secrets_pki.view', 'roles.manage', 'users.manage'},
        )
    ):
        return False
    approved = review_source_only_credential_grant(
        actor_user_id=policy.principal_user_id,
        connection_id=target.ansible_connection_id,
        assignment_id=target.assignment_id,
        now=now,
    )
    return approved is not None and approved.policy_id == policy.id and approved.revision == expected_policy_revision


def source_only_console_trust_ready(
    *,
    policy_id: str,
    requester_id: int,
    verifier_id: int,
    expected_revision: int,
    expected_policy_revision: int,
    now: datetime,
) -> bool:
    """Presentation-only exact qualification; caller rolls back all read locks."""
    policy = db.session.get(ScopeAccessPolicy, policy_id, populate_existing=True, with_for_update=True)
    target = db.session.get(AutomationCredentialScopeTarget, policy_id, populate_existing=True, with_for_update=True)
    return (
        policy is not None
        and target is not None
        and _source_only_policy_current(
            policy,
            target,
            requester_id=requester_id,
            verifier_id=verifier_id,
            expected_policy_revision=expected_policy_revision,
            now=now,
        )
        and review_console_trust_activation(
            policy,
            target,
            requester_id=requester_id,
            verifier_id=verifier_id,
            expected_revision=expected_revision,
            now=now,
            source_only=True,
        )
        is not None
    )


def _activate_host_console_trust(
    *,
    policy_id: str,
    requester_id: int,
    verifier_id: int,
    expected_revision: int,
    source_only: bool,
    expected_policy_revision: int | None = None,
) -> int:
    """Append local active trust only from exact independently signed console evidence.

    The authenticated caller supplies verifier identity. No general-purpose
    writer, material retrieval, known_hosts creation or SSH is enabled.
    """
    committed = False
    try:
        begin_security_review_transaction()
        policy = db.session.get(ScopeAccessPolicy, policy_id, populate_existing=True, with_for_update=True)
        target = db.session.get(
            AutomationCredentialScopeTarget, policy_id, populate_existing=True, with_for_update=True
        )
        if policy is None or target is None:
            raise SSHTrustTransitionDenied('SSH trust activation is unavailable.')
        if expected_policy_revision is not None:
            if not source_only or not _source_only_policy_current(
                policy,
                target,
                requester_id=requester_id,
                verifier_id=verifier_id,
                expected_policy_revision=expected_policy_revision,
                now=datetime.now(UTC),
            ):
                raise SSHTrustTransitionDenied('SSH trust activation is unavailable.')
        evidence = review_console_trust_activation(
            policy,
            target,
            requester_id=requester_id,
            verifier_id=verifier_id,
            expected_revision=expected_revision,
            now=datetime.now(UTC),
            source_only=source_only,
        )
        if evidence is None:
            raise SSHTrustTransitionDenied('SSH trust activation is unavailable.')
        selected = evidence.target
        now = datetime.now(UTC)
        if not evidence.verified_at <= now < evidence.expires_at:
            raise SSHTrustTransitionDenied('SSH trust activation is unavailable.')
        record = AutomationHostTrustRevision()
        record.assignment_id = selected.assignment_id
        record.revision_number = selected.revision_number
        record.lifecycle_status = 'active'
        record.host_revision = selected.host_revision
        record.reference_fingerprint = selected.reference_fingerprint
        record.address = selected.address
        record.ssh_port = selected.ssh_port
        record.algorithm = 'ssh-ed25519'
        record.public_key = evidence.public_key
        record.host_key_digest = selected.host_key_digest
        record.source_kind = 'independent_console'
        record.evidence_ref = evidence.evidence_ref
        record.requested_by_user_id = selected.requested_by_user_id
        record.verified_by_user_id = selected.verified_by_user_id
        record.verified_at = evidence.verified_at
        record.effective_until = evidence.expires_at
        record.recorded_by_user_id = verifier_id
        record.recorded_at = now
        db.session.add(record)
        db.session.flush()
        stage_operational_activity(
            user_id=verifier_id,
            event_type='automation_host_trust_activated',
            status='success',
            title='SSH Host Trust Recorded',
            message='Independent console trust was recorded; execution remains blocked.',
            metadata={
                'actor_user_id': verifier_id,
                'integration_instance_id': selected.connection_id,
                'assignment_id': selected.assignment_id,
                'trust_revision': selected.revision_number,
                'source_only_preparation': source_only,
                'execution_authorized': False,
            },
        )
        if _review_current_console_trust(policy, target, now=datetime.now(UTC), source_only=source_only) != evidence:
            raise SSHTrustTransitionDenied('SSH trust evidence changed.')
        db.session.commit()
        committed = True
        return selected.revision_number
    finally:
        if not committed:
            db.session.rollback()
