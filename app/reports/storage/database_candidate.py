"""Inactive Report S3 configuration using existing encrypted persistence (#5532)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.artifact_storage.candidate_profile import validate_candidate_profile as _profile
from app.artifact_storage.database_cutover import (
    candidate_digest,
    candidate_qualification_digest,
    generation_verified,
    latest_candidate,
    materialize_candidate_ca,
)
from app.artifact_storage.legacy_adoption import legacy_adoption_presentation
from app.artifact_storage.s3 import S3TransportOptions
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
    pair = qualify_report_s3_credential_payload(
        {
            'schema': SCHEMA,
            'access_key_id': values['access_key_id'],
            'secret_access_key': values['secret_access_key'],
        }
    )
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Enter raw S3 credentials.')
    previous = latest_candidate(ReportStorageCandidate, lock=True)
    expected = values['revision']
    if expected != (previous.revision if previous else ''):
        raise ValueError('Candidate changed; reload before replacing.')
    # Append an immutable generation. Concurrent saves collide on the next
    # primary key and roll back; the selected revision is never overwritten.
    highest = latest_candidate(ReportStorageCandidate, lock=True, include_retained=True)
    row = ReportStorageCandidate(id=highest.id + 1 if highest is not None else 1)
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
    current = db.session.scalar(
        select(ReportStorageCandidate.revision)
        .where(
            ReportStorageCandidate.retained_read_only.is_(False),
        )
        .order_by(ReportStorageCandidate.id.desc())
        .limit(1)
    )
    if current != revision:
        raise ValueError('Candidate revision changed.')


def require_candidate_target(revision: str) -> None:
    require_candidate_revision(revision)
    candidate_digest('report', revision)


def candidate_presentation() -> dict[str, object]:
    """Metadata only; deferred credential columns are never loaded for presentation."""
    from app.artifact_storage.runtime_lock import (
        development_report_storage,
        runtime_status_selection,
        storage_configuration_available,
    )

    selection = runtime_status_selection('report')
    selected_revision = ''
    if selection is not None and selection.source != 'legacy':
        if selection.source == 'committed' and selection.backend == 's3':
            selected_revision = selection.revision or ''
    elif (
        not storage_configuration_available()
        and not development_report_storage()
        and current_app.config.get('REPORT_S3_CREDENTIAL_SOURCE') == 'database'
    ):
        selected_revision = str(current_app.config.get('REPORT_S3_DATABASE_REVISION') or '')
    row = latest_candidate(ReportStorageCandidate)
    if row is None:
        defaults = {} if storage_configuration_available() else legacy_adoption_presentation('report')
        return {
            'revision': '',
            'selected_revision': selected_revision,
            'status': 'Not configured',
            'region': 'us-east-1',
            **defaults,
        }
    jobs = db.session.scalars(
        select(JobExecution)
        .where(
            JobExecution.job_type == 'report_storage',
            JobExecution.operation == 'verify_backend',
            JobExecution.scope_type == 'report_storage_backend',
            JobExecution.scope_key == 's3-candidate',
        )
        .order_by(JobExecution.created_at.desc())
        .limit(20)
    ).all()
    job = next((j for j in jobs if (j.payload_json or {}).get('config_fingerprint') == row.revision), None)
    status = 'Verified candidate' if generation_verified('report', row) else 'Verification required'
    if job is not None:
        evidence = (job.payload_json or {}).get('verification_evidence') or {}
        if (
            job.status == 'succeeded'
            and evidence.get('verified') is True
            and evidence.get('candidate_revision') == row.revision
            and generation_verified('report', row)
        ):
            status = 'Verified candidate'
        else:
            status = {'queued': 'Queued', 'running': 'Verifying', 'retrying': 'Verifying'}.get(
                job.status, 'Verification not accepted'
            )
    try:
        candidate_qualification_digest('report', row)
        target_approved = True
    except (ValueError, OSError):
        target_approved = False
    if not target_approved:
        status = 'Target approval required'
    return {
        'selected_revision': selected_revision,
        'revision': row.revision,
        'status': status,
        'target_approved': target_approved,
        'endpoint_url': row.endpoint_url,
        'bucket': row.bucket,
        'region': row.region,
        'prefix': row.prefix,
        'force_path_style': row.force_path_style,
        'trust_mode': ('custom' if row.approved_ca_bundle is not None else 'system') if target_approved else '',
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
        not isinstance(total, int)
        or isinstance(total, bool)
        or not isinstance(local, int)
        or isinstance(local, bool)
        or not isinstance(s3, int)
        or isinstance(s3, bool)
        or min(total, local, s3) < 0
        or local + s3 > total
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


def build_candidate_backend(revision: str, *, ca_directory: Path) -> S3ReportStorage:
    """Read one exact row including both encrypted columns in one statement."""
    require_candidate_target(revision)
    row = db.session.execute(
        select(ReportStorageCandidate)
        .options(
            undefer(ReportStorageCandidate.access_key_id),
            undefer(ReportStorageCandidate.secret_access_key),
        )
        .where(ReportStorageCandidate.revision == revision)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise ValueError('Candidate target changed or is unapproved.')
    candidate_qualification_digest('report', row)
    pair = qualify_report_s3_credential_payload(
        {
            'schema': SCHEMA,
            'access_key_id': row.access_key_id,
            'secret_access_key': row.secret_access_key,
        }
    )
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Candidate credential is unqualified.')
    return S3ReportStorage(
        bucket=row.bucket,
        region=row.region,
        endpoint_url=row.endpoint_url,
        access_key_id=pair.access_key_id,
        secret_access_key=pair.secret_access_key,
        prefix=row.prefix,
        force_path_style=row.force_path_style,
        transport=S3TransportOptions(
            ca_bundle=materialize_candidate_ca('report', row, ca_directory),
            explicit_tls_trust=True,
            strict_profile=True,
            connect_timeout_seconds=int(current_app.config.get('REPORT_S3_CONNECT_TIMEOUT_SECONDS', 2) or 2),
            read_timeout_seconds=int(current_app.config.get('REPORT_S3_READ_TIMEOUT_SECONDS', 3) or 3),
            max_attempts=int(current_app.config.get('REPORT_S3_MAX_ATTEMPTS', 1) or 1),
        ),
    )
