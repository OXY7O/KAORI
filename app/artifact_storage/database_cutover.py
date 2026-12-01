"""Shared exact-revision database S3 runtime qualification; no activation side effects."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from flask import current_app
from sqlalchemy import select, text
from sqlalchemy.orm import undefer

from app.config.storage_helpers import select_storage_credential_source
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    SCHEMA as ARCHIVE_SCHEMA,
    qualify_archive_s3_credential_payload,
)
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA as REPORT_SCHEMA,
    qualify_report_s3_credential_payload,
)
from app.models.archive import ArchiveStorageCandidate
from app.models.job import JobExecution
from app.models.report import ReportStorageCandidate

_MODELS = {'report': ReportStorageCandidate, 'archive': ArchiveStorageCandidate}
_REVISION = re.compile(r'[a-f0-9]{32}')


def latest_candidate(model: Any, *, lock: bool = False) -> Any:
    statement = select(model).order_by(model.id.desc()).limit(1).execution_options(populate_existing=True)
    if lock:
        statement = statement.with_for_update()
    return db.session.scalars(statement).first()


def _row(domain: str, revision: str, *, secrets: bool = False) -> Any:
    if not _REVISION.fullmatch(revision):
        raise ValueError('Unqualified storage revision.')
    model = _MODELS[domain]
    statement = select(model).where(model.revision == revision).execution_options(populate_existing=True)
    if secrets:
        statement = statement.options(undefer(model.access_key_id), undefer(model.secret_access_key))
    row = db.session.scalars(statement).one_or_none()
    if row is None:
        raise ValueError('Unqualified storage revision.')
    return row


def storage_trust_identity(domain: str) -> str:
    """Canonical bounded CA identity for qualification and readiness."""
    if os.getenv('AWS_CA_BUNDLE'):
        raise ValueError('Unexpected ambient AWS trust configuration.')
    ca_path = current_app.config.get(f'{domain.upper()}_S3_CA_BUNDLE')
    if not ca_path:
        return 'system'
    with Path(str(ca_path)).open('rb') as stream:
        content = stream.read(1024 * 1024 + 1)
    if not content or len(content) > 1024 * 1024:
        raise ValueError('Storage CA bundle is unqualified.')
    return hashlib.sha256(content).hexdigest()


def qualification_digest(domain: str, row: Any) -> str:
    """Bind proof to the exact existing target and CA, without credential access."""
    prefix = domain.upper()
    config = current_app.config
    endpoint = str(config.get(f'{prefix}_S3_ENDPOINT_URL') or '')
    bucket = str(config.get(f'{prefix}_S3_BUCKET') or '')
    region = str(config.get(f'{prefix}_S3_REGION') or 'us-east-1')
    key_prefix = str(config.get(f'{prefix}_S3_PREFIX') or '').strip().strip('/')
    style = config.get(f'{prefix}_S3_FORCE_PATH_STYLE', False)
    if type(style) is not bool or not endpoint.startswith('https://'):
        raise ValueError('Storage target is unqualified.')
    if (row.endpoint_url, row.bucket, row.region, row.prefix, row.force_path_style) != (
        endpoint, bucket, region, key_prefix, style,
    ):
        raise ValueError('Storage target differs from the deployment target.')
    if domain == 'archive':
        # All destination fields must be independently declared; no Report defaults.
        for suffix in ('ENDPOINT_URL', 'BUCKET', 'REGION', 'PREFIX', 'FORCE_PATH_STYLE'):
            if f'ARCHIVE_S3_{suffix}' not in os.environ:
                raise ValueError('Independent Archive target required.')
        raw_style = os.environ['ARCHIVE_S3_FORCE_PATH_STYLE'].strip().lower()
        if raw_style not in {'true', 'false'} or (
            os.environ['ARCHIVE_S3_ENDPOINT_URL'].strip(),
            os.environ['ARCHIVE_S3_BUCKET'].strip(),
            os.environ['ARCHIVE_S3_REGION'].strip(),
            os.environ['ARCHIVE_S3_PREFIX'].strip().strip('/'),
            raw_style == 'true',
        ) != (endpoint, bucket, region, key_prefix, style):
            raise ValueError('Independent Archive target differs.')
    # Both domains independently reject a shared destination.
    peer = 'ARCHIVE' if domain == 'report' else 'REPORT'
    if bucket == str(config.get(f'{peer}_S3_BUCKET') or '') and endpoint.rstrip('/') == str(
        config.get(f'{peer}_S3_ENDPOINT_URL') or ''
    ).rstrip('/'):
        raise ValueError('Archive and Report targets must be independent.')
    return _profile_digest(domain, row, storage_trust_identity(domain))


def _profile_digest(domain: str, row: Any, trust: str) -> str:
    return hashlib.sha256(json.dumps([
        domain, row.revision, row.endpoint_url, row.bucket, row.region, row.prefix,
        row.force_path_style, trust,
        *(['report-readback-v1'] if domain == 'report' else []),
    ], separators=(',', ':')).encode()).hexdigest()


def _legacy_destination_declared(domain: str) -> bool:
    prefix = domain.upper()
    # Nonempty deployment destination or explicit partial declarations must
    # continue to qualify through the legacy exact-target fence.
    return bool(
        current_app.config.get(f'{prefix}_S3_ENDPOINT_URL')
        or current_app.config.get(f'{prefix}_S3_BUCKET')
        or any(
            f'{prefix}_S3_{suffix}' in os.environ
            for suffix in ('ENDPOINT_URL', 'BUCKET', 'REGION', 'PREFIX', 'FORCE_PATH_STYLE')
        )
    )


def _require_independent_committed_target(domain: str, row: Any) -> None:
    peer = 'archive' if domain == 'report' else 'report'
    peer_prefix = peer.upper()
    config = current_app.config
    if (
        row.bucket == str(config.get(f'{peer_prefix}_S3_BUCKET') or '')
        and row.endpoint_url.rstrip('/') == str(config.get(f'{peer_prefix}_S3_ENDPOINT_URL') or '').rstrip('/')
    ):
        raise ValueError('Storage targets must be independent.')
    peer_model = _MODELS[peer]
    # Preserve separation even when the peer's deployment declarations are
    # absent. Previously admitted destinations remain protected for recovery.
    existing = db.session.execute(
        select(peer_model.endpoint_url, peer_model.bucket).where(
            peer_model.approved_target_digest.is_not(None),
            peer_model.bucket == row.bucket,
        )
    ).all()
    if any(endpoint.rstrip('/') == row.endpoint_url.rstrip('/') for endpoint, _ in existing):
        raise ValueError('Committed storage targets must be independent.')


def candidate_qualification_digest(domain: str, row: Any) -> str:
    """Qualify candidate-only I/O, without granting active runtime authority."""
    approved = row.approved_target_digest
    if approved is None:
        # Older generations remain eligible only through the original fence.
        digest = qualification_digest(domain, row)
        _require_independent_committed_target(domain, row)
        return digest
    if _legacy_destination_declared(domain):
        # An inconsistent or revoked deployment target cannot be bypassed by
        # the committed snapshot while legacy destination declarations remain.
        digest = qualification_digest(domain, row)
    else:
        digest = _profile_digest(domain, row, storage_trust_identity(domain))
    if approved != digest:
        raise ValueError('Committed storage target or trust differs.')
    _require_independent_committed_target(domain, row)
    return digest


def stage_candidate_target(domain: str, revision: str) -> bool:
    """Bind an exact legacy-approved target in the caller's audited transaction.

    No arbitrary endpoint authorization. This is a candidate-only authority,
    never an active backend selector or a credential read.
    """
    if not _REVISION.fullmatch(revision):
        raise ValueError('Unqualified storage revision.')
    # Serialize cross-domain approval on PostgreSQL, before taking row locks.
    if db.engine.dialect.name == 'postgresql':
        db.session.execute(
            text('SELECT pg_advisory_xact_lock(hashtext(:key))'),
            {'key': 'kaori:storage-target-authority'},
        )
    row = latest_candidate(_MODELS[domain], lock=True)
    if row is None or row.revision != revision:
        raise ValueError('Candidate revision changed.')
    if row.approved_target_digest is not None:
        candidate_qualification_digest(domain, row)
        return False
    digest = qualification_digest(domain, row)
    _require_independent_committed_target(domain, row)
    row.approved_target_digest = digest
    return True


def candidate_digest(domain: str, revision: str) -> str:
    return candidate_qualification_digest(domain, _row(domain, revision))


def commit_verified_generation(
    domain: str, revision: str, digest: str, job_execution_id: int | None, *, task_id: str,
    readback_verified: bool = False,
) -> dict[str, Any]:
    """Commit exact revision proof and canonical terminal success in one transaction.

    Lock the canonical job before staging evidence. The existing success writer
    owns the commit; a canceled, terminal or mismatched job cannot publish proof.
    """
    from app.platform_operations.jobs.service import mark_job_succeeded

    if job_execution_id is None or not task_id:
        raise ValueError('Storage verification job is unqualified.')
    job = db.session.get(JobExecution, job_execution_id, with_for_update=True, populate_existing=True)
    expected_scope = (
        ('report_storage', 'verify_backend', 'report_storage_backend', 's3-candidate')
        if domain == 'report'
        else ('data_lifecycle', 'verify_storage_candidate', 'archive_storage_candidate', 's3')
    )
    revision_key = 'config_fingerprint' if domain == 'report' else 'revision'
    if (
        job is None or job.status != 'running' or job.celery_task_id != task_id
        or (job.job_type, job.operation, job.scope_type, job.scope_key) != expected_scope
        or (job.payload_json or {}).get(revision_key) != revision
    ):
        raise ValueError('Storage verification job is unqualified.')
    if domain == 'report' and readback_verified is not True:
        raise ValueError('Report content readback is unqualified.')
    row = latest_candidate(_MODELS[domain], lock=True)
    if row is None or row.revision != revision or candidate_qualification_digest(domain, row) != digest:
        raise ValueError('Storage qualification target changed.')
    summary: dict[str, Any] = {'verified': True, 'candidate_revision': revision}
    if domain == 'report':
        summary['backend'] = 's3-candidate'
        summary['readback_verified'] = True
    else:
        summary['synthetic_only'] = True
    job.payload_json = {**(job.payload_json or {}), 'verification_evidence': summary}
    row.verified_target_digest = digest
    # No intermediate commit. The existing writer uses this same locked job
    # and session; cancellation must acquire the row lock before changing it.
    mark_job_succeeded(
        task_id, result_type=f'{domain}_storage_verification',
        result_reference=revision, result_summary=summary,
    )
    return summary


def _selected_row(domain: str, *, secrets: bool = False) -> Any:
    prefix = domain.upper()
    config = current_app.config
    if select_storage_credential_source(domain, config, os.environ) != 'database':
        raise ValueError('Database storage source or revision is unqualified.')
    # Existing active native contracts require coupled admission. No mixed
    # native/database deployment or implicit bypass of native authority.
    if any(os.getenv(f'KAORI_{name}_NATIVE_{mode}') == 'true'
           for name in ('REPORT', 'ARCHIVE') for mode in ('ACTIVE', 'CANDIDATE')):
        raise ValueError('Native storage cutover requires coordinated qualification.')
    other = 'ARCHIVE' if domain == 'report' else 'REPORT'
    other_source = select_storage_credential_source(other, config, os.environ)
    if other_source not in {'env', 'database'} or (
        config.get(f'{other}_S3_CREDENTIAL_SOURCE') == 'openbao'
        or os.getenv(f'{other}_S3_CREDENTIAL_SOURCE') == 'openbao'
    ):
        raise ValueError('Mixed or inconsistent peer storage source is not qualified.')
    # A legacy peer with an S3 target must have its own explicit pair.
    # Do not let Archive inherit Report material or SDK ambient identity.
    if other_source == 'env' and (
        config.get(f'{other}_STORAGE_BACKEND') == 's3' or config.get(f'{other}_S3_BUCKET')
    ):
        if not all(os.getenv(f'{other}_S3_{name}', '').strip() for name in ('ACCESS_KEY_ID', 'SECRET_ACCESS_KEY')):
            raise ValueError('Independent peer storage credentials are required.')
        if config.get('REPORT_S3_BUCKET') == config.get('ARCHIVE_S3_BUCKET'):
            raise ValueError('Storage targets must be independent.')
    for name in ('ACCESS_KEY_ID', 'SECRET_ACCESS_KEY'):
        key = f'{prefix}_S3_{name}'
        if config.get(key) or os.getenv(key):
            raise ValueError('Ambiguous storage credential source.')
    revision = str(config.get(f'{prefix}_S3_DATABASE_REVISION') or '')
    # Qualify non-secret metadata before loading the deferred encrypted pair.
    row = _row(domain, revision)
    if row.verified_target_digest != qualification_digest(domain, row):
        raise ValueError('Exact storage generation is not verified.')
    if secrets:
        row = _row(domain, revision, secrets=True)
        # Recheck the refreshed generation in case proof or trust changed
        # between metadata qualification and the exact-pair read.
        if row.verified_target_digest != qualification_digest(domain, row):
            raise ValueError('Exact storage generation is not verified.')
    return row


def generation_verified(domain: str, row: Any) -> bool:
    try:
        return row.verified_target_digest == candidate_qualification_digest(domain, row)
    except Exception:
        return False


def database_configuration_ready(domain: str) -> bool:
    try:
        _selected_row(domain)
        return True
    except Exception:
        return False


def resolve_database_pair(domain: str) -> tuple[str, str]:
    """Read one qualified encrypted pair; never fall back to ENV or SDK auth."""
    try:
        row = _selected_row(domain, secrets=True)
        schema, qualify = (
            (REPORT_SCHEMA, qualify_report_s3_credential_payload) if domain == 'report'
            else (ARCHIVE_SCHEMA, qualify_archive_s3_credential_payload)
        )
        pair = qualify({'schema': schema, 'access_key_id': row.access_key_id, 'secret_access_key': row.secret_access_key})
        if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
            raise ValueError('Invalid storage material.')
        return pair.access_key_id, pair.secret_access_key
    except Exception:
        raise RuntimeError('Database storage credential source is unavailable or unqualified.') from None
