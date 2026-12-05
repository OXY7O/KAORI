"""Shared exact-revision database S3 runtime qualification; no activation side effects."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from flask import current_app
from sqlalchemy import or_, select, text
from sqlalchemy.orm import undefer

from app.artifact_storage.candidate_profile import validate_candidate_profile
from app.artifact_storage.report_operations import require_report_operations
from app.artifact_storage.target_admission import StorageOutboundPolicyAbsent, require_new_target_trust
from app.artifact_storage.transport_policy import https_origin
from app.config.storage_helpers import select_storage_credential_source
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    SCHEMA as ARCHIVE_SCHEMA,
)
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    qualify_archive_s3_credential_payload,
)
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA as REPORT_SCHEMA,
)
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    qualify_report_s3_credential_payload,
)
from app.models.archive import ArchiveStorageCandidate
from app.models.job import JobExecution
from app.models.report import ReportStorageCandidate
from app.security.public_ca import MAX_PUBLIC_CA_BYTES, validate_public_ca

_MODELS = {'report': ReportStorageCandidate, 'archive': ArchiveStorageCandidate}
_REVISION = re.compile(r'[a-f0-9]{32}')


def latest_candidate(model: Any, *, lock: bool = False, include_retained: bool = False) -> Any:
    statement = select(model)
    if model is ReportStorageCandidate and not include_retained:
        statement = statement.where(ReportStorageCandidate.retained_read_only.is_(False))
    statement = statement.order_by(model.id.desc()).limit(1).execution_options(populate_existing=True)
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


_MAX_CA_BYTES = MAX_PUBLIC_CA_BYTES


def _read_legacy_ca(domain: str) -> bytes | None:
    ambient = os.getenv('AWS_CA_BUNDLE')
    development_report = bool(ambient and _development_report_target_admission(domain))
    if ambient and not development_report:
        raise ValueError('Unexpected ambient AWS trust configuration.')
    ca_path = current_app.config.get(f'{domain.upper()}_S3_CA_BUNDLE')
    if development_report:
        # Adopt the existing DEV trust only for the declared legacy destination.
        # Explicit domain trust takes precedence, just as in the legacy SDK.
        legacy_report_destination()
        ca_path = ca_path or ambient
    if not ca_path:
        return None
    path = Path(str(ca_path))
    if development_report and not path.is_absolute():
        raise ValueError('Storage CA bundle is unqualified.')
    with path.open('rb') as stream:
        content = stream.read(_MAX_CA_BYTES + 1)
    if not content or len(content) > _MAX_CA_BYTES:
        raise ValueError('Storage CA bundle is unqualified.')
    if development_report:
        _validate_ca_material(content)
    return content


def _trust_digest(content: bytes | None) -> str:
    return 'system' if content is None else hashlib.sha256(content).hexdigest()


def storage_trust_identity(domain: str) -> str:
    """Canonical legacy trust identity for active deployment qualification."""
    return _trust_digest(_read_legacy_ca(domain))


def _validate_ca_material(content: bytes) -> None:
    validate_public_ca(content, label='Storage CA bundle')


def _require_legacy_destination(domain: str, row: Any) -> None:
    """Preserve the exact legacy destination fence without reading trust."""
    prefix = domain.upper()
    config = current_app.config
    endpoint = str(config.get(f'{prefix}_S3_ENDPOINT_URL') or '')
    bucket = str(config.get(f'{prefix}_S3_BUCKET') or '')
    region = str(config.get(f'{prefix}_S3_REGION') or 'us-east-1')
    key_prefix = str(config.get(f'{prefix}_S3_PREFIX') or '').strip().strip('/')
    style = config.get(f'{prefix}_S3_FORCE_PATH_STYLE', False)
    if type(style) is not bool or not endpoint.startswith('https://'):
        raise ValueError('Storage target is unqualified.')
    if row.endpoint_url != endpoint:
        raise ValueError('Storage endpoint differs from the deployment target.')
    if row.bucket != bucket:
        raise ValueError('Storage bucket differs from the deployment target.')
    if row.region != region:
        raise ValueError('Storage region differs from the deployment target.')
    if row.prefix != key_prefix:
        raise ValueError('Storage prefix differs from the deployment target.')
    if row.force_path_style != style:
        raise ValueError('Storage addressing style differs from the deployment target.')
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


def qualification_digest(domain: str, row: Any) -> str:
    """Bind active runtime proof to the exact deployment target and trust."""
    if getattr(row, 'retained_read_only', False):
        raise ValueError('Historical read-only generation cannot grant writer authority.')
    _require_legacy_destination(domain, row)
    return _profile_digest(domain, row, storage_trust_identity(domain))


def _profile_digest(domain: str, row: Any, trust: str) -> str:
    return hashlib.sha256(
        json.dumps(
            [
                domain,
                row.revision,
                row.endpoint_url,
                row.bucket,
                row.region,
                row.prefix,
                row.force_path_style,
                trust,
                *(['report-readback-v1'] if domain == 'report' else []),
            ],
            separators=(',', ':'),
        ).encode()
    ).hexdigest()


def _has_committed_runtime_authority(domain: str) -> bool:
    """Only an exact durable active receipt can retire the legacy target fence."""
    from app.artifact_storage.runtime_state import require_committed_selection
    from app.models.storage_runtime import StorageRuntimeAuthority

    if domain not in _MODELS:
        raise ValueError('Unsupported storage domain.')
    if 'sqlalchemy' not in current_app.extensions or db.engine.dialect.name == 'sqlite':
        return False
    if db.engine.dialect.name != 'postgresql':
        raise ValueError('Storage runtime authority requires PostgreSQL.')
    row = db.session.get(StorageRuntimeAuthority, domain, populate_existing=True)
    if row is None:
        raise ValueError('Storage runtime authority is missing.')
    if row.active_source == 'legacy':
        if row.active_backend is not None or row.active_revision is not None or row.active_receipt is not None:
            raise ValueError('Legacy storage authority is inconsistent.')
        return False
    phase_delta = {'idle': 0, 'draining': 1, 'failed': 2}.get(row.phase)
    if row.active_source != 'committed' or phase_delta is None:
        raise ValueError('Storage runtime authority is unqualified.')
    require_committed_selection(
        domain,
        row.active_backend,
        row.active_revision,
        row.epoch - phase_delta,
        row.active_receipt,
    )
    return True


def _legacy_destination_declared(domain: str) -> bool:
    prefix = domain.upper()
    if _has_committed_runtime_authority(domain):
        return False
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


def _development_report_target_admission(domain: str) -> bool:
    from app.artifact_storage.runtime_lock import development_report_storage

    return domain == 'report' and development_report_storage()


def _development_archive_target_admission(domain: str) -> bool:
    from app.artifact_storage.runtime_lock import development_report_storage

    # Same PostgreSQL DEV runtime boundary; Archive does not inherit Report trust.
    return domain == 'archive' and development_report_storage()


def legacy_report_destination() -> dict[str, Any]:
    """Exact existing destination metadata, never credentials or selection."""
    config = current_app.config
    style = config.get('REPORT_S3_FORCE_PATH_STYLE')
    if type(style) is not bool:
        raise ValueError('Legacy Report storage destination is unqualified.')
    return validate_candidate_profile(
        {
            'endpoint_url': str(config.get('REPORT_S3_ENDPOINT_URL') or ''),
            'bucket': str(config.get('REPORT_S3_BUCKET') or ''),
            'region': str(config.get('REPORT_S3_REGION') or 'us-east-1'),
            'prefix': str(config.get('REPORT_S3_PREFIX') or ''),
            'force_path_style': 'true' if style else 'false',
        }
    )


def matches_legacy_report_destination(row: Any) -> bool:
    try:
        profile = legacy_report_destination()
    except (ValueError, KeyError):
        return False
    return all(getattr(row, field) == value for field, value in profile.items())


def _development_report_target_trust(row: Any) -> bytes | None:
    """Reuse only a deployment-declared exact path-style HTTPS origin.

    A new bucket may be selected on that origin. Other endpoints or
    virtual-hosted changes require the independent outbound authority.
    """
    try:
        profile = legacy_report_destination()
    except (ValueError, KeyError):
        profile = {}
    if matches_legacy_report_destination(row):
        _require_legacy_destination('report', row)
        return _read_legacy_ca('report')
    if (
        profile
        and profile['force_path_style'] is True
        and row.force_path_style is True
        and https_origin(str(profile['endpoint_url']), endpoint=True) == https_origin(row.endpoint_url, endpoint=True)
    ):
        return _read_legacy_ca('report')
    return require_new_target_trust(row.endpoint_url)


def _require_independent_committed_target(domain: str, row: Any) -> None:
    peer = 'archive' if domain == 'report' else 'report'
    peer_prefix = peer.upper()
    config = current_app.config
    if (
        not _has_committed_runtime_authority(peer)
        and row.bucket == str(config.get(f'{peer_prefix}_S3_BUCKET') or '')
        and row.endpoint_url.rstrip('/') == str(config.get(f'{peer_prefix}_S3_ENDPOINT_URL') or '').rstrip('/')
    ):
        raise ValueError('Storage targets must be independent.')
    if _development_report_target_admission(domain):
        reserved = db.session.execute(
            select(ReportStorageCandidate.endpoint_url).where(
                ReportStorageCandidate.retained_read_only.is_(True),
                ReportStorageCandidate.bucket == row.bucket,
                ReportStorageCandidate.approved_target_digest.is_not(None),
                ReportStorageCandidate.verified_target_digest.is_not(None),
            )
        ).all()
        if any(
            https_origin(endpoint, endpoint=True) == https_origin(row.endpoint_url, endpoint=True)
            for (endpoint,) in reserved
        ):
            raise ValueError('Historical Report bucket is reserved for read-only access.')
    peer_model = _MODELS[peer]
    # Preserve admitted writer and verified reader reservations. A staged
    # historical reader has no binding authority and must not permanently
    # reserve a destination after a failed or undelivered recovery job.
    statement = select(peer_model.endpoint_url, peer_model.bucket).where(
        peer_model.approved_target_digest.is_not(None),
        peer_model.bucket == row.bucket,
    )
    if peer == 'report':
        statement = statement.where(
            or_(
                ReportStorageCandidate.retained_read_only.is_(False),
                ReportStorageCandidate.verified_target_digest.is_not(None),
            )
        )
    existing = db.session.execute(statement).all()
    if any(endpoint.rstrip('/') == row.endpoint_url.rstrip('/') for endpoint, _ in existing):
        raise ValueError('Committed storage targets must be independent.')


def _candidate_ca_material(domain: str, row: Any) -> bytes | None:
    from app.artifact_storage.runtime_lock import storage_configuration_available

    stored = row.approved_ca_bundle
    if storage_configuration_available() and row.approved_target_digest is not None:
        if stored is not None:
            _validate_ca_material(stored)
        return stored
    if _has_committed_runtime_authority(domain) or (
        (_development_report_target_admission(domain) or _development_archive_target_admission(domain))
        and row.approved_target_digest is not None
    ):
        # DEV candidates use explicit custodied SDK trust, never the ambient path.
        if os.getenv('AWS_CA_BUNDLE') and not (
            _development_report_target_admission(domain) or _development_archive_target_admission(domain)
        ):
            raise ValueError('Unexpected ambient AWS trust configuration.')
        if row.approved_target_digest is None:
            raise ValueError('Committed runtime requires independently admitted candidate trust.')
        if stored is not None:
            _validate_ca_material(stored)
        return stored
    legacy = _read_legacy_ca(domain)
    if stored is None:
        return legacy
    if row.approved_target_digest is None:
        raise ValueError('Unbound storage trust material.')
    _validate_ca_material(stored)
    if legacy is not None and legacy != stored:
        raise ValueError('Committed storage trust differs from deployment trust.')
    return stored


def _qualify_candidate_with_trust(domain: str, row: Any, material: bytes | None) -> str:
    if getattr(row, 'retained_read_only', False):
        raise ValueError('Historical read-only generation cannot grant writer authority.')
    approved = row.approved_target_digest
    if approved is None and _has_committed_runtime_authority(domain):
        raise ValueError('Committed runtime requires an admitted candidate.')
    from app.artifact_storage.runtime_lock import storage_configuration_available

    if not (storage_configuration_available() and approved is not None) and (
        approved is None or (_legacy_destination_declared(domain) and not _development_report_target_admission(domain))
    ):
        # Outside the DEV Report candidate path, legacy declarations remain
        # fenced until an exact active receipt proves committed migration.
        _require_legacy_destination(domain, row)
    digest = _profile_digest(domain, row, _trust_digest(material))
    if approved is not None and approved != digest:
        raise ValueError('Committed storage target or trust differs.')
    _require_independent_committed_target(domain, row)
    return digest


def candidate_qualification_digest(domain: str, row: Any) -> str:
    """Qualify candidate-only I/O, without granting active runtime authority."""
    return _qualify_candidate_with_trust(domain, row, _candidate_ca_material(domain, row))


def materialize_candidate_ca(domain: str, row: Any, directory: Path) -> str | None:
    """Materialize the exact qualified CA in a caller-owned private temp directory."""
    material = _candidate_ca_material(domain, row)
    _qualify_candidate_with_trust(domain, row, material)
    if material is None:
        return None
    _validate_ca_material(material)
    path = directory / 'storage-ca.pem'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(material)
    return str(path)


class NoPriorStorageTarget(ValueError):
    """No previous verified identical target; independent origin admission is required."""


def _prior_custodied_target(domain: str, row: Any) -> bytes | None:
    """Inherit trust only from a previously verified identical destination.

    A new credential revision cannot approve a new endpoint/bucket/prefix,
    addressing style or trust. No arbitrary endpoint approval or latest-row
    credential fallback is permitted.
    """
    model = _MODELS[domain]
    previous = db.session.scalars(
        select(model)
        .where(
            model.id < row.id,
            model.endpoint_url == row.endpoint_url,
            model.bucket == row.bucket,
            model.region == row.region,
            model.prefix == row.prefix,
            model.force_path_style == row.force_path_style,
            model.approved_target_digest.is_not(None),
            model.verified_target_digest == model.approved_target_digest,
            *([ReportStorageCandidate.retained_read_only.is_(False)] if domain == 'report' else []),
        )
        .order_by(model.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    ).first()
    if previous is None:
        raise NoPriorStorageTarget('No verified identical storage destination is available for rotation.')
    custodied_generation_digest(domain, previous)
    return previous.approved_ca_bundle


def _prior_verified_origin_trust(domain: str, row: Any) -> bytes | None:
    """Reuse a qualified HTTPS path-style origin, not another domain's destination.

    A different bucket at the same verified path-style origin introduces no
    additional network origin. Do not load credentials or use ENV. Virtual
    hosting, retained readers, unverified rows and conflicting trust do not
    grant this authority. Each new target still requires its own verification.
    """
    if row.force_path_style is not True:
        raise NoPriorStorageTarget('No verified path-style origin is available.')
    endpoint = row.endpoint_url.rstrip('/')
    origin = https_origin(row.endpoint_url, endpoint=True)
    materials: list[bytes | None] = []
    for previous_domain, model in _MODELS.items():
        statement = select(model).where(
            model.endpoint_url.in_((endpoint, endpoint + '/')),
            model.force_path_style.is_(True),
            model.approved_target_digest.is_not(None),
            model.verified_target_digest == model.approved_target_digest,
        )
        if previous_domain == 'report':
            statement = statement.where(ReportStorageCandidate.retained_read_only.is_(False))
        if previous_domain == domain:
            statement = statement.where(model.id < row.id)
        previous = db.session.scalars(statement.order_by(model.id.desc()).limit(1)).first()
        if previous is None:
            continue
        if https_origin(previous.endpoint_url, endpoint=True) != origin:
            raise ValueError('Storage endpoint differs from the verified origin.')
        custodied_generation_digest(previous_domain, previous)
        materials.append(previous.approved_ca_bundle)
    if not materials:
        raise NoPriorStorageTarget('No verified storage origin is available.')
    if any(material != materials[0] for material in materials[1:]):
        raise ValueError('Verified storage origin has conflicting TLS trust.')
    return materials[0]


def _new_configuration_target_trust(domain: str, row: Any) -> bytes | None:
    """Prefer independent policy; reuse existing origin only when no policy mount exists."""
    try:
        return require_new_target_trust(row.endpoint_url)
    except StorageOutboundPolicyAbsent as exc:
        try:
            return _prior_verified_origin_trust(domain, row)
        except NoPriorStorageTarget:
            raise exc from None


def _require_expected_tls_trust(material: bytes | None, mode: str | None) -> None:
    """An operator's expectation cannot grant trust or relax endpoint admission."""
    if mode is None:
        return
    if mode not in {'system', 'custom'}:
        raise ValueError('Choose a valid storage TLS trust mode.')
    if (material is None) != (mode == 'system'):
        raise ValueError('Storage TLS trust mode differs from approved endpoint trust.')


