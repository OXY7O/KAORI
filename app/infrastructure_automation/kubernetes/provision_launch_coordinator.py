"""Requalify an adopted Kubespray Run without opening a transport.

Only an isolated worker adapter may call this with locally measured worker
evidence. The broker supplies the canonical Run public ID only. This function
stages an audit receipt in the caller's transaction, never execution authority.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.common.job_execution_contract import KUBESPRAY_APPLY_OPERATION
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.plan_approval import review_current_plan_acknowledgement
from app.infrastructure_automation.kubernetes.provision_launch_authority import (
    VerifiedProvisionGrant,
    read_verified_provision_grant,
)
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding
from app.infrastructure_automation.kubernetes.provision_launch_claim import (
    StagedProvisionLaunchClaim,
    _observe_committed_provision_claim,
    _stage_provision_launch_claim,
)
from app.infrastructure_automation.kubernetes.provision_source import (
    ProvisionSourceCandidate,
    provision_source_fingerprint,
)
from app.infrastructure_automation.kubernetes.run_recovery import (
    RunRecoveryDenied,
    _historical_fingerprint,
    _require_claims,
    _uuid,
)
from app.infrastructure_automation.kubernetes.run_reservation import (
    TargetReservationDenied,
    _plan_targets,
    _reservation_rows,
)
from app.models.automation import AutomationRunReservationAdoption
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_HEX = re.compile(r'[a-f0-9]{64}')


@dataclass(frozen=True, slots=True, repr=False)
class CommittedProvisionEvidence:
    claim: StagedProvisionLaunchClaim
    binding: ProvisionLaunchBinding
    grant: VerifiedProvisionGrant
    execution_authorized: Literal[False] = False


def _current_provision_launch_binding(
    *, run_public_id: str, task_id: str, worker_fingerprint: str, provision_source: ProvisionSourceCandidate
) -> tuple[ProvisionLaunchBinding, int] | None:
    """Derive current inputs under policy/resource/Plan/reservation locks before locking the child."""
    apply_source = provision_source_fingerprint(provision_source)
    if apply_source is None:
        return None
    session = db.session()
    if (
        not _uuid(run_public_id)
        or type(task_id) is not str
        or not 1 <= len(task_id) <= 64
        or type(worker_fingerprint) is not str
        or _HEX.fullmatch(worker_fingerprint) is None
        or not session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or session.get_bind().dialect.name != 'postgresql'
    ):
        return None
    row = session.execute(
        select(JobExecution.id, JobExecution.integration_instance_id, JobExecution.payload_json).where(
            JobExecution.public_id == run_public_id, JobExecution.operation == KUBESPRAY_APPLY_OPERATION
        )
    ).one_or_none()
    if row is None:
        return None
    run_id, connection_id, payload = row
    if type(connection_id) is not int or connection_id <= 0 or type(payload) is not dict:
        return None
    reservation, fingerprint = payload.get('reservation_id'), payload.get('plan_fingerprint')
    if not _uuid(reservation) or type(reservation) is not str or type(fingerprint) is not str:
        return None
    approval = review_current_plan_acknowledgement(
        connection_id=connection_id, plan_fingerprint=fingerprint, now=datetime.now(UTC)
    )
    if approval is None:
        return None
    try:
        plan, expected_keys = _plan_targets(connection_id, approval)
        adoption = session.execute(
            select(AutomationRunReservationAdoption)
            .where(
                AutomationRunReservationAdoption.reservation_id == reservation,
                AutomationRunReservationAdoption.run_job_id == run_id,
                AutomationRunReservationAdoption.plan_job_id == plan.id,
            )
            .with_for_update(of=AutomationRunReservationAdoption)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if adoption is None or _historical_fingerprint(plan, adoption) != fingerprint:
            return None
        rows = _reservation_rows(reservation)
        _require_claims(rows, adoption, fingerprint, connection_id)
        if tuple(sorted(r.resource_key for r in rows)) != expected_keys:
            return None
    except (TargetReservationDenied, RunRecoveryDenied):
        return None
    if (
        review_current_plan_acknowledgement(
            connection_id=connection_id, plan_fingerprint=fingerprint, now=datetime.now(UTC)
        )
        != approval
    ):
        return None
    target_binding = payload_fingerprint(
        {'active_resource_keys': list(expected_keys), 'plan_acknowledgement_fingerprint': payload_fingerprint(approval)}
    )
    current = ProvisionLaunchBinding(
        connection_id=connection_id,
        run_public_id=run_public_id,
        plan_public_id=plan.public_id,
        reservation_id=reservation,
        requested_by=adoption.adopted_by_user_id,
        plan_fingerprint=fingerprint,
        targets_fingerprint=target_binding,
        source_sha=approval['source_sha'],
        environment_digest=approval['execution_environment_digest'],
        worker_fingerprint=worker_fingerprint,
        apply_source_fingerprint=apply_source,
    )
    return current, approval['approved_by']


def _stage_current_provision_launch(
    *, run_public_id: str, task_id: str, worker_fingerprint: str, provision_source: ProvisionSourceCandidate
) -> StagedProvisionLaunchClaim | None:
    bound = _current_provision_launch_binding(
        run_public_id=run_public_id,
        task_id=task_id,
        worker_fingerprint=worker_fingerprint,
        provision_source=provision_source,
    )
    if bound is None:
        return None
    current, approver = bound
    return _stage_provision_launch_claim(current=current, task_id=task_id, expected_approver=approver)


class _ProvisionStartDenied(ValueError):
    """Roll back a queued transition if its one-use claim cannot be staged."""


def _stage_queued_provision_start(
    *,
    current: ProvisionLaunchBinding,
    task_id: str,
    grant: VerifiedProvisionGrant,
) -> bool:
    """Start the exact adopted delivery under the Plan and Run row locks."""
    session = db.session()
    run = session.scalar(
        select(JobExecution)
        .where(JobExecution.public_id == current.run_public_id)
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    if (
        run is None
        or run.operation != KUBESPRAY_APPLY_OPERATION
        or run.celery_task_id != task_id
        or run.status != 'queued'
        or run.attempt_count != 0
        or run.max_attempts != 1
        or run.started_at is not None
        or run.completed_at is not None
        or run.cancel_requested_at is not None
        or grant.grant.binding != current
        or now >= grant.grant.expires_at
        or (run.expires_at is not None and now >= run.expires_at)
    ):
        return False
    run.status = 'running'
    run.attempt_count = 1
    run.started_at = now
    run.heartbeat_at = now
    run.expires_at = min(run.expires_at or grant.grant.expires_at, grant.grant.expires_at)
    run.progress_message = 'Isolated Kubespray worker started'
    session.flush()
    return True


def _commit_current_provision_launch(
    *, run_public_id: str, task_id: str, worker_fingerprint: str, provision_source: ProvisionSourceCandidate
) -> CommittedProvisionEvidence | None:
    """Compose fresh target qualification, a one-use commit, and independent readback.

    Caller must be the independently measured isolated worker, and own its
    original task delivery and qualified source context. This returns evidence
    only; the queued-to-running transition and one-use claim commit atomically.
    No credentials, transport, resource release or terminal status change.
    A consumed claim is never retried if post-commit readback fails.
    """
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return None

    try:
        with session.begin():
            bound = _current_provision_launch_binding(
                run_public_id=run_public_id,
                task_id=task_id,
                worker_fingerprint=worker_fingerprint,
                provision_source=provision_source,
            )
            if bound is None:
                return None
            current, approver = bound
            verified = read_verified_provision_grant(current=current, now=datetime.now(UTC))
            if verified is None or verified.grant.approved_by != approver:
                return None
            if not _stage_queued_provision_start(current=current, task_id=task_id, grant=verified):
                return None
            staged = _stage_provision_launch_claim(current=current, task_id=task_id, expected_approver=approver)
            if staged is None or read_verified_provision_grant(current=current, now=datetime.now(UTC)) != verified:
                raise _ProvisionStartDenied
    except (_ProvisionStartDenied, SQLAlchemyError):
        return None

    if not _observe_committed_provision_claim(claim=staged, current=current, task_id=task_id, expected_grant=verified):
        return None
    return CommittedProvisionEvidence(staged, current, verified)


def _recheck_current_provision_plan(
    *, evidence: CommittedProvisionEvidence, task_id: str, provision_source: ProvisionSourceCandidate
) -> bool:
    """Re-derive the current Plan and target lock scope without consuming another claim."""
    session = db.session()
    if (
        type(evidence) is not CommittedProvisionEvidence
        or session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or session.get_bind().dialect.name != 'postgresql'
    ):
        return False
    binding = evidence.binding
    try:
        with session.begin():
            session.execute(text("SET LOCAL lock_timeout = '1s'"))
            session.execute(text("SET LOCAL statement_timeout = '2s'"))
            if session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed':
                return False
            bound = _current_provision_launch_binding(
                run_public_id=binding.run_public_id,
                task_id=task_id,
                worker_fingerprint=binding.worker_fingerprint,
                provision_source=provision_source,
            )
            return bound == (binding, evidence.grant.grant.approved_by)
    except SQLAlchemyError:
        return False
