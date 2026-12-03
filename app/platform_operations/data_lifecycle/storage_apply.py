"""Explicit disposable DEV Archive cutoff; never a native recovery path."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.artifact_storage.binding_migration import _registry_rows
from app.artifact_storage.database_cutover import latest_candidate
from app.artifact_storage.local_profile import require_local_profile, stage_managed_local_profile
from app.artifact_storage.runtime_lock import development_report_storage, storage_runtime_lock
from app.artifact_storage.transition_coordinator import _stage_prepared_selection
from app.artifact_storage.transition_intent import _locked_state, require_transition_quiescence, stage_transition_intent
from app.artifact_storage.transition_readiness import stage_requested_target_readiness
from app.extensions.db import db
from app.models.archive import ArchiveStorageCandidate
from app.models.job import JobExecution
from app.models.storage_runtime import StorageLocalProfile
from app.models.user import User
from app.platform_operations.data_lifecycle.storage_candidate import verify_candidate
from app.platform_operations.jobs.service import mark_job_succeeded
from app.platform_operations.notifications.service import stage_operational_activity

OPERATION = 'apply_archive_storage'


def disconnect_archive_estate(rows: list[Any], *, epoch: int, actor_id: int) -> int:
    """Keep registry evidence, not live locators. No object or source deletion."""
    for row in rows:
        metadata = dict(row.metadata_json or {})
        if 'storage_disconnect' in metadata:
            raise ValueError('Archive is already disconnected.')
        metadata['storage_disconnect'] = {
            'schema_version': 1, 'mode': 'development_cutoff',
            'actor_id': actor_id, 'epoch': epoch, 'at': datetime.now(UTC).isoformat(),
            'original_status': row.status, 'original_backend': row.storage_backend,
            'original_binding': row.storage_binding,
            'original_data_key': row.data_object_key, 'original_manifest_key': row.manifest_object_key,
            'original_data_uri': row.data_uri, 'original_manifest_uri': row.manifest_uri,
            'original_storage_locator': metadata.pop('storage_locator', None),
            'original_supplements': metadata.pop('supplemental_artifacts', []),
        }
        row.metadata_json = metadata
        row.storage_backend = None
        row.storage_binding = None
        row.data_object_key = None
        row.manifest_object_key = None
        row.data_uri = None
        row.manifest_uri = None
        row.status = 'disconnected'
    return len(rows)


def require_apply_job(job_id: int, task_id: str, *, lock: bool = False) -> JobExecution:
    job = db.session.get(JobExecution, job_id, with_for_update=lock, populate_existing=True)
    if (
        job is None or job.celery_task_id != task_id or job.job_type != 'data_lifecycle'
        or job.operation != OPERATION or job.scope_type != 'archive_storage_candidate'
        or job.scope_key != 'apply' or job.requested_by_user_id is None
        or job.status not in {'queued', 'running'}
        or not timedelta(0) <= datetime.now(UTC) - job.queued_at <= timedelta(minutes=5)
    ):
        raise ValueError('Archive apply job is unqualified.')
    return job


def apply_dev_cutover(job_id: int, task_id: str) -> dict[str, Any]:
    """One atomic DEV selection and explicit historical disconnect."""
    if not development_report_storage():
        raise ValueError('Development PostgreSQL Archive apply is required.')
    with storage_runtime_lock('archive', exclusive=True):
        try:
            job = require_apply_job(job_id, task_id, lock=True)
            payload = job.payload_json or {}
            epoch, backend, revision = payload['epoch'], payload['backend'], payload['revision']
            actor_id = job.requested_by_user_id
            actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
            if (
                job.status != 'running' or actor is None or not actor.is_active or actor.is_external
                or actor.auth_session_version != payload['auth_generation']
                or not actor.has_permission('platform_operations.manage_data_lifecycle')
                or type(epoch) is not int or backend not in {'local', 's3'}
                or (backend == 'local' and revision is not None)
                or (backend == 's3' and not isinstance(revision, str))
                or payload.get('historical_ack') is not True
            ):
                raise ValueError('Archive apply actor or input is unqualified.')
            require_transition_quiescence(current_job_id=job.id)
            authority = _locked_state('archive', epoch)
            if authority.phase != 'idle':
                raise ValueError('Archive authority changed.')
            if backend == 's3':
                candidate = latest_candidate(ArchiveStorageCandidate, lock=True)
                if candidate is None or candidate.revision != revision:
                    raise ValueError('Archive candidate changed.')
                digest = verify_candidate(revision)
                candidate.verified_target_digest = digest
                db.session.flush()
            else:
                if db.session.get(StorageLocalProfile, 'archive') is None:
                    stage_managed_local_profile('archive', actor_id=actor.id, managed_only=True)
                    db.session.flush()
                else:
                    require_local_profile('archive')
            token, _ = stage_transition_intent(
                'archive', backend=backend, revision=revision, expected_epoch=epoch,
                actor_id=actor.id, expected_source=authority.active_source,
            )
            db.session.flush()
            # All pre-cutoff records remain as evidence, but cannot be used for
            # reads or purges against a newly selected destination.
            disconnected = disconnect_archive_estate(_registry_rows('archive'), epoch=epoch + 1, actor_id=actor.id)
            db.session.flush()
            stage_requested_target_readiness(
                'archive', transition_id=token, expected_epoch=epoch + 1, actor_id=actor.id,
            )
            db.session.flush()
            receipt = _stage_prepared_selection(
                'archive', transition_id=token, expected_epoch=epoch + 1, actor_id=actor.id,
            )
            require_transition_quiescence(current_job_id=job.id)
            result = {**receipt, 'disconnected_count': disconnected, 'mode': 'development_cutoff'}
            stage_operational_activity(
                user_id=actor.id, event_type='archive_storage_transition', status='success',
                title='Archive Storage Activated',
                message='DEV storage selected; previous archive access disconnected without object deletion.',
                metadata=result,
            )
            completed = mark_job_succeeded(task_id, result_summary=result)
            if completed is None or completed.status != 'succeeded':
                raise RuntimeError('Archive apply completion is unqualified.')
            return result
        except Exception:
            db.session.rollback()
            raise