def _require_uploaded_ca(
    material: bytes | None,
    mode: str | None,
    uploaded_ca: bytes | None,
    *,
    required: bool,
) -> None:
    """Check operator-supplied public material against independently admitted trust."""
    if uploaded_ca is None:
        if required and mode == 'custom':
            raise ValueError('Upload the approved CA certificate for this destination.')
        return
    if mode != 'custom':
        raise ValueError('Custom CA file is only allowed with Custom CA Trust.')
    _validate_ca_material(uploaded_ca)
    if material is None or uploaded_ca != material:
        raise ValueError('Uploaded CA certificate differs from approved endpoint trust.')


def stage_candidate_target(
    domain: str,
    revision: str,
    *,
    trust_mode: str | None = None,
    uploaded_ca: bytes | None = None,
    require_custom_ca_file: bool = False,
) -> bool:
    """Bind an exact legacy-approved target and trust in the audited transaction.

    Legacy exact target, previously verified identical destination, or independent
    deployment-owned outbound origin/trust admission.
    This is a candidate-only authority,
    never an active backend selector or a credential read.
    """
    if not _REVISION.fullmatch(revision):
        raise ValueError('Unqualified storage revision.')
    if db.engine.dialect.name == 'postgresql':
        db.session.execute(
            text('SELECT pg_advisory_xact_lock(hashtext(:key))'),
            {'key': 'kaori:storage-target-authority'},
        )
    row = latest_candidate(_MODELS[domain], lock=True)
    if row is None or row.revision != revision or getattr(row, 'retained_read_only', False):
        raise ValueError('Candidate revision changed.')
    if row.approved_target_digest is not None:
        material = _candidate_ca_material(domain, row)
        _qualify_candidate_with_trust(domain, row, material)
        _require_expected_tls_trust(material, trust_mode)
        _require_uploaded_ca(material, trust_mode, uploaded_ca, required=False)
        if row.approved_ca_bundle is None and material is not None:
            # Backfill an older exact approval while its original CA is
            # available; a changed or missing CA cannot qualify this path.
            _validate_ca_material(material)
            row.approved_ca_bundle = material
            return True
        return False
    from app.artifact_storage.runtime_lock import storage_configuration_available

    reused_prior = False
    if storage_configuration_available() and trust_mode is not None:
        # Explicit UI configuration uses an independently admitted origin or
        # existing verified path-style origin proof. Never borrow ENV or peer credentials.
        try:
            material = _prior_custodied_target(domain, row)
            reused_prior = True
        except NoPriorStorageTarget:
            material = _new_configuration_target_trust(domain, row)
    elif _legacy_destination_declared(domain):
        if _development_report_target_admission(domain):
            material = _development_report_target_trust(row)
        elif _development_archive_target_admission(domain) and trust_mode is not None:
            # Preserve exact legacy Archive target; only independent origin authority
            # can admit its CA. Never borrow the Report or ambient SDK CA path.
            _require_legacy_destination(domain, row)
            material = require_new_target_trust(row.endpoint_url)
        else:
            _require_legacy_destination(domain, row)
            material = _read_legacy_ca(domain)
    else:
        try:
            material = _prior_custodied_target(domain, row)
            reused_prior = True
        except NoPriorStorageTarget:
            material = require_new_target_trust(row.endpoint_url)
    if material is not None:
        _validate_ca_material(material)
    _require_expected_tls_trust(material, trust_mode)
    _require_uploaded_ca(material, trust_mode, uploaded_ca, required=require_custom_ca_file and not reused_prior)
    _require_independent_committed_target(domain, row)
    row.approved_target_digest = _profile_digest(domain, row, _trust_digest(material))
    row.approved_ca_bundle = material
    return True


