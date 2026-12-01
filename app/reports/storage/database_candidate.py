"""Inactive Report S3 configuration using existing encrypted persistence (#5532)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import uuid4

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    qualify_report_s3_credential_payload,
)
from app.models.job import JobExecution
from app.models.report import ReportStorageCandidate
from app.reports.storage.s3 import S3ReportStorage

_REVISION = re.compile(r'[a-f0-9]{32}')


def _profile(values: Mapping[str, str]) -> dict[str, str | bool]:
    endpoint = values['endpoint_url'].strip()
    parsed = urlsplit(endpoint)
    if (
        len(endpoint) > 500 or parsed.scheme != 'https' or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.path not in {'', '/'} or parsed.query or parsed.fragment
        or any(char.isspace() for char in endpoint)
    ):
        raise ValueError('Use an HTTPS S3 endpoint without credentials or path.')
    _ = parsed.port  # Validate explicit port.
    bucket = values['bucket'].strip()
    region = values['region'].strip()
    prefix = values['prefix'].strip().strip('/')
    path_style = values['force_path_style']
    if (
        not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', bucket)
        or not re.fullmatch(r'[a-z0-9-]{1,80}', region)
        or len(prefix) > 500 or any(part in {'.', '..'} for part in prefix.split('/'))
        or any(ord(char) < 32 for char in prefix) or '\\' in prefix
        or path_style not in {'true', 'false'}
    ):
        raise ValueError('Invalid S3 profile.')
    return {
        'endpoint_url': endpoint, 'bucket': bucket, 'region': region, 'prefix': prefix,
        'force_path_style': path_style == 'true',
    }


def save_candidate(values: Mapping[str, str]) -> str:
    """Stage a complete replacement pair; caller owns transaction and audit."""
    profile = _profile(values)
    pair = qualify_report_s3_credential_payload({
        'schema': SCHEMA, 'access_key_id': values['access_key_id'],
        'secret_access_key': values['secret_access_key'],
    })
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Enter raw S3 credentials.')
    row = db.session.get(ReportStorageCandidate, 1, with_for_update=True, populate_existing=True)
    expected = values['revision']
    if expected != (row.revision if row else ''):
        raise ValueError('Candidate changed; reload before replacing.')
    if row is None:
        row = ReportStorageCandidate(id=1)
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


def require_candidate_revision(revision: str) -> None:
    if not _REVISION.fullmatch(revision):
        raise ValueError('Invalid candidate revision.')
    current = db.session.scalar(select(ReportStorageCandidate.revision).where(ReportStorageCandidate.id == 1))
    if current != revision:
        raise ValueError('Candidate revision changed.')


def _target_approved(endpoint: str, bucket: str) -> bool:
    # The isolated worker may only contact the existing deployment-approved
    # S3 endpoint and bucket. UI save never grants a new outbound destination.
    approved_endpoint = str(current_app.config.get('REPORT_S3_ENDPOINT_URL') or '').strip().rstrip('/')
    approved_bucket = str(current_app.config.get('REPORT_S3_BUCKET') or '').strip()
    return bool(approved_endpoint and approved_bucket and endpoint.rstrip('/') == approved_endpoint
                and bucket == approved_bucket)


def require_candidate_target(revision: str) -> None:
    require_candidate_revision(revision)
    target = db.session.execute(
        select(ReportStorageCandidate.endpoint_url, ReportStorageCandidate.bucket).where(
            ReportStorageCandidate.id == 1, ReportStorageCandidate.revision == revision,
        )
    ).one_or_none()
    if target is None or not _target_approved(target.endpoint_url, target.bucket):
        raise ValueError('Candidate target is not deployment-approved.')


def candidate_presentation() -> dict[str, object]:
    """Metadata only; deferred credential columns are never loaded for presentation."""
    row = db.session.get(ReportStorageCandidate, 1, populate_existing=True)
    if row is None:
        return {'revision': '', 'status': 'Not configured', 'region': 'us-east-1'}
    jobs = db.session.scalars(
        select(JobExecution).where(
            JobExecution.job_type == 'report_storage', JobExecution.operation == 'verify_backend',
            JobExecution.scope_type == 'report_storage_backend', JobExecution.scope_key == 's3-candidate',
        ).order_by(JobExecution.created_at.desc()).limit(20)
    ).all()
    job = next((j for j in jobs if (j.payload_json or {}).get('config_fingerprint') == row.revision), None)
    status = 'Verification required'
    if job is not None:
        evidence = (job.payload_json or {}).get('verification_evidence') or {}
        if job.status == 'succeeded' and evidence.get('verified') is True and evidence.get('candidate_revision') == row.revision:
            status = 'Verified candidate'
        else:
            status = {'queued': 'Queued', 'running': 'Verifying', 'retrying': 'Verifying'}.get(
                job.status, 'Verification not accepted'
            )
    target_approved = _target_approved(row.endpoint_url, row.bucket)
    if not target_approved:
        status = 'Target approval required'
    return {
        'revision': row.revision, 'status': status, 'target_approved': target_approved,
        'endpoint_url': row.endpoint_url,
        'bucket': row.bucket, 'region': row.region, 'prefix': row.prefix,
        'force_path_style': row.force_path_style,
    }


def build_candidate_backend(revision: str) -> S3ReportStorage:
    """Read one exact row including both encrypted columns in one statement."""
    require_candidate_target(revision)
    row = db.session.execute(
        select(ReportStorageCandidate).options(
            undefer(ReportStorageCandidate.access_key_id), undefer(ReportStorageCandidate.secret_access_key),
        ).where(ReportStorageCandidate.id == 1, ReportStorageCandidate.revision == revision)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None or not _target_approved(row.endpoint_url, row.bucket):
        raise ValueError('Candidate target changed or is unapproved.')
    pair = qualify_report_s3_credential_payload({
        'schema': SCHEMA, 'access_key_id': row.access_key_id, 'secret_access_key': row.secret_access_key,
    })
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Candidate credential is unqualified.')
    return S3ReportStorage(
        bucket=row.bucket, region=row.region, endpoint_url=row.endpoint_url,
        access_key_id=pair.access_key_id, secret_access_key=pair.secret_access_key,
        prefix=row.prefix, force_path_style=row.force_path_style,
        ca_bundle=current_app.config.get('REPORT_S3_CA_BUNDLE'),
        connect_timeout_seconds=int(current_app.config.get('REPORT_S3_CONNECT_TIMEOUT_SECONDS', 2) or 2),
        read_timeout_seconds=int(current_app.config.get('REPORT_S3_READ_TIMEOUT_SECONDS', 3) or 3),
        max_attempts=int(current_app.config.get('REPORT_S3_MAX_ATTEMPTS', 1) or 1),
    )
