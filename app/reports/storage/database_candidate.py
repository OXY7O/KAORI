"""Inactive Report S3 configuration using existing encrypted persistence (#5532)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import uuid4

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.artifact_storage.candidate_profile import validate_candidate_profile as _profile
from app.artifact_storage.database_cutover import candidate_digest, generation_verified, latest_candidate, qualification_digest
from app.artifact_storage.legacy_adoption import legacy_adoption_presentation
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    qualify_report_s3_credential_payload,
)
from app.models.job import JobExecution
from app.models.report import ReportStorageCandidate
from app.reports.storage.s3 import S3ReportStorage

_REVISION = re.compile(r'[a-f0-9]{32}')


def save_candidate(values: Mapping[str, str]) -> str:
    """Stage a complete replacement pair; caller owns transaction and audit."""
    profile = _profile(values)
    pair = qualify_report_s3_credential_payload({
        'schema': SCHEMA, 'access_key_id': values['access_key_id'],
        'secret_access_key': values['secret_access_key'],
    })
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Enter raw S3 credentials.')
    previous = latest_candidate(ReportStorageCandidate, lock=True)
    expected = values['revision']
    if expected != (previous.revision if previous else ''):
        raise ValueError('Candidate changed; reload before replacing.')
    # Append an immutable generation. Concurrent saves collide on the next
    # primary key and roll back; the selected revision is never overwritten.
    row = ReportStorageCandidate(id=previous.id + 1 if previous is not None else 1)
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
    current = db.session.scalar(select(ReportStorageCandidate.revision).order_by(ReportStorageCandidate.id.desc()).limit(1))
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
            ReportStorageCandidate.revision == revision,
        )
    ).one_or_none()
    if target is None or not _target_approved(target.endpoint_url, target.bucket):
        raise ValueError('Candidate target is not deployment-approved.')
    candidate_digest('report', revision)


def candidate_presentation() -> dict[str, object]:
    """Metadata only; deferred credential columns are never loaded for presentation."""
    row = latest_candidate(ReportStorageCandidate)
    if row is None:
        return {'revision': '', 'status': 'Not configured', 'region': 'us-east-1',
                **legacy_adoption_presentation('report')}
    jobs = db.session.scalars(
        select(JobExecution).where(
            JobExecution.job_type == 'report_storage', JobExecution.operation == 'verify_backend',
            JobExecution.scope_type == 'report_storage_backend', JobExecution.scope_key == 's3-candidate',
        ).order_by(JobExecution.created_at.desc()).limit(20)
    ).all()
    job = next((j for j in jobs if (j.payload_json or {}).get('config_fingerprint') == row.revision), None)
    status = 'Verified candidate' if generation_verified('report', row) else 'Verification required'
    if job is not None:
        evidence = (job.payload_json or {}).get('verification_evidence') or {}
        if (
            job.status == 'succeeded' and evidence.get('verified') is True
            and evidence.get('candidate_revision') == row.revision and generation_verified('report', row)
        ):
            status = 'Verified candidate'
        else:
            status = {'queued': 'Queued', 'running': 'Verifying', 'retrying': 'Verifying'}.get(
                job.status, 'Verification not accepted'
            )
    target_approved = _target_approved(row.endpoint_url, row.bucket)
    if target_approved:
        try:
            qualification_digest('report', row)
        except Exception:
            target_approved = False
    if not target_approved:
        status = 'Target approval required'
    return {
        'selected_revision': current_app.config.get('REPORT_S3_DATABASE_REVISION', '') if current_app.config.get('REPORT_S3_CREDENTIAL_SOURCE') == 'database' else '',
        'revision': row.revision, 'status': status, 'target_approved': target_approved,
        'endpoint_url': row.endpoint_url,
        'bucket': row.bucket, 'region': row.region, 'prefix': row.prefix,
        'force_path_style': row.force_path_style,
    }


def initial_activation_posture(active_backend: object, artifact_summary: object) -> dict[str, object]:
    """Classify retained references without inferring their S3 destination.

    This is a necessary metadata preflight, never activation authorization.
    Missing, inconsistent or non-Local state must remain unqualified.
    """
    if not isinstance(artifact_summary, Mapping):
        return {'state': 'unknown'}
    total = artifact_summary.get('reports_with_files')
    local = artifact_summary.get('local_reports')
    s3 = artifact_summary.get('s3_reports')
    if (
        not isinstance(total, int) or isinstance(total, bool)
        or not isinstance(local, int) or isinstance(local, bool)
        or not isinstance(s3, int) or isinstance(s3, bool)
        or min(total, local, s3) < 0 or local + s3 > total
    ):
        return {'state': 'unknown'}
    unknown = total - local - s3
    if s3 or unknown:
        state = 'historical_review_required'
    elif active_backend != 'local':
        state = 'transition_review_required'
    else:
        state = 'local_estate_only'
    return {
        'state': state,
        'local_reports': local,
        's3_reports': s3,
        'unclassified_reports': unknown,
    }


def build_candidate_backend(revision: str) -> S3ReportStorage:
    """Read one exact row including both encrypted columns in one statement."""
    require_candidate_target(revision)
    row = db.session.execute(
        select(ReportStorageCandidate).options(
            undefer(ReportStorageCandidate.access_key_id), undefer(ReportStorageCandidate.secret_access_key),
        ).where(ReportStorageCandidate.revision == revision)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None or not _target_approved(row.endpoint_url, row.bucket):
        raise ValueError('Candidate target changed or is unapproved.')
    qualification_digest('report', row)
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
