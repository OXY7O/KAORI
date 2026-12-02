"""Bounded first same-target Report recovery for the development review lane."""

from datetime import UTC, datetime, timedelta
from typing import Any

from flask import current_app
from sqlalchemy import select

from app.artifact_storage.binding_migration import stage_initial_artifact_bindings
from app.artifact_storage.database_cutover import (
    latest_candidate, qualification_digest, require_verified_committed_generation,
)
from app.artifact_storage.retained_readers import _checksum, _report_inventory, _verify_s3_inventory
from app.artifact_storage.runtime_lock import runtime_status_selection, storage_runtime_lock
from app.artifact_storage.transition_coordinator import _stage_prepared_selection
from app.artifact_storage.transition_intent import require_transition_quiescence, stage_transition_intent
from app.artifact_storage.transition_readiness import stage_requested_target_readiness
from app.extensions.db import db
from app.models.job import JobExecution
from app.models.report import ReportStorageCandidate
from app.models.user import User
from app.reports.storage.database_candidate import require_candidate_revision


def validate_recovery_checksums(references: list[dict[str, Any]], checksums: dict[str, str]) -> None:
    if set(checksums) != {str(item['id']) for item in references}:
        raise ValueError('Complete independent historical evidence is required.')
    for value in checksums.values():
        _checksum(value)


def _require_development() -> None:
    if current_app.config.get('APP_ENV') != 'development' or db.engine.dialect.name != 'postgresql':
        raise ValueError('Development PostgreSQL recovery is required.')


def _references(revision: str) -> list[dict[str, Any]]:
    require_candidate_revision(revision)
    target = require_verified_committed_generation('report', revision)
    if (
        current_app.config.get('REPORT_STORAGE_BACKEND') != 's3'
        or qualification_digest('report', target) != target.approved_target_digest
        or _report_inventory('', 'local')
    ):
        raise ValueError('Only the exact existing S3-only Report estate is supported.')
    return _report_inventory(target.prefix)


def recovery_presentation(revision: str) -> dict[str, Any]:
    """Read-only metadata; never resolve legacy or saved credential material."""
    try:
        _require_development()
        selected = runtime_status_selection('report')
        if not revision or selected is None or selected.source != 'legacy':
            return {}
        references = _references(revision)
        jobs = db.session.scalars(select(JobExecution).where(
            JobExecution.job_type == 'report_storage', JobExecution.operation == 'recover_same_target',
            JobExecution.scope_key == 's3-recovery',
        ).order_by(JobExecution.created_at.desc()).limit(20)).all()
        job = next((item for item in jobs if (item.payload_json or {}).get('revision') == revision
                    and (item.payload_json or {}).get('epoch') == selected.epoch), None)
        return {
            'epoch': selected.epoch, 'references': references,
            'job_active': job is not None and job.status in {'queued', 'running', 'retrying', 'cancel_requested'},
            'job_status': job.status.replace('_', ' ').title() if job is not None else '',
        }
    except (ValueError, OSError, RuntimeError):
        return {}


def require_recovery_job(job_id: int | None, task_id: str, *, lock: bool = False) -> JobExecution:
    job = db.session.get(JobExecution, job_id, with_for_update=lock, populate_existing=True) if job_id else None
    if (
        job is None or job.celery_task_id != task_id or job.job_type != 'report_storage'
        or job.operation != 'recover_same_target' or job.scope_type != 'report_storage_backend'
        or job.scope_key != 's3-recovery' or job.requested_by_user_id is None
        or job.status not in {'queued', 'running'}
        or not timedelta(0) <= datetime.now(UTC) - job.queued_at <= timedelta(minutes=5)
    ):
        raise ValueError('Recovery job authority is unqualified.')
    return job


def apply_recovery(job_id: int, task_id: str) -> dict[str, Any]:
    """Atomic same-target selection under exclusive ownership.

    No durable intermediate state is needed for this bounded, non-destructive
    transition: all bindings and the selection commit in the same transaction.
    A failure before commit leaves the previous authority intact.
    """
    _require_development()
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Recovery requires an isolated transaction.')
    with storage_runtime_lock('report', exclusive=True):
        try:
            job = require_recovery_job(job_id, task_id, lock=True)
            payload = job.payload_json or {}
            revision, epoch, checksums = payload['revision'], payload['epoch'], payload['checksums']
            actor_id = job.requested_by_user_id
            if actor_id is None:
                raise ValueError('Recovery actor is required.')
            actor = db.session.get(User, actor_id, with_for_update=True, populate_existing=True)
            if (
                actor is None or not actor.is_active or actor.is_external
                or actor.auth_session_version != payload['auth_generation']
                or not actor.has_permission('reports.manage_storage')
                or type(epoch) is not int or not isinstance(revision, str) or not isinstance(checksums, dict)
            ):
                raise ValueError('Recovery actor or input is unqualified.')
            require_transition_quiescence(current_job_id=job_id)
            candidate = latest_candidate(ReportStorageCandidate, lock=True)
            if candidate is None or candidate.revision != revision:
                raise ValueError('Recovery candidate changed.')
            references = _references(revision)
            validate_recovery_checksums(references, checksums)
            token, _ = stage_transition_intent(
                'report', backend='s3', revision=revision, expected_epoch=epoch, actor_id=actor.id,
            )
            db.session.flush()
            stage_initial_artifact_bindings(
                'report', transition_id=token, expected_epoch=epoch + 1,
                retained_s3_revision=revision, actor_id=actor.id, report_recovery_checksums=checksums,
            )
            db.session.flush()
            stage_requested_target_readiness(
                'report', transition_id=token, expected_epoch=epoch + 1, actor_id=actor.id,
            )
            db.session.flush()
            require_candidate_revision(revision)
            # Recheck independent content immediately before the selection.
            # The exclusive runtime lock blocks cooperating Report writers.
            target = require_verified_committed_generation('report', revision)
            _verify_s3_inventory(
                'report', revision, target, _report_inventory(target.prefix),
                report_recovery_checksums=checksums,
            )
            receipt = _stage_prepared_selection(
                'report', transition_id=token, expected_epoch=epoch + 1, actor_id=actor.id,
            )
            require_transition_quiescence(current_job_id=job_id)
            db.session.commit()
            return receipt
        except Exception:
            db.session.rollback()
            raise
