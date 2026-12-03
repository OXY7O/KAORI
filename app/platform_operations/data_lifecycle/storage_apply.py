"""Explicit disposable DEV Archive cutoff; never a native recovery path."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from flask import current_app
from sqlalchemy import select

from app.artifact_storage.binding_migration import _registry_rows
from app.artifact_storage.database_cutover import latest_candidate
from app.artifact_storage.local_profile import (
    _canonical_root, _roots_overlap, _verify_local, local_profile_digest,
    validate_managed_local_directory,
)
from app.artifact_storage.runtime_lock import development_report_storage, storage_runtime_pair_lock
from app.artifact_storage.service import resolve_app_path
from app.artifact_storage.transition_coordinator import _stage_prepared_selection
from app.artifact_storage.transition_intent import _locked_state, require_transition_quiescence, stage_transition_intent
from app.artifact_storage.transition_readiness import stage_requested_target_readiness
from app.extensions.db import db
from app.models.archive import ArchiveStorageCandidate
from app.models.job import JobExecution
from app.models.report import Report
from app.models.storage_runtime import StorageLocalProfile, StorageRuntimeAuthority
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


def stage_development_archive_local_path(value: str, *, actor_id: int) -> StorageLocalProfile:
    """Qualify a managed Local root without migrating any disconnected artifacts."""
    from app.artifact_storage.runtime_lock import require_exclusive_runtime_lock

    require_exclusive_runtime_lock('archive')
    require_exclusive_runtime_lock('report')
    if not development_report_storage():
        raise ValueError('Development Local configuration is required.')
    root = validate_managed_local_directory(value, domain='archive')
    instance = Path(current_app.instance_path).resolve(strict=True)
    peer = db.session.get(StorageLocalProfile, 'report', populate_existing=True)
    peer_authority = db.session.get(StorageRuntimeAuthority, 'report', populate_existing=True)
    if peer is not None and _roots_overlap(root, _canonical_root(peer.root_dir)):
        raise ValueError('Report and Archive storage directories overlap.')
    if peer is None:
        if peer_authority is not None and peer_authority.active_source == 'committed':
            if peer_authority.active_backend == 'local' or db.session.scalar(
                select(Report.id).where(Report.file_path.like('local:%')).limit(1)
            ) is not None:
                raise ValueError('Peer historical Local profile is missing.')
        else:
            legacy = resolve_app_path(current_app.config.get('REPORT_LOCAL_STORAGE_DIR'), instance)
            if _roots_overlap(root, legacy):
                raise ValueError('Report and Archive storage directories overlap.')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = _canonical_root(validate_managed_local_directory(str(root), domain='archive'))
    if peer is not None and _roots_overlap(root, _canonical_root(peer.root_dir)):
        raise ValueError('Report and Archive storage directories overlap.')
    _verify_local(root)
    row = db.session.get(StorageLocalProfile, 'archive', with_for_update=True, populate_existing=True)
    previous_revision = row.revision if row is not None else None
    if row is not None and row.verified_digest != local_profile_digest('archive', row.revision, Path(row.root_dir)):
        raise ValueError('Previous Local profile identity is unqualified.')
    revision = row.revision if row is not None and row.root_dir == str(root) else uuid4().hex
    digest = local_profile_digest('archive', revision, root)
    if row is None:
        row = StorageLocalProfile(domain='archive', revision=revision, root_dir=str(root),
                                  verified_digest=digest, verified_at=datetime.now(UTC))
        db.session.add(row)
    else:
        row.revision, row.root_dir, row.verified_digest = revision, str(root), digest
        row.verified_at = datetime.now(UTC)
    stage_operational_activity(
        user_id=actor_id, event_type='archive_storage_local_qualification', status='success',
        title='Archive Local Storage Verified',
        message='Managed directory passed write, readback and cleanup verification.',
        metadata={'revision': revision, 'previous_revision': previous_revision, 'outcome': 'local_qualified'},
    )
    return row


def apply_dev_cutover(job_id: int, task_id: str) -> dict[str, Any]:
    """One atomic DEV selection and explicit historical disconnect."""
    if not development_report_storage():
        raise ValueError('Development PostgreSQL Archive apply is required.')
    # The existing paired fence prevents concurrent Report Local relocation.
    with storage_runtime_pair_lock():
        try:
            job = require_apply_job(job_id, task_id, lock=True)
            payload = job.payload_json or {}
            epoch, backend, revision = payload['epoch'], payload['backend'], payload['revision']
            local_path = payload.get('local_path')
            actor_id = job.requested_by_user_id
            actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
            if (
                job.status != 'running' or actor is None or not actor.is_active or actor.is_external
                or actor.auth_session_version != payload['auth_generation']
                or not actor.has_permission('platform_operations.manage_data_lifecycle')
                or type(epoch) is not int or backend not in {'local', 's3'}
                or (backend == 'local' and (revision is not None or not isinstance(local_path, str)))
                or (backend == 's3' and local_path is not None)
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
                if not isinstance(local_path, str):
                    raise ValueError('Local storage path is required.')
                stage_development_archive_local_path(local_path, actor_id=actor.id)
                db.session.flush()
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