def candidate_digest(domain: str, revision: str) -> str:
    return candidate_qualification_digest(domain, _row(domain, revision))


def commit_verified_generation(
    domain: str,
    revision: str,
    digest: str,
    job_execution_id: int | None,
    *,
    task_id: str,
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
        job is None
        or job.status != 'running'
        or job.celery_task_id != task_id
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
        task_id,
        result_type=f'{domain}_storage_verification',
        result_reference=revision,
        result_summary=summary,
    )
    return summary


def _selected_row(domain: str, *, secrets: bool = False) -> Any:
    prefix = domain.upper()
    config = current_app.config
    if select_storage_credential_source(domain, config, os.environ) != 'database':
        raise ValueError('Database storage source or revision is unqualified.')
    # Existing active native contracts require coupled admission. No mixed
    # native/database deployment or implicit bypass of native authority.
    if any(
        os.getenv(f'KAORI_{name}_NATIVE_{mode}') == 'true'
        for name in ('REPORT', 'ARCHIVE')
        for mode in ('ACTIVE', 'CANDIDATE')
    ):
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
    if other_source == 'env' and (config.get(f'{other}_STORAGE_BACKEND') == 's3' or config.get(f'{other}_S3_BUCKET')):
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
        return _qualified_pair(domain, row)
    except Exception:
        raise RuntimeError('Database storage credential source is unavailable or unqualified.') from None


