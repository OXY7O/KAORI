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
from sqlalchemy import select

from app.artifact_storage.archive_operations import require_archive_operations
from app.artifact_storage.database_cutover import candidate_digest, latest_candidate, require_custodied_generation
from app.artifact_storage.local_profile import stage_configured_local_profile, validate_managed_local_directory
from app.artifact_storage.report_operations import require_report_operations
from app.artifact_storage.runtime_lock import (
    StorageRuntimeBusy,
    require_exclusive_runtime_lock,
    runtime_status_selection,
    storage_configuration_available,
)
from app.artifact_storage.runtime_state import StorageRuntimeFenced, require_committed_selection
from app.artifact_storage.transition_intent import _locked_state
from app.extensions.db import db
from app.models.archive import ACTIVE_ARCHIVE_STATUSES, ArchiveArtifact, ArchiveStorageCandidate
from app.models.job import JobExecution
from app.models.report import Report, ReportStorageCandidate
from app.models.storage_runtime import StorageLocalProfile, StorageRuntimeAuthority
from app.models.user import User
from app.platform_operations.jobs.constants import ACTIVE_JOB_STATUSES
from app.platform_operations.notifications.service import stage_operational_activity

# Only fixed, non-secret reasons are projected to the canonical JobExecution.
_CONFIGURATION_FAILURES = {
    'storage_configuration_busy': 'Storage operations are active. Retry after the current storage jobs finish.',
    'storage_configuration_authority': 'The storage configuration changed. Refresh the settings and retry.',
    'storage_configuration_payload': 'The configuration request is invalid or no longer authorized. Reopen the dialog and retry.',
    'storage_configuration_local_boundary': 'Choose a dedicated folder inside KAORI artifact-storage.',
    'storage_configuration_local_overlap': 'Report and Archive must use separate storage folders.',
    'storage_configuration_local_profile': 'The saved Local storage profile could not be qualified.',
    'storage_configuration_target': 'The selected S3 destination or approved TLS trust could not be verified.',
    'storage_configuration_io': 'The selected storage destination is unavailable or not writable.',
    'storage_configuration_failed': 'Storage verification failed. Review the committed job evidence before retrying.',
}


def configuration_failure_message(code: str | None) -> str:
    return _CONFIGURATION_FAILURES.get(code or '', _CONFIGURATION_FAILURES['storage_configuration_failed'])


def configuration_failure_code(error: Exception) -> str:
    """Classify known fixed reasons without reflecting credentials or raw provider errors."""
    if isinstance(error, StorageRuntimeBusy):
        return 'storage_configuration_busy'
    if isinstance(error, StorageRuntimeFenced):
        return 'storage_configuration_authority'
    if isinstance(error, OSError):
        return 'storage_configuration_io'
    if type(error) is ValueError and len(error.args) == 1 and isinstance(error.args[0], str):
        return {
            'Storage operation estate is not quiescent.': 'storage_configuration_busy',
            'Storage configuration payload is unqualified.': 'storage_configuration_payload',
            'Storage configuration actor or input is unqualified.': 'storage_configuration_payload',
            'Storage transition authority changed or is unavailable.': 'storage_configuration_authority',
            'Storage authority changed.': 'storage_configuration_authority',
            'Storage authority is unqualified.': 'storage_configuration_authority',
            'Storage directory is outside the managed storage boundary.': 'storage_configuration_local_boundary',
            'Storage directory is not on the managed filesystem.': 'storage_configuration_local_boundary',
            'Invalid storage directory.': 'storage_configuration_local_boundary',
            'Report and Archive storage directories overlap.': 'storage_configuration_local_overlap',
            'Managed Local root is unqualified.': 'storage_configuration_local_profile',
            'Previous Local profile identity is unqualified.': 'storage_configuration_local_profile',
            'Local storage content qualification failed.': 'storage_configuration_io',
            'Local storage cleanup qualification failed.': 'storage_configuration_io',
            'Storage candidate changed.': 'storage_configuration_target',
            'Independent storage target approval is required.': 'storage_configuration_target',
            'Archive target changed during verification.': 'storage_configuration_target',
            'Report storage verification failed.': 'storage_configuration_target',
            'Storage target changed during verification.': 'storage_configuration_target',
        }.get(error.args[0], 'storage_configuration_failed')
    return 'storage_configuration_failed'


