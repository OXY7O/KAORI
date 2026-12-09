"""Reconnect one disconnected Report without changing the active storage selector."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from app.artifact_storage import database_cutover as cutover
from app.artifact_storage.artifact_binding import build_artifact_binding, require_exact_binding
from app.artifact_storage.committed_adapter import CommittedS3Storage, open_committed_s3
from app.artifact_storage.retained_readers import _key, _read_digest, _size
from app.artifact_storage.runtime_lock import development_report_storage, require_exclusive_runtime_lock
from app.artifact_storage.runtime_state import RuntimeSelection
from app.artifact_storage.s3 import S3TransportOptions
from app.artifact_storage.target_admission import require_new_target_trust
from app.artifact_storage.transport_policy import https_origin
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    qualify_report_s3_credential_payload,
)
from app.models.report import Report, ReportStorageCandidate
from app.models.storage_runtime import StorageRuntimeAuthority
from app.models.user import User
from app.platform_operations.notifications.service import stage_operational_activity
from app.reports.storage.legacy_reader import (
    _require_historical_scope,
    require_original_reader_reservation,
    retained_reader_digest,
)
from app.reports.storage.transactions import rollback_incomplete_storage_transaction

_FIELDS = ('endpoint_url', 'bucket', 'region', 'prefix', 'force_path_style')


def _evidence(report: Report) -> tuple[dict[str, Any], dict[str, Any], str, int, str]:
    evidence = report.storage_disconnect
    if (
        not isinstance(evidence, dict)
        or 'original_binding' not in evidence
        or evidence.get('schema_version') != 1
        or evidence.get('mode') != 'disconnect'
        or report.file_path is not None
        or report.storage_binding is not None
        or report.status not in {'ready', 'archived', 'failed'}
    ):
        raise ValueError('Disconnected report evidence is unqualified.')
    profile = evidence.get('original_destination')
    if (
        not isinstance(profile, dict)
        or set(profile) != set(_FIELDS)
        or type(profile.get('force_path_style')) is not bool
    ):
        raise ValueError('Original report destination is unqualified.')
    if (
        cutover.validate_candidate_profile(
            {
                **profile,
                'force_path_style': 'true' if profile['force_path_style'] else 'false',
            }
        )
        != profile
    ):
        raise ValueError('Original report destination is unqualified.')
    uri = evidence.get('original_uri')
    if not isinstance(uri, str) or not uri.startswith('s3:'):
        raise ValueError('Original report reference is unqualified.')
    key = _key(uri.removeprefix('s3:'), profile['prefix'])
    size = _size(evidence.get('original_size_bytes'))
    if report.file_size_bytes != size:
        raise ValueError('Original report size evidence changed.')
    fingerprint = hashlib.sha256(
        json.dumps(
            [report.id, report.status, evidence],
            sort_keys=True,
            separators=(',', ':'),
        ).encode()
    ).hexdigest()
    return evidence, profile, key, size, fingerprint


def presentation(report: Report) -> dict[str, Any]:
    if not development_report_storage() or report.storage_disconnect is None:
        return {}
    try:
        from app.artifact_storage.runtime_lock import runtime_status_selection

        selection = runtime_status_selection('report')
        if selection is None or selection.source != 'committed':
            return {}
        evidence, profile, _, _, fingerprint = _evidence(report)
    except (ValueError, TypeError, RuntimeError, OSError):
        return {}
    return {
        'scope': fingerprint,
        'bucket': profile['bucket'],
        'prefix': profile['prefix'],
        'endpoint_url': profile['endpoint_url'],
        'needs_credentials': evidence['original_binding'] is None,
    }


def _same_bucket(row: Any, profile: dict[str, Any]) -> bool:
    return row.bucket == profile['bucket'] and https_origin(row.endpoint_url, endpoint=True) == https_origin(
        profile['endpoint_url'],
        endpoint=True,
    )


def _original_trust(profile: dict[str, Any]) -> bytes | None:
    # ENV can supply trust only while its exact original destination is declared.
    try:
        legacy = cutover.legacy_report_destination()
    except (ValueError, KeyError):
        legacy = None
    if legacy == profile:
        return cutover._read_legacy_ca('report')
    return require_new_target_trust(profile['endpoint_url'])


def _locked_report(report_id: int) -> Report:
    report = db.session.get(Report, report_id, with_for_update=True, populate_existing=True)
    if report is None:
        raise ValueError('Disconnected report is unavailable.')
    return report


def stage_reconnect(
    report_id: int,
    scope: str,
    *,
    access_key: str,
    secret_key: str,
    selection: RuntimeSelection,
) -> str | None:
    """Persist a separate encrypted reader only for a previously unbound original."""
    if not development_report_storage() or selection.source != 'committed':
        raise ValueError('Committed development Report storage is required.')
    report = _locked_report(report_id)
    evidence, profile, _, _, fingerprint = _evidence(report)
    if fingerprint != scope:
        raise ValueError('Disconnected report changed.')
    if evidence['original_binding'] is not None:
        if access_key or secret_key:
            raise ValueError('Use the existing exact bound reader.')
        return None
    pair = qualify_report_s3_credential_payload(
        {
            'schema': SCHEMA,
            'access_key_id': access_key,
            'secret_access_key': secret_key,
        }
    )
    if pair.access_key_id.startswith('enc:v1:') or pair.secret_access_key.startswith('enc:v1:'):
        raise ValueError('Enter raw S3 credentials.')
    db.session.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key': 'kaori:storage-target-authority'})
    require_original_reader_reservation(profile)
    if selection.backend == 's3' and selection.revision:
        active = cutover.require_custodied_generation('report', selection.revision, secrets=True)
        active_pair = cutover._qualified_pair('report', active)
        if (
            _same_bucket(active, profile)
            or pair.access_key_id == active_pair[0]
            or pair.secret_access_key == active_pair[1]
        ):
            raise ValueError('Historical reader requires an independent credential and bucket.')
    latest = cutover.latest_candidate(ReportStorageCandidate, lock=True, include_retained=True)
    row = ReportStorageCandidate(
        id=latest.id + 1 if latest is not None else 1,
        revision=uuid4().hex,
        retained_read_only=True,
        **profile,
        access_key_id=pair.access_key_id,
        secret_access_key=pair.secret_access_key,
        updated_at=datetime.now(UTC),
    )
    _require_historical_scope(row)
    material = _original_trust(profile)
    if material is not None:
        cutover._validate_ca_material(material)
    row.approved_ca_bundle = material
    row.approved_target_digest = cutover._profile_digest(
        'report-retained-read-only-v1',
        row,
        cutover._trust_digest(material),
    )
    retained_reader_digest(row, require_verified=False)
    db.session.add(row)
    db.session.flush()
    return row.revision


def _qualify_new_reader(revision: str, profile: dict[str, Any], key: str, size: int) -> dict[str, Any]:
    row = cutover._row('report', revision, secrets=True)
    digest = retained_reader_digest(row, require_verified=False)
    if {name: getattr(row, name) for name in _FIELDS} != profile or row.verified_target_digest is not None:
        raise ValueError('Original reader revision differs.')
    require_original_reader_reservation(profile)
    if cutover._trust_digest(_original_trust(profile)) != cutover._trust_digest(row.approved_ca_bundle):
        raise ValueError('Original reader trust changed.')
    pair = cutover._qualified_pair('report', row)
    with TemporaryDirectory(prefix='kaori-report-reconnect-') as directory:
        root = Path(directory)
        ca = None
        if row.approved_ca_bundle is not None:
            ca_path = root / 'storage-ca.pem'
            with ca_path.open('xb') as stream:
                stream.write(row.approved_ca_bundle)
            ca_path.chmod(0o600)
            ca = str(ca_path)
        reader = CommittedS3Storage(
            domain='report',
            writable=False,
            **profile,
            access_key_id=pair[0],
            secret_access_key=pair[1],
            cache_dir=root / 'cache',
            transport=S3TransportOptions(
                ca_bundle=ca,
                explicit_tls_trust=True,
                strict_profile=True,
            ),
        )
        try:
            _read_digest(reader, key, size)
        finally:
            reader.client.close()
    if retained_reader_digest(row, require_verified=False) != digest:
        raise ValueError('Original reader evidence changed.')
    row.verified_target_digest = digest
    db.session.flush()
    return build_artifact_binding('report', 's3', revision=revision, object_keys=[key])


def apply_reconnect(job_id: int, task_id: str) -> dict[str, Any]:
    """Use canonical job identity and exact scope; commit reader and reference together."""
    from app.artifact_storage.runtime_lock import storage_runtime_lock
    from app.artifact_storage.runtime_state import require_committed_selection
    from app.reports.storage.recovery import require_recovery_job

    if not development_report_storage():
        raise ValueError('Development PostgreSQL Report recovery is required.')
    with storage_runtime_lock('report', exclusive=True):
        with rollback_incomplete_storage_transaction(db.session.rollback):
            require_exclusive_runtime_lock('report')
            job = require_recovery_job(job_id, task_id, lock=True)
            payload = dict(job.payload_json or {})
            payload.pop('_progress', None)
            if job.status != 'running' or set(payload) != {
                'reconnect_report_id',
                'reconnect_scope',
                'reader_revision',
                'epoch',
                'auth_generation',
            }:
                raise ValueError('Historical recovery request is unqualified.')
            report_id = payload['reconnect_report_id']
            actor_id = job.requested_by_user_id
            if type(report_id) is not int or actor_id is None or type(payload['epoch']) is not int:
                raise ValueError('Historical recovery request is unqualified.')
            actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
            if (
                actor is None
                or not actor.is_active
                or actor.is_external
                or actor.auth_session_version != payload['auth_generation']
                or not actor.has_permission('reports.manage_storage')
            ):
                raise ValueError('Historical recovery actor is unqualified.')
            authority = db.session.get(StorageRuntimeAuthority, 'report', with_for_update=True, populate_existing=True)
            if (
                authority is None
                or authority.active_source != 'committed'
                or authority.phase != 'idle'
                or authority.epoch != payload['epoch']
            ):
                raise ValueError('Active storage changed before historical recovery.')
            selection = require_committed_selection(
                'report',
                authority.active_backend,
                authority.active_revision,
                authority.epoch,
                authority.active_receipt,
            )
            report = _locked_report(report_id)
            evidence, profile, key, size, fingerprint = _evidence(report)
            if payload['reconnect_scope'] != fingerprint:
                raise ValueError('Disconnected report changed.')
            revision = payload['reader_revision']
            old_binding = evidence['original_binding']
            if old_binding is None:
                if not isinstance(revision, str):
                    raise ValueError('Original read-only reader is required.')
                # Serialize against peer candidate admission for the entire qualification.
                db.session.execute(
                    text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key': 'kaori:storage-target-authority'}
                )
                binding = _qualify_new_reader(revision, profile, key, size)
            else:
                if revision is not None or not isinstance(old_binding, dict):
                    raise ValueError('Original binding recovery is unqualified.')
                binding = require_exact_binding('report', 's3', old_binding, object_keys=[key])
                target = cutover.require_custodied_generation('report', binding['revision'], retained_reader=True)
                if {name: getattr(target, name) for name in _FIELDS} != profile:
                    raise ValueError('Original bound destination differs.')
                with TemporaryDirectory(prefix='kaori-bound-report-reconnect-') as directory:
                    with open_committed_s3(
                        'report',
                        binding['revision'],
                        cache_root=Path(directory),
                        expected_digest=binding['target_digest'],
                        retained_reader=True,
                    ) as reader:
                        _read_digest(reader, key, size)
            if _evidence(report)[4] != fingerprint:
                raise ValueError('Disconnected report changed during readback.')
            report.file_path = evidence['original_uri']
            report.storage_binding = binding
            report.storage_disconnect = None
            stage_operational_activity(
                user_id=actor_id,
                event_type='report_storage_transition',
                status='success',
                title='Historical Report Access Restored',
                message='Original object readback qualified. Active storage remains unchanged.',
                metadata={
                    'report_id': report_id,
                    'disconnect_evidence': evidence,
                    'restored_binding': binding,
                    'active_epoch': selection.epoch,
                    'verification': 'exact_key_size_readback',
                },
            )
            from app.platform_operations.jobs.service import mark_job_succeeded

            receipt = {'report_id': report_id, 'reader_revision': binding['revision'], 'outcome': 'reconnected'}
            # The locked running job and source record commit together through the canonical writer.
            mark_job_succeeded(
                task_id,
                result_type='report_storage_recovery',
                result_reference=binding['revision'],
                result_summary=receipt,
            )
            return receipt