def _qualified_pair(domain: str, row: Any) -> tuple[str, str]:
    if domain not in _MODELS:
        raise ValueError('Unsupported storage domain.')
    schema, qualify = (
        (REPORT_SCHEMA, qualify_report_s3_credential_payload)
        if domain == 'report'
        else (ARCHIVE_SCHEMA, qualify_archive_s3_credential_payload)
    )
    pair = qualify({'schema': schema, 'access_key_id': row.access_key_id, 'secret_access_key': row.secret_access_key})
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Invalid storage material.')
    return pair.access_key_id, pair.secret_access_key


def require_verified_committed_generation(domain: str, revision: str, *, secrets: bool = False) -> Any:
    """Exact immutable candidate proof for retained-reader qualification only.

    Never select latest, grant runtime authority, or load credentials before
    checking both committed target approval and worker verification.
    """
    if domain not in _MODELS:
        raise ValueError('Unsupported storage domain.')
    row = _row(domain, revision)
    digest = candidate_qualification_digest(domain, row)
    if row.approved_target_digest != digest or row.verified_target_digest != digest:
        raise ValueError('Committed storage generation is not verified.')
    if secrets:
        row = _row(domain, revision, secrets=True)
        if (
            row.approved_target_digest != digest
            or row.verified_target_digest != digest
            or candidate_qualification_digest(domain, row) != digest
        ):
            raise ValueError('Committed storage generation changed.')
    return row