def require_configuration_quiescence(*, current_job_id: int) -> None:
    """Check only storage writers/readers while paired exclusive runtime locks are held.

    Normal destination selection is not a deployment-wide drain. Runtime integration,
    notification, inventory and unrelated background jobs must not block it.
    Queued storage jobs are still fenced before provider I/O.
    """
    require_exclusive_runtime_lock('report')
    require_exclusive_runtime_lock('archive')
    active_storage_jobs = select(JobExecution.id).where(
        JobExecution.status.in_(ACTIVE_JOB_STATUSES),
        JobExecution.job_type.in_(('report_generation', 'report_schedule', 'report_storage', 'data_lifecycle')),
        JobExecution.id != current_job_id,
    )
    if (
        db.session.scalar(active_storage_jobs.limit(1)) is not None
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
        raise ValueError('Storage operation estate is not quiescent.')


def configuration_presentation(domain: str) -> dict[str, Any]:
    """Read committed selector and current job metadata without provider I/O."""
    if not storage_configuration_available() or domain not in {'report', 'archive'}:
        return {}
    selected = runtime_status_selection(domain)
    if selected is None or selected.source not in {'legacy', 'committed'}:
        return {}
    profile = db.session.get(StorageLocalProfile, domain)
    kind, operation = (
        ('report_storage', 'recover_same_target')
        if domain == 'report'
        else (
            'data_lifecycle',
            'apply_archive_storage',
        )
    )
    jobs = (
        db.session.query(JobExecution)
        .filter(
            JobExecution.job_type == kind,
            JobExecution.operation == operation,
            JobExecution.status.in_(('queued', 'running', 'retrying', 'cancel_requested')),
        )
        .order_by(JobExecution.created_at.desc())
        .limit(20)
        .all()
    )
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
        if require_archive_operations().verify_candidate(revision) != digest:
            raise ValueError('Archive target changed during verification.')
    else:
        operations = require_report_operations()

        with TemporaryDirectory(prefix='kaori-report-configuration-') as directory:
            storage = operations.build_candidate_backend(revision, ca_directory=Path(directory))
            try:
                result = operations.verify_backend(
                    storage,
                    's3',
                    publish_readiness=False,
                    require_readback=True,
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


def _configuration_prior(authority: StorageRuntimeAuthority, domain: str, epoch: int) -> dict[str, Any]:
    if authority.phase != 'idle':
        raise ValueError('Storage authority changed.')
    if authority.active_source == 'committed':
        previous = require_committed_selection(
            domain,
            authority.active_backend,
            authority.active_revision,
            epoch,
            authority.active_receipt,
        )
        prior = {
            'source': previous.source,
            'backend': previous.backend,
            'revision': previous.revision,
            'target_digest': previous.target_digest,
        }
    elif authority.active_source == 'legacy' and authority.active_receipt is None:
        prior = {'source': 'legacy', 'backend': None, 'revision': None, 'target_digest': None}
    else:
        raise ValueError('Storage authority is unqualified.')
    return prior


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
        set(payload) - {'_progress'} != expected
        or payload['configuration_only'] is not True
        or ('_progress' in payload and not isinstance(payload['_progress'], dict))
    ):
        raise ValueError('Storage configuration payload is unqualified.')
    epoch, backend, revision = payload['epoch'], payload['backend'], payload['revision']
    local_path = payload['local_path']
    permission = 'reports.manage_storage' if domain == 'report' else 'platform_operations.manage_data_lifecycle'
    actor = db.session.get(User, job.requested_by_user_id, with_for_update={'of': User}, populate_existing=True)
    if (
        job.status != 'running'
        or actor is None
        or not actor.is_active
        or actor.is_external
        or type(payload['auth_generation']) is not int
        or actor.auth_session_version != payload['auth_generation']
        or not actor.has_permission(permission)
        or type(epoch) is not int
        or backend not in {'local', 's3'}
        or (backend == 'local' and (revision is not None or not isinstance(local_path, str)))
        or (backend == 's3' and (not isinstance(revision, str) or local_path is not None))
    ):
        raise ValueError('Storage configuration actor or input is unqualified.')
    require_configuration_quiescence(current_job_id=job.id)
    authority = _locked_state(domain, epoch)
    prior = _configuration_prior(authority, domain, epoch)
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
    require_configuration_quiescence(current_job_id=job.id)
    return _stage_configuration_receipt(
        authority,
        domain=domain,
        backend=backend,
        revision=revision,
        target_revision=target_revision,
        digest=digest,
        prior=prior,
        actor_id=actor.id,
    )


def _stage_configuration_receipt(
    authority: StorageRuntimeAuthority,
    *,
    domain: str,
    backend: str,
    revision: str | None,
    target_revision: str,
    digest: str,
    prior: dict[str, Any],
    actor_id: int,
) -> dict[str, Any]:
    """Reuse the same exact atomic selection receipt for bootstrap and UI."""
    epoch = authority.epoch
    token = uuid4().hex
    identity = {
        'schema_version': 2,
        'domain': domain,
        'transition_id': token,
        'epoch': epoch,
        'backend': backend,
        'revision': target_revision,
        'target_digest': digest,
    }
    # Version 2 proves the requested configuration only. It deliberately makes
    # no claim about the historical estate; version 1 receipts remain readable.
    receipt = {
        'schema_version': 2,
        'domain': domain,
        'backend': backend,
        'revision': revision,
        'target_revision': target_revision,
        'target_digest': digest,
        'epoch': epoch + 1,
        'transition_id': token,
        'estate_fingerprint': None,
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
        user_id=actor_id,
        event_type=f'{domain}_storage_transition',
        status='success',
        title='Storage Configuration Verified',
        message='Verified storage configuration selected. Existing artifact references were not changed.',
        metadata={**receipt, 'feedback_delivery': 'activity_center'},
    )
    return receipt


def stage_fresh_local_storage(*, actor_id: int) -> None:
    """Stage both virgin Local selectors in the first-admin transaction.

    No runtime operation can enter either domain while the caller owns the
    paired locks. Never adopt existing authority, files, candidates or jobs.
    Filesystem qualification is synthetic; the caller commits both selectors
    and the first administrator together or rolls back all database changes.
    """
    require_exclusive_runtime_lock('report')
    require_exclusive_runtime_lock('archive')
    if not storage_configuration_available():
        raise ValueError('Fresh storage bootstrap requires PostgreSQL.')
    actor = db.session.get(User, actor_id)
    if (
        actor is None
        or not actor.is_super_admin
        or not actor.is_active
        or actor.is_external
        or db.session.scalar(select(User.id).where(User.id != actor_id).limit(1)) is not None
    ):
        raise ValueError('Fresh storage bootstrap requires the first local administrator.')
    for model in (
        Report,
        ArchiveArtifact,
        ReportStorageCandidate,
        ArchiveStorageCandidate,
        JobExecution,
        StorageLocalProfile,
    ):
        if db.session.execute(select(model).limit(1)).first() is not None:
            raise ValueError('Fresh storage bootstrap requires an empty artifact and job registry.')

    authorities: dict[str, StorageRuntimeAuthority] = {}
    roots: dict[str, Path] = {}
    instance = Path(current_app.instance_path).resolve(strict=True)
    for domain in ('archive', 'report'):
        authority = _locked_state(domain, 0)
        if (
            authority.active_source != 'legacy'
            or authority.phase != 'idle'
            or any(
                value is not None
                for value in (
                    authority.active_backend,
                    authority.active_revision,
                    authority.active_receipt,
                    authority.target_readiness,
                    authority.transition_id,
                    authority.requested_backend,
                    authority.requested_revision,
                )
            )
        ):
            raise ValueError('Fresh storage bootstrap requires virgin storage authority.')
        root = validate_managed_local_directory(str(instance / 'artifact-storage' / domain), domain=domain)
        if root.exists() and any(root.iterdir()):
            raise ValueError('Fresh Local storage must use an empty managed domain directory.')
        authorities[domain], roots[domain] = authority, root

    prior = {'source': 'legacy', 'backend': None, 'revision': None, 'target_digest': None}
    for domain in ('archive', 'report'):
        profile = stage_configured_local_profile(
            domain,
            str(roots[domain]),
            actor_id=actor_id,
            fresh_bootstrap=True,
        )
        db.session.flush()
        _stage_configuration_receipt(
            authorities[domain],
            domain=domain,
            backend='local',
            revision=None,
            target_revision=profile.revision,
            digest=profile.verified_digest,
            prior=prior,
            actor_id=actor_id,
        )
    db.session.flush()
