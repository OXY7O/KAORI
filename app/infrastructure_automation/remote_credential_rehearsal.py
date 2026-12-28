"""Rollback-only local rehearsal of canonical credential replacement (#5562).

No commit path, task, route, CLI, provider access or execution authority.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.extensions.db import db
from app.infrastructure_automation.credential_grants import _latest_revision
from app.infrastructure_automation.remote_credential_admission import (
    TransitionAdmissionReceipt,
    _capture_transition_measurement,
    _stage_transition_consumption,
    _transition_measurement_current,
    _transition_unconsumed,
    _TransitionMeasurementSnapshot,
    read_transition_admission,
)
from app.infrastructure_automation.remote_credential_readback import _review_replacement_readback
from app.infrastructure_automation.remote_credential_transition import (
    RemoteCredentialTransitionReview,
    _ReplacementMember,
    review_remote_credential_transition,
)
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision
from app.platform_operations.notifications.service import stage_operational_activity


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Remote credential replacement rehearsal unavailable or unqualified')


def rehearse_remote_credential_replacement(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> str:
    """Rehearse SQL, mandatory audit and readback, then always roll back.

    Requires explicit local review boundary and freshly resolved predecessor
    scope. Never discard a caller-owned transaction or infer runtime authority.
    """
    return _rehearse(
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
        independent_admission=False,
    )


def rehearse_independent_remote_credential_replacement(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> str:
    """Exercise independent receipt plus atomic SQL/audit/readback; always rollback."""
    return _rehearse(
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
        independent_admission=True,
    )


def _stage_replacement_revisions_and_audit(
    session: Session,
    review: RemoteCredentialTransitionReview,
    maker_id: int,
    checker_id: int,
    now: datetime,
) -> None:
    _stage_exact_replacement_members(session, review.members, maker_id, checker_id, now)


def _stage_exact_replacement_members(
    session: Session,
    members: tuple[_ReplacementMember, ...],
    maker_id: int,
    checker_id: int,
    now: datetime,
    *,
    _combined_candidate: bool = False,
) -> None:
    """Private SQL-only writer; the caller must independently qualify exact scope and admission."""
    policy_ids = {identity for member in members for identity in (member.local_policy_id, member.remote_policy_id)}
    if len(policy_ids) != 6:
        raise _deny()
    staged: list[tuple[ScopeAccessPolicy, ScopeAccessPolicyRevision]] = []
    for member in sorted(members, key=lambda item: item.assignment_id):
        local = session.get(ScopeAccessPolicy, member.local_policy_id, populate_existing=True, with_for_update=True)
        remote = session.get(ScopeAccessPolicy, member.remote_policy_id, populate_existing=True, with_for_update=True)
        if local is None or remote is None:
            raise _deny()
        prior_local, prior_remote = _latest_revision(local.id), _latest_revision(remote.id)
        if (
            prior_local is None
            or prior_remote is None
            or local.current_revision != member.local_revision
            or remote.current_revision != member.remote_revision
            or prior_local.revision_number != member.local_revision
            or prior_remote.revision_number != member.remote_revision
            or prior_local.lifecycle_status != 'active'
            or prior_remote.lifecycle_status != 'draft'
            or prior_local.credential_evidence_ref is None
            or checker_id in (maker_id, prior_remote.requested_by_user_id)
            or not prior_local.effective_from <= now < prior_local.effective_until
            or not prior_remote.effective_from <= now < prior_remote.effective_until
            or now >= member.expires_at
        ):
            raise _deny()
        revoked = ScopeAccessPolicyRevision()
        revoked.policy_id = local.id
        revoked.revision_number = member.local_revision + 1
        revoked.lifecycle_status = 'revoked'
        revoked.effective_from = prior_local.effective_from
        revoked.effective_until = prior_local.effective_until
        revoked.requested_by_user_id = checker_id
        revoked.approved_by_user_id = prior_local.approved_by_user_id
        revoked.approved_at = prior_local.approved_at
        revoked.change_reason = 'revocation'
        active = ScopeAccessPolicyRevision()
        active.policy_id = remote.id
        active.revision_number = member.remote_revision + 1
        active.lifecycle_status = 'active'
        active.effective_from = prior_remote.effective_from
        active.effective_until = prior_remote.effective_until
        active.requested_by_user_id = prior_remote.requested_by_user_id
        active.approved_by_user_id = checker_id
        active.approved_at = now
        active.change_reason = prior_remote.change_reason
        active.credential_evidence_ref = prior_local.credential_evidence_ref
        staged.extend(((local, revoked), (remote, active)))
    for policy, revision in staged:
        session.add(revision)
        policy.current_revision = revision.revision_number
    session.flush()
    for policy, revision in staged:
        revoked = revision.lifecycle_status == 'revoked'
        stage_operational_activity(
            user_id=checker_id,
            event_type='access_scope_grant_revoked' if revoked else 'access_scope_grant_approved',
            status='success',
            title='Scoped Grant Revoked' if revoked else 'Scoped Grant Approved',
            message=(
                'Exact combined read-only candidate credential replacement; no execution permission.'
                if _combined_candidate
                else 'Rollback-only credential replacement rehearsal; no execution permission.'
            ),
            metadata={
                'actor_user_id': checker_id,
                'policy_ref': policy.id,
                'policy_revision': revision.revision_number,
                'permission_key': policy.permission_key,
                'scope_level': policy.scope_level,
                'integration_instance_id': policy.integration_instance_id,
                'execution_authorized': False,
            },
            delivery_policy='audit_only',
        )
    session.flush()


def _require_current_admission(
    admission: TransitionAdmissionReceipt | None,
    measurement: _TransitionMeasurementSnapshot | None,
    read_admission: Callable[[], TransitionAdmissionReceipt | None],
) -> None:
    if (
        admission is None
        or measurement is None
        or not _transition_measurement_current(measurement)
        or read_admission() != admission
        or datetime.now(UTC) >= min(admission.expires_at, measurement.deadline, measurement.measurement.expires_at)
    ):
        raise _deny()


def _rehearse(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
    independent_admission: bool,
) -> str:
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise _deny()
    try:
        begin_security_review_transaction()
        review = review_remote_credential_transition(
            connection_id=connection_id,
            maker_id=maker_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
        )
        if review is None or len(review.members) != 3 or review.execution_authorized or review.mutation_authorized:
            raise _deny()

        def read_admission():
            return read_transition_admission(
                review,
                connection_id=connection_id,
                maker_id=maker_id,
                checker_id=checker_id,
                request_fingerprint=request_fingerprint,
                worker_identity=worker_identity,
                runtime_identity=runtime_identity,
                now=datetime.now(UTC),
            )

        admission = read_admission() if independent_admission else None
        measurement = None
        if independent_admission:
            if admission is None:
                raise _deny()
            measurement = _capture_transition_measurement(
                review,
                connection_id=connection_id,
                maker_id=maker_id,
                checker_id=checker_id,
                request_fingerprint=request_fingerprint,
                worker_identity=worker_identity,
                runtime_identity=runtime_identity,
            )
            if measurement is None or not _transition_unconsumed(measurement, request_fingerprint=request_fingerprint):
                raise _deny()
        now = datetime.now(UTC)
        if now >= review.expires_at:
            raise _deny()
        _stage_replacement_revisions_and_audit(session, review, maker_id, checker_id, now)
        result = _review_replacement_readback(
            review=review, actor_id=maker_id, checker_id=checker_id, connection_id=connection_id
        )
        if result is None or result.execution_authorized or result.mutation_authorized:
            raise _deny()
        if independent_admission:
            _require_current_admission(admission, measurement, read_admission)
            if admission is None or measurement is None:
                raise _deny()
            consumption = _stage_transition_consumption(
                snapshot=measurement,
                review=review,
                receipt=admission,
                request_fingerprint=request_fingerprint,
                replacement_fingerprint=result.fingerprint,
            )
            if consumption is None:
                raise _deny()
            _require_current_admission(admission, measurement, read_admission)
        return result.fingerprint
    except Exception:
        raise _deny() from None
    finally:
        session.rollback()
