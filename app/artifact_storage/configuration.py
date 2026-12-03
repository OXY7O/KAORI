"""Shared UI-owned storage configuration; no historical estate transition."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from flask import current_app

from app.artifact_storage.database_cutover import candidate_digest, latest_candidate, require_custodied_generation
from app.artifact_storage.local_profile import stage_configured_local_profile
from app.artifact_storage.runtime_lock import (
    require_exclusive_runtime_lock, runtime_status_selection, storage_configuration_available,
)
from app.artifact_storage.runtime_state import require_committed_selection
from app.artifact_storage.transition_intent import _locked_state, require_transition_quiescence
from app.extensions.db import db
from app.models.archive import ArchiveStorageCandidate
from app.models.job import JobExecution
from app.models.report import ReportStorageCandidate
from app.models.storage_runtime import StorageLocalProfile
from app.models.user import User
from app.platform_operations.notifications.service import stage_operational_activity


def configuration_presentation(domain: str) -> dict[str, Any]:
    """Read committed selector and current job metadata without provider I/O."""
    if not storage_configuration_available() or domain not in {'report', 'archive'}:
        return {}
    selected = runtime_status_selection(domain)
    if selected is None or selected.source not in {'legacy', 'committed'}:
        return {}
    profile = db.session.get(StorageLocalProfile, domain)
    kind, operation = ('report_storage', 'recover_same_target') if domain == 'report' else (
        'data_lifecycle', 'apply_archive_storage',
    )
    jobs = db.session.query(JobExecution).filter(
        JobExecution.job_type == kind, JobExecution.operation == operation,
        JobExecution.status.in_(('queued', 'running', 'retrying', 'cancel_requested')),
    ).order_by(JobExecution.created_at.desc()).limit(20).all()
    return {
        'epoch': selected.epoch,
        'root_dir': profile.root_dir if profile else str(Path(current_app.instance_path) / 'artifact-storage' / domain),
        'job_active': bool(jobs),
        'job_status': jobs[0].status.replace('_', ' ').title() if jobs else '',
    }


def _verify_s3(domain: str, revision: str) -> str:
    model = ReportStorageCandidate if domain == 'report' else ArchiveStorageCandidate
    candidate = latest_candidate(model, lock=True)
    if candidate is None or candidate.revision != revision:
        raise ValueError('Storage candidate changed.')
    if candidate.approved_target_digest is None:
        raise ValueError('Independent storage target approval is required.')
    digest = candidate_digest(domain, revision)
    if domain == 'archive':
        from app.platform_operations.data_lifecycle.storage_candidate import verify_candidate

        if verify_candidate(revision) != digest:
            raise ValueError('Archive target changed during verification.')
    else:
        from app.reports.storage.database_candidate import build_candidate_backend
        from app.reports.storage.service import verify_report_storage_backend

        with TemporaryDirectory(prefix='kaori-report-configuration-') as directory:
            storage = build_candidate_backend(revision, ca_directory=Path(directory))
            try:
                result = verify_report_storage_backend(
                    storage, 's3', publish_readiness=False, require_readback=True,
                )
            finally:
                storage.client.close()
        if not all(result.get(key) is True for key in ('verified', 'readback_verified', 'cleanup_confirmed')):
            raise ValueError('Report storage verification failed.')
    if candidate_digest(domain, revision) != digest:
        raise ValueError('Storage target changed during verification.')
    candidate.verified_target_digest = digest
    db.session.flush()
    require_custodied_generation(domain, revision)
    return digest


def stage_storage_configuration(domain: str, job: JobExecution) -> dict[str, Any]:
    """Verify then stage one atomic selector under the existing paired runtime locks.

    The canonical worker owns the transaction. This operation does not read,
    copy, delete, repin or disconnect any existing artifact. Exact-bound readers
    remain protected and an unqualified old reference cannot use a new target.
    """
    if domain not in {'report', 'archive'} or not storage_configuration_available():
        raise ValueError('PostgreSQL storage configuration is required.')
    require_exclusive_runtime_lock('report')
    require_exclusive_runtime_lock('archive')
    payload = job.payload_json or {}
    expected = {'configuration_only', 'epoch', 'backend', 'revision', 'auth_generation', 'local_path'}
    if (
        set(payload) - {'_progress'} != expected or payload['configuration_only'] is not True
        or ('_progress' in payload and not isinstance(payload['_progress'], dict))
    ):
        raise ValueError('Storage configuration payload is unqualified.')
    epoch, backend, revision = payload['epoch'], payload['backend'], payload['revision']
    local_path = payload['local_path']
    permission = 'reports.manage_storage' if domain == 'report' else 'platform_operations.manage_data_lifecycle'
    actor = db.session.get(User, job.requested_by_user_id, with_for_update={'of': User}, populate_existing=True)
    if (
        job.status != 'running' or actor is None or not actor.is_active or actor.is_external
        or type(payload['auth_generation']) is not int
        or actor.auth_session_version != payload['auth_generation']
        or not actor.has_permission(permission)
        or type(epoch) is not int or backend not in {'local', 's3'}
        or (backend == 'local' and (revision is not None or not isinstance(local_path, str)))
        or (backend == 's3' and (not isinstance(revision, str) or local_path is not None))
    ):
        raise ValueError('Storage configuration actor or input is unqualified.')
    require_transition_quiescence(current_job_id=job.id)
    authority = _locked_state(domain, epoch)
    if authority.phase != 'idle':
        raise ValueError('Storage authority changed.')
    if authority.active_source == 'committed':
        previous = require_committed_selection(
            domain, authority.active_backend, authority.active_revision, epoch, authority.active_receipt,
        )
        prior = {'source': previous.source, 'backend': previous.backend,
                 'revision': previous.revision, 'target_digest': previous.target_digest}
    elif authority.active_source == 'legacy' and authority.active_receipt is None:
        prior = {'source': 'legacy', 'backend': None, 'revision': None, 'target_digest': None}
    else:
        raise ValueError('Storage authority is unqualified.')
    if backend == 'local':
        if not isinstance(local_path, str):
            raise ValueError('Local storage path is required.')
        profile = stage_configured_local_profile(domain, local_path, actor_id=actor.id)
        target_revision, digest = profile.revision, profile.verified_digest
    else:
        if not isinstance(revision, str):
            raise ValueError('S3 storage revision is required.')
        target_revision, digest = revision, _verify_s3(domain, revision)
    db.session.flush()
    require_transition_quiescence(current_job_id=job.id)
    token = uuid4().hex
    identity = {'schema_version': 2, 'domain': domain, 'transition_id': token, 'epoch': epoch,
                'backend': backend, 'revision': target_revision, 'target_digest': digest}
    # Version 2 proves the requested configuration only. It deliberately makes
    # no claim about the historical estate; version 1 receipts remain readable.
    receipt = {
        'schema_version': 2, 'domain': domain, 'backend': backend, 'revision': revision,
        'target_revision': target_revision, 'target_digest': digest, 'epoch': epoch + 1,
        'transition_id': token, 'estate_fingerprint': None,
        'prepared_fingerprint': hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(',', ':')).encode(),
        ).hexdigest(),
        'previous': prior,
    }
    require_committed_selection(domain, backend, revision, epoch + 1, receipt)
    authority.active_source = 'committed'
    authority.active_backend = backend
    authority.active_revision = revision
    authority.active_receipt = receipt
    authority.phase = 'idle'
    authority.epoch = epoch + 1
    authority.target_readiness = None
    authority.transition_id = None
    authority.requested_backend = None
    authority.requested_revision = None
    authority.updated_at = datetime.now(UTC)
    stage_operational_activity(
        user_id=actor.id, event_type=f'{domain}_storage_transition', status='success',
        title='Storage Configuration Verified',
        message='Verified storage configuration selected. Existing artifact references were not changed.',
        metadata={**receipt, 'feedback_delivery': 'activity_center'},
    )
    return receipt