def custodied_generation_digest(domain: str, row: Any) -> str:
    """Qualify stored target and TLS material without legacy own-domain selectors.

    This proves a generation, not that the generation is authorized for
    current writes or for a particular historical artifact.
    """
    if getattr(row, 'retained_read_only', False):
        raise ValueError('Historical read-only generation cannot grant writer authority.')
    if domain not in _MODELS or not _REVISION.fullmatch(row.revision):
        raise ValueError('Unqualified storage generation.')
    from app.artifact_storage.runtime_lock import storage_configuration_available

    if os.getenv('AWS_CA_BUNDLE') and not storage_configuration_available():
        raise ValueError('Unexpected ambient AWS trust configuration.')
    profile = {
        'endpoint_url': row.endpoint_url,
        'bucket': row.bucket,
        'region': row.region,
        'prefix': row.prefix,
        'force_path_style': row.force_path_style,
    }
    if (
        type(row.force_path_style) is not bool
        or validate_candidate_profile(
            {
                **profile,
                'force_path_style': 'true' if row.force_path_style else 'false',
            }
        )
        != profile
    ):
        raise ValueError('Unqualified committed storage profile.')
    material = row.approved_ca_bundle
    if material is not None:
        _validate_ca_material(material)
    digest = _profile_digest(domain, row, _trust_digest(material))
    if row.approved_target_digest != digest or row.verified_target_digest != digest:
        raise ValueError('Committed storage generation or CA custody is unqualified.')
    _require_independent_committed_target(domain, row)
    return digest


