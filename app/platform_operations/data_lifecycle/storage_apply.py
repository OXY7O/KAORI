"""Canonical Archive storage configuration worker."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.artifact_storage.configuration import stage_storage_configuration
from app.artifact_storage.runtime_lock import storage_configuration_available, storage_runtime_pair_lock
from app.extensions.db import db
from app.models.job import JobExecution
from app.platform_operations.jobs.service import mark_job_succeeded

OPERATION = 'apply_archive_storage'


def require_apply_job(job_id: int, task_id: str, *, lock: bool = False) -> JobExecution:
    job = db.session.get(JobExecution, job_id, with_for_update=lock, populate_existing=True)
    if (
        job is None
        or job.celery_task_id != task_id
        or job.job_type != 'data_lifecycle'
        or job.operation != OPERATION
        or job.scope_type != 'archive_storage_candidate'
        or job.scope_key != 'apply'
        or job.requested_by_user_id is None
        or job.status not in {'queued', 'running'}
        or not timedelta(0) <= datetime.now(UTC) - job.queued_at <= timedelta(minutes=5)
    ):
        raise ValueError('Archive apply job is unqualified.')
    return job


def apply_storage_configuration(job_id: int, task_id: str) -> dict[str, Any]:
    """Commit verified destination and canonical success together."""
    if not storage_configuration_available():
        raise ValueError('PostgreSQL storage configuration is required.')
    with storage_runtime_pair_lock():
        committed = False
        try:
            job = require_apply_job(job_id, task_id, lock=True)
            receipt = stage_storage_configuration('archive', job)
            result = {**receipt, 'outcome': 'committed'}
            completed = mark_job_succeeded(task_id, result_summary=result)
            if completed is None or completed.status != 'succeeded':
                raise RuntimeError('Archive configuration completion is unqualified.')
            committed = True
            return result
        finally:
            if not committed:
                # Release pending ORM work before either runtime fence opens.
                db.session.rollback()
