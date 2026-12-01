"""Independent inactive Archive S3 configuration and synthetic proof (#5609)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.artifact_storage.candidate_profile import validate_candidate_profile
from app.artifact_storage.database_cutover import generation_verified, latest_candidate, qualification_digest
from app.artifact_storage.s3 import S3ArtifactStorage
from app.artifact_storage.legacy_adoption import legacy_adoption_presentation
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    SCHEMA,
    qualify_archive_s3_credential_payload,
)
from app.models.archive import ArchiveStorageCandidate
from app.models.job import JobExecution

_REVISION = re.compile(r'[a-f0-9]{32}')


def _approved_target(endpoint: str, bucket: str) -> bool:
    # Never inherit Report defaults from the legacy config loader.
    expected_endpoint = os.getenv('ARCHIVE_S3_ENDPOINT_URL', '').strip().rstrip('/')
    expected_bucket = os.getenv('ARCHIVE_S3_BUCKET', '').strip()
    # Reject a legacy loader/config mismatch instead of following another destination.
    configured_endpoint = str(current_app.config.get('ARCHIVE_S3_ENDPOINT_URL') or '').strip().rstrip('/')
    configured_bucket = str(current_app.config.get('ARCHIVE_S3_BUCKET') or '').strip()
    report_endpoint = str(current_app.config.get('REPORT_S3_ENDPOINT_URL') or '').strip().rstrip('/')
    report_bucket = str(current_app.config.get('REPORT_S3_BUCKET') or '').strip()
    return bool(
        expected_endpoint and expected_bucket
        and (expected_endpoint, expected_bucket) == (configured_endpoint, configured_bucket)
        and endpoint.rstrip('/') == expected_endpoint
        and bucket == expected_bucket
        and (endpoint.rstrip('/'), bucket) != (report_endpoint, report_bucket)
    )


def save_candidate(values: Mapping[str, str]) -> str:
    profile = validate_candidate_profile(values)
    pair = qualify_archive_s3_credential_payload({
        'schema': SCHEMA, 'access_key_id': values['access_key_id'],
        'secret_access_key': values['secret_access_key'],
    })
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
    target = db.session.execute(
        select(ArchiveStorageCandidate.endpoint_url, ArchiveStorageCandidate.bucket).where(
            ArchiveStorageCandidate.revision == revision,
        )
    ).one_or_none()
    if target is None or not _approved_target(target.endpoint_url, target.bucket):
        raise ValueError('Candidate target changed or lacks independent approval.')


def candidate_presentation() -> dict[str, object]:
    row = latest_candidate(ArchiveStorageCandidate)
    if row is None:
        return {'revision': '', 'status': 'Not configured', 'region': 'us-east-1',
                **legacy_adoption_presentation('archive')}
    jobs = db.session.scalars(
        select(JobExecution).where(
            JobExecution.job_type == 'data_lifecycle',
            JobExecution.operation == 'verify_storage_candidate',
            JobExecution.scope_type == 'archive_storage_candidate',
            JobExecution.scope_key == 's3',
        ).order_by(JobExecution.created_at.desc()).limit(20)
    ).all()
    job = next((j for j in jobs if (j.payload_json or {}).get('revision') == row.revision), None)
    status = 'Synthetic candidate verified' if generation_verified('archive', row) else 'Verification required'
    if job is not None:
        evidence = (job.payload_json or {}).get('verification_evidence') or {}
        if (
            job.status == 'succeeded' and evidence.get('verified') is True
            and evidence.get('candidate_revision') == row.revision and generation_verified('archive', row)
        ):
            status = 'Synthetic candidate verified'
        else:
            status = {'queued': 'Queued', 'running': 'Verifying'}.get(job.status, 'Verification not accepted')
    approved = _approved_target(row.endpoint_url, row.bucket)
    return {
        'selected_revision': current_app.config.get('ARCHIVE_S3_DATABASE_REVISION', '') if current_app.config.get('ARCHIVE_S3_CREDENTIAL_SOURCE') == 'database' else '',
        'revision': row.revision, 'status': status if approved else 'Independent target approval required',
        'target_approved': approved, 'endpoint_url': row.endpoint_url, 'bucket': row.bucket,
        'region': row.region, 'prefix': row.prefix, 'force_path_style': row.force_path_style,
    }


def verify_candidate(revision: str) -> str:
    """Run worker-only synthetic checksum proof, not a restore or retention run."""
    from app.platform_operations.data_lifecycle.retention.service import _verify_stored_file

    require_candidate_target(revision)
    row = db.session.execute(
        select(ArchiveStorageCandidate).options(
            undefer(ArchiveStorageCandidate.access_key_id), undefer(ArchiveStorageCandidate.secret_access_key),
        ).where(ArchiveStorageCandidate.revision == revision)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None or not _approved_target(row.endpoint_url, row.bucket):
        raise ValueError('Candidate changed or is unapproved.')
    pair = qualify_archive_s3_credential_payload({
        'schema': SCHEMA, 'access_key_id': row.access_key_id, 'secret_access_key': row.secret_access_key,
    })
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Candidate credential is unqualified.')
    digest = qualification_digest('archive', row)
    with TemporaryDirectory(prefix='kaori-archive-candidate-') as directory:
        root = Path(directory)
        backend = S3ArtifactStorage(
            bucket=row.bucket, region=row.region, endpoint_url=row.endpoint_url,
            access_key_id=pair.access_key_id, secret_access_key=pair.secret_access_key,
            prefix=row.prefix, force_path_style=row.force_path_style,
            cache_dir=root / 'download', ca_bundle=current_app.config.get('ARCHIVE_S3_CA_BUNDLE'),
        )
        data = root / 'data.jsonl.gz'
        data.write_bytes(gzip.compress(b'{"synthetic":true}\n', mtime=0))
        manifest = root / 'manifest.json'
        manifest.write_text(json.dumps({
            'synthetic': True, 'sha256': hashlib.sha256(data.read_bytes()).hexdigest(),
        }), encoding='utf-8')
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
                    backend=backend, object_key=stored.object_key, expected_size=source.stat().st_size,
                    expected_checksum=hashlib.sha256(source.read_bytes()).hexdigest(),
                )
        finally:
            cleanup_failed = False
            for key in keys:
                try:
                    backend.delete(key)
                    cleanup_failed = backend.exists(key) or cleanup_failed
                except Exception:
                    cleanup_failed = True
            if cleanup_failed:
                raise RuntimeError('Synthetic object cleanup could not be confirmed.')
    require_candidate_target(revision)
    if qualification_digest('archive', row) != digest:
        raise ValueError('Archive target trust changed during verification.')
    return digest
