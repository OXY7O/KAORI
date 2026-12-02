"""Apply verified Report S3 configuration from the development UI."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.artifact_storage.binding_migration import stage_initial_artifact_bindings
from app.artifact_storage.database_cutover import (
    latest_candidate, qualification_digest, require_verified_committed_generation,
)
from app.artifact_storage.local_profile import stage_managed_local_profile
from app.artifact_storage.retained_readers import _report_inventory
from app.artifact_storage.runtime_lock import (
    development_report_storage, runtime_status_selection, storage_runtime_lock,
)
from app.artifact_storage.transition_coordinator import _stage_prepared_selection
from app.artifact_storage.transition_intent import stage_transition_intent
from app.artifact_storage.transition_readiness import stage_requested_target_readiness
from app.extensions.db import db
from app.models.job import JobExecution
from app.models.report import ReportStorageCandidate
from app.models.user import User
from app.reports.storage.database_candidate import require_candidate_revision


def _references(revision: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    require_candidate_revision(revision)
    target = require_verified_committed_generation('report', revision)
    s3 = _report_inventory(target.prefix)
    if s3 and qualification_digest('report', target) != target.approved_target_digest:
        raise ValueError('Retained S3 reports require the original destination.')
    return s3, _report_inventory('', 'local')


def recovery_presentation(revision: str) -> dict[str, Any]:
    """Expose Apply for a verified revision; no legacy credential resolution."""
    if not development_report_storage() or not revision:
        return {}
    try:
        selected = runtime_status_selection('report')
        if selected is None or selected.source != 'legacy':
            return {}
        s3, local = _references(revision)
        jobs = db.session.scalars(select(JobExecution).where(
            JobExecution.job_type == 'report_storage', JobExecution.operation == 'recover_same_target',
            JobExecution.scope_key == 's3-recovery',
        ).order_by(JobExecution.created_at.desc()).limit(20)).all()
        job = next((item for item in jobs if (item.payload_json or {}).get('revision') == revision
                    and (item.payload_json or {}).get('epoch') == selected.epoch), None)
        return {
            'epoch': selected.epoch, 'references': s3 + local,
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
        raise ValueError('Storage apply job is unqualified.')
    return job


def apply_recovery(job_id: int, task_id: str) -> dict[str, Any]:
    """Commit the verified S3 revision and retained bindings in one transaction."""
    if not development_report_storage():
        raise ValueError('Development PostgreSQL storage apply is required.')
    with storage_runtime_lock('report', exclusive=True):
        try:
            job = require_recovery_job(job_id, task_id, lock=True)
            payload = job.payload_json or {}
            revision, epoch = payload['revision'], payload['epoch']
            actor_id = job.requested_by_user_id
            if actor_id is None:
                raise ValueError('Storage apply actor is required.')
            actor = db.session.get(User, actor_id, with_for_update=True, populate_existing=True)
            if (
                actor is None or not actor.is_active or actor.is_external
                or actor.auth_session_version != payload['auth_generation']
                or not actor.has_permission('reports.manage_storage')
                or type(epoch) is not int or not isinstance(revision, str)
            ):
                raise ValueError('Storage apply actor or input is unqualified.')
            candidate = latest_candidate(ReportStorageCandidate, lock=True)
            if candidate is None or candidate.revision != revision:
                raise ValueError('Storage candidate changed.')
            s3, local = _references(revision)
            token, _ = stage_transition_intent(
                'report', backend='s3', revision=revision, expected_epoch=epoch, actor_id=actor.id,
            )
            db.session.flush()
            if local:
                stage_managed_local_profile('report', actor_id=actor.id)
                db.session.flush()
            stage_initial_artifact_bindings(
                'report', transition_id=token, expected_epoch=epoch + 1,
                retained_s3_revision=revision if s3 else None, actor_id=actor.id,
                development_same_target=bool(s3),
            )
            db.session.flush()
            stage_requested_target_readiness(
                'report', transition_id=token, expected_epoch=epoch + 1, actor_id=actor.id,
            )
            db.session.flush()
            receipt = _stage_prepared_selection(
                'report', transition_id=token, expected_epoch=epoch + 1, actor_id=actor.id,
            )
            db.session.commit()
            return receipt
        except Exception:
            db.session.rollback()
            raise