def require_custodied_generation(
    domain: str,
    revision: str,
    *,
    secrets: bool = False,
    retained_reader: bool = False,
) -> Any:
    """Resolve an exact independently custodied generation, never the latest."""
    if domain not in _MODELS:
        raise ValueError('Unsupported storage domain.')
    row = _row(domain, revision)
    digest = _reader_or_writer_digest(domain, row, retained_reader=retained_reader)
    if secrets:
        row = _row(domain, revision, secrets=True)
        if _reader_or_writer_digest(domain, row, retained_reader=retained_reader) != digest:
            raise ValueError('Committed storage generation changed.')
    return row


def materialize_custodied_ca(
    domain: str,
    row: Any,
    directory: Path,
    *,
    retained_reader: bool = False,
) -> str | None:
    """Materialize stored public CA only; never use a legacy file fallback."""
    _reader_or_writer_digest(domain, row, retained_reader=retained_reader)
    material = row.approved_ca_bundle
    if material is None:
        return None
    path = directory / 'storage-ca.pem'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(material)
    return str(path)


def _reader_or_writer_digest(domain: str, row: Any, *, retained_reader: bool) -> str:
    if retained_reader and domain == 'report' and getattr(row, 'retained_read_only', False):
        return require_report_operations().retained_reader_digest(row, require_verified=True)
    return custodied_generation_digest(domain, row)
