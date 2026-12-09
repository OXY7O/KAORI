"""Independent inactive Archive S3 configuration and synthetic proof (#5609)."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections.abc import Mapping
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import undefer

from app.artifact_storage.candidate_profile import validate_candidate_profile
from app.artifact_storage.database_cutover import (
    candidate_digest,
    candidate_qualification_digest,
    generation_verified,
    latest_candidate,
    materialize_candidate_ca,
)
from app.artifact_storage.legacy_adoption import legacy_adoption_presentation
from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.artifact_storage.s3 import S3ArtifactStorage, S3TransportOptions
from app.artifact_storage.service import selected_database_revision
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    SCHEMA,
    qualify_archive_s3_credential_payload,
)
from app.models.archive import ArchiveStorageCandidate
from app.models.job import JobExecution
from app.models.storage_runtime import StorageLocalProfile

_REVISION = re.compile(r'[a-f0-9]{32}')


def save_candidate(values: Mapping[str, str]) -> str:
    profile = validate_candidate_profile(values)
    pair = qualify_archive_s3_credential_payload(
        {
            'schema': SCHEMA,
            'access_key_id': values['access_key_id'],
            'secret_access_key': values['secret_access_key'],
        }
    )
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Enter raw credentials.')
    previous = latest_candidate(ArchiveStorageCandidate, lock=True)
    if values['revision'] != (previous.revision if previous else ''):
        raise ValueError('Candidate changed; reload before replacing.')
    # Append an immutable generation. Concurrent saves collide on the next
    # primary key and roll back; the selected revision is never overwritten.
    row = ArchiveStorageCandidate(id=previous.id + 1 if previous is not None else 1)
    db.session.add(row)
    row.revision = uuid4().hex
    row.endpoint_url = str(profile['endpoint_url'])
    row.bucket = str(profile['bucket'])
    row.region = str(profile['region'])
    row.prefix = str(profile['prefix'])
    row.force_path_style = bool(profile['force_path_style'])
    row.access_key_id = pair.access_key_id
    row.secret_access_key = pair.secret_access_key
    row.updated_at = datetime.now(UTC)
    return row.revision


def require_candidate_target(revision: str) -> None:
    if not _REVISION.fullmatch(revision):
        raise ValueError('Invalid revision.')
    current = db.session.scalar(
        select(ArchiveStorageCandidate.revision).order_by(ArchiveStorageCandidate.id.desc()).limit(1)
    )
    if current != revision:
        raise ValueError('Candidate revision changed.')
    candidate_digest('archive', revision)


def candidate_presentation() -> dict[str, object]:
    from app.artifact_storage.runtime_lock import storage_configuration_available

    row = latest_candidate(ArchiveStorageCandidate)
    if row is None:
        defaults = {} if storage_configuration_available() else legacy_adoption_presentation('archive')
        return {'revision': '', 'status': 'Not configured', 'region': 'us-east-1', **defaults}
    jobs = db.session.scalars(
        select(JobExecution)
        .where(
            JobExecution.job_type == 'data_lifecycle',
            JobExecution.operation.in_(('verify_storage_candidate', 'apply_archive_storage')),
            JobExecution.scope_type == 'archive_storage_candidate',
            JobExecution.scope_key.in_(('s3', 'apply')),
        )
        .order_by(JobExecution.created_at.desc())
        .limit(20)
    ).all()
    job = next((j for j in jobs if (j.payload_json or {}).get('revision') == row.revision), None)
    status = 'Synthetic candidate verified' if generation_verified('archive', row) else 'Verification required'
    if job is not None:
        evidence = (job.payload_json or {}).get('verification_evidence') or {}
        if (
            job.operation == 'apply_archive_storage'
            and job.status == 'succeeded'
            and generation_verified('archive', row)
        ):
            status = (
                'Activated' if selected_database_revision('archive') == row.revision else 'Synthetic candidate verified'
            )
        elif (
            job.status == 'succeeded'
            and evidence.get('verified') is True
            and evidence.get('candidate_revision') == row.revision
            and generation_verified('archive', row)
        ):
            status = 'Synthetic candidate verified'
        else:
            status = {'queued': 'Queued', 'running': 'Verifying'}.get(job.status, 'Verification not accepted')
    try:
        candidate_qualification_digest('archive', row)
        approved = True
    except (ValueError, OSError):
        approved = False
    return {
        'selected_revision': selected_database_revision('archive'),
        'revision': row.revision,
        'status': status if approved else 'Independent target approval required',
        'target_approved': approved,
        'endpoint_url': row.endpoint_url,
        'bucket': row.bucket,
        'region': row.region,
        'prefix': row.prefix,
        'force_path_style': row.force_path_style,
        'trust_mode': ('custom' if row.approved_ca_bundle is not None else 'system') if approved else '',
    }


def verify_candidate(revision: str) -> str:
    """Run worker-only synthetic checksum proof, not a restore or retention run."""
    require_candidate_target(revision)
    row = db.session.execute(
        select(ArchiveStorageCandidate)
        .options(
            undefer(ArchiveStorageCandidate.access_key_id),
            undefer(ArchiveStorageCandidate.secret_access_key),
        )
        .where(ArchiveStorageCandidate.revision == revision)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise ValueError('Candidate changed or is unapproved.')
    pair = qualify_archive_s3_credential_payload(
        {
            'schema': SCHEMA,
            'access_key_id': row.access_key_id,
            'secret_access_key': row.secret_access_key,
        }
    )
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Candidate credential is unqualified.')
    digest = candidate_qualification_digest('archive', row)
    with TemporaryDirectory(prefix='kaori-archive-candidate-') as directory:
        root = Path(directory)
        backend = S3ArtifactStorage(
            bucket=row.bucket,
            region=row.region,
            endpoint_url=row.endpoint_url,
            access_key_id=pair.access_key_id,
            secret_access_key=pair.secret_access_key,
            prefix=row.prefix,
            force_path_style=row.force_path_style,
            cache_dir=root / 'download',
            transport=S3TransportOptions(
                ca_bundle=materialize_candidate_ca('archive', row, root),
                explicit_tls_trust=True,
                strict_profile=True,
            ),
        )
        try:
            verify_archive_synthetic_backend(backend, root)
        finally:
            backend.client.close()
    require_candidate_target(revision)
    if candidate_qualification_digest('archive', row) != digest:
        raise ValueError('Archive target trust changed during verification.')
    return digest


def verify_archive_synthetic_backend(backend: S3ArtifactStorage, root: Path) -> None:
    """Reuse the canonical Archive data/manifest checksum and cleanup probe."""
    from app.platform_operations.data_lifecycle.retention.archive_reader import _verify_stored_file

    data = root / 'data.jsonl.gz'
    data.write_bytes(gzip.compress(b'{"synthetic":true}\n', mtime=0))
    manifest = root / 'manifest.json'
    manifest.write_text(
        json.dumps(
            {
                'synthetic': True,
                'sha256': hashlib.sha256(data.read_bytes()).hexdigest(),
            }
        ),
        encoding='utf-8',
    )
    key_root = f'archive-storage-verification/{uuid4().hex}'
    keys: list[str] = []
    try:
        backend.test_connection()
        for source in (data, manifest):
            # Track the unique intended key before uploading in case response is lost.
            relative_key = f'{key_root}/{source.name}'
            intended = f'{backend.prefix}/{relative_key}' if backend.prefix else relative_key
            keys.append(intended)
            stored = backend.save_file(source, relative_key)
            if stored.object_key != intended:
                raise RuntimeError('Unexpected synthetic object key.')
            _verify_stored_file(
                backend=backend,
                object_key=stored.object_key,
                expected_size=source.stat().st_size,
                expected_checksum=hashlib.sha256(source.read_bytes()).hexdigest(),
            )
    finally:
        cleanup_failed = False

        def delete_and_confirm(key: str) -> None:
            nonlocal cleanup_failed
            try:
                backend.delete(key)
                cleanup_failed = backend.exists(key) or cleanup_failed
            except (BotoCoreError, ClientError, OSError):
                cleanup_failed = True

        # Run all tracked cleanups once, even when a callback raises. Register
        # in reverse so actual deletion still follows the attempted upload order.
        with ExitStack() as cleanup:
            for key in reversed(keys):
                cleanup.callback(delete_and_confirm, key)
        if cleanup_failed:
            raise RuntimeError('Synthetic object cleanup could not be confirmed.') from None


def load_archive_candidate_presentation() -> dict[str, object] | None:
    """Read committed candidate metadata with bounded failure recovery."""
    try:
        return candidate_presentation()
    except (SQLAlchemyError, StorageRuntimeBusy, StorageRuntimeFenced):
        db.session.rollback()
        current_app.logger.warning('Archive S3 candidate metadata is unavailable.')
        return None


def archive_configuration_projection() -> dict[str, object]:
    """Project committed storage authority without changing selection."""
    from app.artifact_storage.runtime_lock import runtime_status_selection

    local_profile = db.session.get(StorageLocalProfile, 'archive')
    managed_root = (
        local_profile.root_dir
        if local_profile
        else str(Path(current_app.instance_path) / 'artifact-storage' / 'archive')
    )

    selection = runtime_status_selection('archive')

    pending = (
        db.session.query(JobExecution.id)
        .filter(
            JobExecution.job_type == 'data_lifecycle',
            JobExecution.operation == 'apply_archive_storage',
            JobExecution.status.in_(('queued', 'running', 'retrying', 'cancel_requested')),
        )
        .first()
        is not None
    )

    return {
        'archive_managed_local_root': managed_root,
        'archive_apply_epoch': (selection.epoch if selection and selection.source != 'fenced' else None),
        'archive_apply_pending': pending,
    }


def get_archive_configuration_job(
    job_id: int | None,
    *,
    actor_id: int,
) -> JobExecution | None:
    """Read only the actor-owned Archive configuration job."""
    job = db.session.get(JobExecution, job_id) if job_id is not None else None

    if (
        job is None
        or job.requested_by_user_id != actor_id
        or job.job_type != 'data_lifecycle'
        or job.operation != 'apply_archive_storage'
        or job.scope_type != 'archive_storage_candidate'
        or job.scope_key != 'apply'
        or (job.payload_json or {}).get('configuration_only') is not True
    ):
        return None

    return job
