"""Internal transition intent staging; not a public activation endpoint."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from app.artifact_storage.database_cutover import require_verified_committed_generation
from app.artifact_storage.runtime_lock import require_exclusive_runtime_lock
from app.artifact_storage.runtime_state import require_committed_selection
from app.extensions.db import db
from app.models.storage_runtime import StorageRuntimeAuthority
from app.platform_operations.notifications.service import stage_operational_activity


def require_transition_quiescence(*, current_job_id: int | None = None) -> None:
    """Reject a non-quiescent committed operation estate.

    Match the existing native database-transition preflight's active-job
    and generating-report boundary and include incomplete Archive writes.
    This check is not a broker or producer drain; callers still need the
    independently admitted stopped/drained deployment.
    """
    from app.models.archive import ACTIVE_ARCHIVE_STATUSES, ArchiveArtifact
    from app.models.job import JobExecution
    from app.models.report import Report
    from app.platform_operations.jobs.constants import ACTIVE_JOB_STATUSES

    active_jobs = select(JobExecution.id).where(JobExecution.status.in_(ACTIVE_JOB_STATUSES))
    if current_job_id is not None:
        active_jobs = active_jobs.where(JobExecution.id != current_job_id)
    if (
        db.session.scalar(active_jobs.limit(1)) is not None
        or db.session.scalar(select(Report.id).where(Report.status == 'generating').limit(1)) is not None
        or db.session.scalar(
            select(ArchiveArtifact.id)
            .where(
                ArchiveArtifact.status.in_(ACTIVE_ARCHIVE_STATUSES),
            )
            .limit(1)
        )
        is not None
    ):
        raise ValueError('Operation estate is not quiescent.')


def _locked_state(domain: str, expected_epoch: int) -> StorageRuntimeAuthority:
    require_exclusive_runtime_lock(domain)
    row = db.session.scalars(
        select(StorageRuntimeAuthority)
        .where(
            StorageRuntimeAuthority.domain == domain,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None or row.active_source not in {'legacy', 'committed'} or row.epoch != expected_epoch:
        raise ValueError('Storage transition authority changed or is unavailable.')
    return row


def stage_transition_intent(
    domain: str,
    *,
    backend: str,
    revision: str | None,
    expected_epoch: int,
    actor_id: int,
    expected_source: str = 'legacy',
) -> tuple[str, dict[str, Any]]:
    """Stage a durable drain fence and audit in the caller-owned transaction.

    Requires exclusive runtime ownership. Caller must commit before releasing
    the lock; no provider I/O, active selection, or implicit commit here.
    Not exposed through a route or CLI until recovery/consumer admission.
    """
    row = _locked_state(domain, expected_epoch)
    if row.phase != 'idle' or row.active_source != expected_source or backend not in {'local', 's3'}:
        raise ValueError('Storage transition cannot be staged.')
    if expected_source == 'committed':
        require_committed_selection(domain, row.active_backend, row.active_revision, row.epoch, row.active_receipt)
    elif expected_source != 'legacy' or row.active_receipt is not None:
        raise ValueError('Storage source receipt is unqualified.')
    if backend == 's3':
        if revision is None:
            raise ValueError('Exact verified S3 revision is required.')
        if row.active_source == 'legacy':
            require_verified_committed_generation(domain, revision)
        else:
            from app.artifact_storage.database_cutover import require_custodied_generation

            require_custodied_generation(domain, revision)
    elif revision is not None:
        raise ValueError('Local storage does not accept an S3 revision.')
    transition_id = uuid4().hex
    row.target_readiness = None
    row.phase = 'draining'
    row.epoch += 1
    row.transition_id = transition_id
    row.requested_backend = backend
    row.requested_revision = revision
    row.updated_at = datetime.now(UTC)
    feedback = stage_operational_activity(
        user_id=actor_id,
        event_type=f'{domain}_storage_transition',
        status='info',
        title='Storage Transition Staged',
        message='Runtime fenced. No backend change has been applied.',
        metadata={
            'domain': domain,
            'transition_id': transition_id,
            'epoch': row.epoch,
            'requested_backend': backend,
            'revision': revision,
            'outcome': 'draining',
        },
    )
    return transition_id, feedback


def stage_pre_activation_abort(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
) -> dict[str, Any]:
    """Abort only a drain intent that has not entered provider mutation.

    No failed-state recovery or committed rollback is authorized here.
    Caller owns the same transaction and exclusive lock contract.
    """
    row = _locked_state(domain, expected_epoch)
    if (
        row.active_source != 'legacy'
        or row.phase != 'draining'
        or row.transition_id != transition_id
        or row.target_readiness is not None
    ):
        raise ValueError('Storage transition cannot be aborted after target preparation.')
    row.target_readiness = None
    row.phase = 'idle'
    row.epoch += 1
    row.transition_id = None
    row.requested_backend = None
    row.requested_revision = None
    row.updated_at = datetime.now(UTC)
    return stage_operational_activity(
        user_id=actor_id,
        event_type=f'{domain}_storage_transition',
        status='info',
        title='Storage Transition Aborted',
        message='Pre-activation intent cleared. Existing legacy backend remains authoritative.',
        metadata={
            'domain': domain,
            'transition_id': transition_id,
            'epoch': row.epoch,
            'outcome': 'aborted_before_activation',
        },
    )


def stage_transition_failure(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
) -> dict[str, Any]:
    """Retain the pending target and fence after an interrupted transition."""
    row = _locked_state(domain, expected_epoch)
    if row.phase != 'draining' or row.transition_id != transition_id:
        raise ValueError('Storage transition failure cannot be recorded.')
    row.target_readiness = None
    row.phase = 'failed'
    row.epoch += 1
    row.updated_at = datetime.now(UTC)
    return stage_operational_activity(
        user_id=actor_id,
        event_type=f'{domain}_storage_transition',
        status='error',
        title='Storage Transition Fenced',
        message='Transition interrupted. Runtime remains fenced pending coordinated recovery.',
        metadata={'domain': domain, 'transition_id': transition_id, 'epoch': row.epoch, 'outcome': 'failed'},
    )
