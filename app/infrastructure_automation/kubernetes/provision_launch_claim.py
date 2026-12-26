"""One-use provision claim for a canonical worker attempt, before credentials.

The future worker must first hold the Plan and target/reservation locks and
derive the current binding from fresh committed evidence. A staged claim
does not authorize execution and must not be used before a successful commit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.common.job_execution_contract import KUBESPRAY_APPLY_OPERATION
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.plan_review import PLAN_OPERATION
from app.infrastructure_automation.kubernetes.provision_launch_authority import (
    VerifiedProvisionGrant,
    read_verified_provision_grant,
)
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding, _well_formed
from app.infrastructure_automation.kubernetes.run_envelope import matches_review_run_envelope
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_TARGET = 'automation_kubespray_provision_launch_claim'
_ACTION = 'automation.kubespray.provision_launch_claim_staged'


@dataclass(frozen=True, slots=True)
class StagedProvisionLaunchClaim:
    run_public_id: str
    fingerprint: str


class _GrantChanged(Exception):
    """Rollback the staged audit if the grant changes while under lock."""


def _qualifies(job: JobExecution, current: ProvisionLaunchBinding, task_id: str, now: datetime) -> bool:
    payload = job.payload_json
    return (
        job.operation == KUBESPRAY_APPLY_OPERATION
        and job.job_type == 'infrastructure_automation'
        and job.queue_name == 'automation'
        and job.workload_class == 'validation'
        and job.integration_type == 'configuration_automation'
        and job.integration_instance_id == current.connection_id
        and job.scope_type == 'ansible_source_connection'
        and job.scope_key == str(current.connection_id)
        and job.requested_by_user_id == current.requested_by
        and job.celery_task_id == task_id
        and job.status == 'running'
        and job.started_at is not None
        and job.completed_at is None
        and job.cancel_requested_at is None
        and job.attempt_count == job.max_attempts == 1
        and bool(job.active_deduplication_key)
        and (job.expires_at is None or (job.expires_at.utcoffset() is not None and now < job.expires_at))
        and matches_review_run_envelope(
            payload,
            reservation_id=current.reservation_id,
            plan_job_public_id=current.plan_public_id,
            plan_fingerprint=current.plan_fingerprint,
        )
        and isinstance(payload, dict)
        and payload_fingerprint(payload) == job.parameter_fingerprint
    )


def _claim_material(
    run: JobExecution, current: ProvisionLaunchBinding, verified: VerifiedProvisionGrant
) -> dict[str, str | int | bool]:
    return {
        'run_public_id': run.public_id,
        'plan_public_id': current.plan_public_id,
        'grant_fingerprint': verified.fingerprint,
        'apply_source_fingerprint': current.apply_source_fingerprint,
        'parameter_fingerprint': run.parameter_fingerprint,
        'attempt': 1,
        'execution_authorized': False,
    }


def _stage_provision_launch_claim(
    *, current: ProvisionLaunchBinding, task_id: str, expected_approver: int
) -> StagedProvisionLaunchClaim | None:
    """Stage a single audit receipt under the canonical Run row lock.

    Caller owns the PostgreSQL transaction, the prerequisite authority/target
    locks and trusted worker context. This does not dispatch, touch a provider,
    commit a transaction, permit retry, or release a reservation.
    """
    session = db.session()
    if (
        not _well_formed(current)
        or type(task_id) is not str
        or not 1 <= len(task_id) <= 64
        or type(expected_approver) is not int
        or expected_approver <= 0
        or not session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or session.get_bind().dialect.name != 'postgresql'
        or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
    ):
        return None
    run = session.execute(
        select(JobExecution)
        .where(JobExecution.public_id == current.run_public_id)
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    now = datetime.now(UTC)
    if run is None or not _qualifies(run, current, task_id, now) or run.parent_job_id is None:
        return None
    parent_id = session.execute(
        select(JobExecution.public_id).where(
            JobExecution.id == run.parent_job_id,
            JobExecution.operation == PLAN_OPERATION,
            JobExecution.status == 'succeeded',
            JobExecution.integration_instance_id == current.connection_id,
            JobExecution.requested_by_user_id == current.requested_by,
        )
    ).scalar_one_or_none()
    if parent_id != current.plan_public_id:
        return None
    if (
        session.execute(
            select(AuditEvent.id)
            .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == run.public_id)
            .limit(1)
        ).first()
        is not None
    ):
        return None
    verified = read_verified_provision_grant(current=current, now=now)
    if verified is None or verified.grant.approved_by != expected_approver:
        return None
    material = _claim_material(run, current, verified)
    fingerprint = payload_fingerprint(material)
    try:
        with session.begin_nested():
            session.add(
                AuditEvent(
                    actor_user_id=verified.grant.approved_by,
                    target_type=_TARGET,
                    target_id=run.public_id,
                    action=_ACTION,
                    summary='One-use provision launch claim staged; not execution authority.',
                    metadata_json={**material, 'claim_fingerprint': fingerprint},
                )
            )
            session.flush()
            latest = datetime.now(UTC)
            if (
                latest >= verified.grant.expires_at
                or read_verified_provision_grant(current=current, now=latest) != verified
            ):
                raise _GrantChanged
    except _GrantChanged:
        return None
    return StagedProvisionLaunchClaim(run.public_id, fingerprint)


def _observe_committed_provision_claim(
    *,
    claim: StagedProvisionLaunchClaim,
    current: ProvisionLaunchBinding,
    task_id: str,
    expected_grant: VerifiedProvisionGrant,
) -> bool:
    """Read a committed receipt from a new session, never authorize launch.

    The isolated worker must own the original one-use receipt, requalify
    current Plan/resource state, and separately enforce cancellation, target
    isolation and expiry before touching credentials. This read is not itself
    a second claim, a reservation renewal, or a proof of host-side effects.
    """
    if (
        type(claim) is not StagedProvisionLaunchClaim
        or not _well_formed(current)
        or claim.run_public_id != current.run_public_id
        or type(expected_grant) is not VerifiedProvisionGrant
        or expected_grant.grant.binding != current
        or type(task_id) is not str
        or not 1 <= len(task_id) <= 64
        or db.session().in_transaction()
        or db.engine.dialect.name != 'postgresql'
    ):
        return False
    # A new identity map and statement snapshot cannot see a staged flush
    # from the caller, or use its cached copy of the Run after cancellation.
    query = (
        select(JobExecution, AuditEvent)
        .join(
            AuditEvent,
            (AuditEvent.target_id == JobExecution.public_id) & (AuditEvent.target_type == _TARGET),
        )
        .where(JobExecution.public_id == current.run_public_id)
        .limit(2)
    )
    with Session(db.engine, autoflush=False) as observer:
        entries = observer.execute(query).all()
        if len(entries) != 1:
            return False
        run, receipt = entries[0]
        now = datetime.now(UTC)
        if (
            not _qualifies(run, current, task_id, now)
            or read_verified_provision_grant(current=current, now=now) != expected_grant
        ):
            return False
        return _matches_claim_audit(run, receipt, current, expected_grant, claim)


def _matches_claim_audit(
    run: JobExecution,
    receipt: AuditEvent,
    current: ProvisionLaunchBinding,
    expected_grant: VerifiedProvisionGrant,
    claim: StagedProvisionLaunchClaim,
) -> bool:
    material = _claim_material(run, current, expected_grant)
    fingerprint = payload_fingerprint(material)
    metadata = receipt.metadata_json
    return (
        isinstance(metadata, dict)
        and receipt.action == _ACTION
        and receipt.actor_user_id == expected_grant.grant.approved_by
        and claim.fingerprint == fingerprint
        and metadata.get('claim_fingerprint') == fingerprint
        and payload_fingerprint({key: value for key, value in metadata.items() if key != 'claim_fingerprint'})
        == fingerprint
    )


def _lock_committed_provision_claim(
    *,
    claim: StagedProvisionLaunchClaim,
    current: ProvisionLaunchBinding,
    task_id: str,
    expected_grant: VerifiedProvisionGrant,
) -> bool:
    """Recheck the already observed claim under caller-owned Run/target locks."""
    session = db.session()
    if (
        type(claim) is not StagedProvisionLaunchClaim
        or not _well_formed(current)
        or claim.run_public_id != current.run_public_id
        or type(expected_grant) is not VerifiedProvisionGrant
        or expected_grant.grant.binding != current
        or type(task_id) is not str
        or not 1 <= len(task_id) <= 64
        or not session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or session.get_bind().dialect.name != 'postgresql'
        or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
    ):
        return False
    entries = session.execute(
        select(JobExecution, AuditEvent)
        .join(
            AuditEvent,
            (AuditEvent.target_id == JobExecution.public_id) & (AuditEvent.target_type == _TARGET),
        )
        .where(JobExecution.public_id == current.run_public_id)
        .limit(2)
        .with_for_update(of=(JobExecution, AuditEvent))
        .execution_options(populate_existing=True)
    ).all()
    if len(entries) != 1:
        return False
    run, receipt = entries[0]
    now = datetime.now(UTC)
    return (
        _qualifies(run, current, task_id, now)
        and read_verified_provision_grant(current=current, now=now) == expected_grant
        and _matches_claim_audit(run, receipt, current, expected_grant, claim)
    )
