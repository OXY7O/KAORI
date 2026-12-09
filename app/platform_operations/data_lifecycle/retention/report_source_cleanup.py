"""Bound Report source cleanup after a verified committed Archive copy.

Only the canonical generated-report archive lifecycle can invoke this path.
The current committed-runtime admission guard remains closed. An interrupted
source deletion leaves a durable pending receipt and protects the archive
from purge; explicit reconciliation is required rather than guessing.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from sqlalchemy import select

from app.artifact_storage.artifact_binding import require_exact_binding
from app.artifact_storage.base import ArtifactStorageBackend
from app.artifact_storage.committed_adapter import open_committed_s3
from app.artifact_storage.local_profile import CommittedLocalStorage, _roots_overlap, require_local_profile
from app.artifact_storage.runtime_lock import runtime_selection, storage_runtime_lock
from app.extensions.db import db
from app.models.archive import (
    ARCHIVE_STATUS_CLEANING,
    ARCHIVE_STATUS_CLEANUP_PARTIAL,
    ARCHIVE_STATUS_FAILED,
    ARCHIVE_STATUS_READY,
    ArchiveArtifact,
)
from app.models.lifecycle import DataLifecyclePolicy
from app.models.report import Report
from app.platform_operations.data_lifecycle.retention.lock import retention_lock
from app.platform_operations.data_lifecycle.retention.types import PartialCleanupError, RetentionPolicy
from app.platform_operations.notifications.service import stage_operational_activity

_MAX_RECORDS = 250
_PENDING = 'report_source_cleanup_pending'


def _deny() -> ValueError:
    return ValueError('Generated Report source cleanup evidence is unqualified.')


def _digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _records(path: Path, count: int) -> dict[int, dict[str, Any]]:
    if not 0 < count <= _MAX_RECORDS:
        raise _deny()
    records = {}
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        for line in stream:
            item = json.loads(line)
            if not isinstance(item, dict) or item.get('domain') != 'generated_report':
                raise _deny()
            source = item.get('source')
            if not isinstance(source, dict) or source.get('model') != 'reports':
                raise _deny()
            record_id = source.get('record_id')
            if type(record_id) is not int or record_id in records or len(records) >= _MAX_RECORDS:
                raise _deny()
            records[record_id] = item
    if len(records) != count:
        raise _deny()
    return records


def _supplements(artifact: ArchiveArtifact, records: dict[int, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    items = (artifact.metadata_json or {}).get('supplemental_artifacts', [])
    if not isinstance(items, list):
        raise _deny()
    result = {}
    for item in items:
        if not isinstance(item, dict):
            raise _deny()
        record_id = item.get('record_id')
        if type(record_id) is not int or record_id not in records or record_id in result:
            raise _deny()
        report = records[record_id].get('report')
        metadata = item.get('metadata')
        if (
            not isinstance(report, dict)
            or not isinstance(metadata, dict)
            or metadata.get('original-uri') != report.get('file_path')
            or type(item.get('size_bytes')) is not int
            or item['size_bytes'] != report.get('file_size_bytes')
        ):
            raise _deny()
        result[record_id] = item
    return result


def _locked_archive(archive_id: str, policy: RetentionPolicy, *, recovery: bool = False) -> ArchiveArtifact:
    if any(runtime_selection(domain).source != 'committed' for domain in ('report', 'archive')):
        raise _deny()
    stored = db.session.scalars(
        select(DataLifecyclePolicy)
        .where(
            DataLifecyclePolicy.domain == 'generated_report',
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if (
        stored is None
        or not stored.enabled
        or stored.operation_mode != 'archive_and_cleanup'
        or stored.hot_retention_days != policy.retention_days
    ):
        raise _deny()
    row = db.session.scalars(
        select(ArchiveArtifact)
        .where(
            ArchiveArtifact.id == archive_id,
            ArchiveArtifact.domain == 'generated_report',
            ArchiveArtifact.source_model == 'reports',
            ArchiveArtifact.status.in_(
                [ARCHIVE_STATUS_CLEANING, ARCHIVE_STATUS_CLEANUP_PARTIAL, ARCHIVE_STATUS_FAILED]
                if recovery
                else [ARCHIVE_STATUS_CLEANING]
            ),
            ArchiveArtifact.operation_mode == 'archive_and_cleanup',
            ArchiveArtifact.purged_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None or row.verified_at is None or row.storage_binding is None:
        raise _deny()
    return row


def _locked_report(domain: Any, record_id: int, policy: RetentionPolicy) -> Report:
    report = db.session.scalars(
        select(Report)
        .where(
            Report.id == record_id,
            domain._eligible_filter(policy, now=datetime.now(UTC)),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if report is None:
        raise _deny()
    return report


def _require_snapshot(domain: Any, report: Report, snapshot: dict[str, Any]) -> None:
    if domain._serialize(report) != snapshot:
        raise _deny()


def _require_unique_report_key(report: Report, key: str) -> None:
    rows = db.session.scalars(
        select(Report)
        .where(
            Report.id != report.id,
            Report.file_path.is_not(None),
        )
        .order_by(Report.id)
        .limit(_MAX_RECORDS + 1)
        .execution_options(populate_existing=True)
    ).all()
    if len(rows) > _MAX_RECORDS:
        raise _deny()
    for row in rows:
        if row.file_path and row.file_path.partition(':')[2] == key:
            raise _deny()
        if row.storage_binding is not None:
            keys = row.storage_binding.get('object_keys') if isinstance(row.storage_binding, dict) else None
            if not isinstance(keys, list) or key in keys:
                raise _deny()


@contextmanager
def _source(report: Report, cache: Path) -> Iterator[tuple[ArtifactStorageBackend, str]]:
    from app.reports.storage.service import parse_report_storage_uri

    backend_name, key = parse_report_storage_uri(report.file_path or '')
    if report.file_path != f'{backend_name}:{key}':
        raise _deny()
    identity = require_exact_binding('report', backend_name, report.storage_binding, object_keys=[key])
    _require_unique_report_key(report, key)
    if backend_name == 'local':
        profile = require_local_profile('report')
        peer = require_local_profile('archive')
        root, peer_root = Path(profile.root_dir), Path(peer.root_dir)
        if _roots_overlap(root, peer_root):
            raise _deny()
        if (profile.revision, profile.verified_digest) != (identity['revision'], identity['target_digest']):
            raise _deny()
        yield CommittedLocalStorage(root), key
    else:
        with open_committed_s3(
            'report',
            identity['revision'],
            expected_digest=identity['target_digest'],
            cache_root=cache,
            writable=True,
        ) as backend:
            yield backend, key


def _verify_source(backend: ArtifactStorageBackend, key: str, item: dict[str, Any]) -> None:
    if (
        backend.stat(key).size_bytes != item['size_bytes']
        or _digest(backend.build_download_path(key)) != item['checksum_sha256']
    ):
        raise _deny()


def _receipt(artifact: ArchiveArtifact, report: Report, item: dict[str, Any]) -> dict[str, Any]:
    return {
        'schema_version': 1,
        'record_id': report.id,
        'source_binding': deepcopy(report.storage_binding),
        'source_uri': report.file_path,
        'archive_binding': deepcopy(artifact.storage_binding),
        'archive_manifest_checksum': artifact.manifest_checksum_sha256,
        'copy_key': item['object_key'],
        'copy_checksum': item['checksum_sha256'],
    }


def _verified_archive_snapshot(
    artifact: ArchiveArtifact, root: Path
) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    from app.platform_operations.data_lifecycle.retention.archive_reader import (
        _open_archive_reader,
        _verify_stored_file,
    )

    archive_id = artifact.id
    data_key = artifact.data_object_key
    data_size = artifact.size_bytes
    data_checksum = artifact.checksum_sha256
    manifest_key = artifact.manifest_object_key
    manifest_size = artifact.manifest_size_bytes
    manifest_checksum = artifact.manifest_checksum_sha256

    if (
        data_key is None
        or data_size is None
        or data_checksum is None
        or manifest_key is None
        or manifest_size is None
        or manifest_checksum is None
    ):
        raise _deny()

    with _open_archive_reader(artifact, cache_root=root / 'archive') as archive_reader:
        data_path = _verify_stored_file(
            backend=archive_reader,
            object_key=data_key,
            expected_size=data_size,
            expected_checksum=data_checksum,
        )
        manifest_path = _verify_stored_file(
            backend=archive_reader,
            object_key=manifest_key,
            expected_size=manifest_size,
            expected_checksum=manifest_checksum,
        )
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        if (
            not isinstance(manifest, dict)
            or manifest.get('archive_id') != archive_id
            or manifest.get('domain') != 'generated_report'
            or manifest.get('cleanup_requested') is not True
            or manifest.get('supplemental_artifacts')
            != (artifact.metadata_json or {}).get('supplemental_artifacts', [])
        ):
            raise _deny()
        records = _records(data_path, artifact.record_count)
        copies = _supplements(artifact, records)
        for item in copies.values():
            _verify_stored_file(
                backend=archive_reader,
                object_key=item['object_key'],
                expected_size=item['size_bytes'],
                expected_checksum=item['checksum_sha256'],
            )
    return records, copies


def _advance_cleanup_count(artifact: ArchiveArtifact) -> int:
    count = artifact.cleanup_deleted_count
    if type(count) is not int or not 0 <= count < artifact.record_count:
        raise _deny()
    artifact.cleanup_deleted_count = count + 1
    return count + 1


def cleanup_committed_reports(archive_id: str, domain: Any, policy: RetentionPolicy) -> int:
    """Reverify the exact archive, then remove matching source records one by one."""
    deleted = 0
    try:
        artifact = _locked_archive(archive_id, policy)
        if (artifact.metadata_json or {}).get(_PENDING) is not None:
            raise _deny()
        with TemporaryDirectory(prefix='kaori-report-source-cleanup-') as directory:
            root = Path(directory)
            records, copies = _verified_archive_snapshot(artifact, root)
            archive_identity = (
                deepcopy(artifact.storage_binding),
                artifact.checksum_sha256,
                artifact.manifest_checksum_sha256,
            )
            for record_id, snapshot in records.items():
                artifact = _locked_archive(archive_id, policy)
                if (
                    artifact.storage_binding,
                    artifact.checksum_sha256,
                    artifact.manifest_checksum_sha256,
                ) != archive_identity or (artifact.metadata_json or {}).get(_PENDING) is not None:
                    raise _deny()
                report = _locked_report(domain, record_id, policy)
                _require_snapshot(domain, report, snapshot)
                if not report.file_path:
                    if report.storage_binding is not None or record_id in copies or report.status != 'failed':
                        raise _deny()
                    _advance_cleanup_count(artifact)
                    db.session.delete(report)
                    db.session.commit()
                    deleted += 1
                    continue
                item = copies.get(record_id)
                if item is None or report.storage_binding is None:
                    raise _deny()
                with _source(report, root / 'report') as (backend, key):
                    _verify_source(backend, key, item)
                receipt = _receipt(artifact, report, item)
                artifact.metadata_json = {**(artifact.metadata_json or {}), _PENDING: receipt}
                db.session.commit()
                artifact = _locked_archive(archive_id, policy)
                report = _locked_report(domain, record_id, policy)
                _require_snapshot(domain, report, snapshot)
                if (
                    (artifact.metadata_json or {}).get(_PENDING) != receipt
                    or _receipt(artifact, report, item) != receipt
                    or (artifact.storage_binding, artifact.checksum_sha256, artifact.manifest_checksum_sha256)
                    != archive_identity
                ):
                    raise _deny()
                with _source(report, root / 'report') as (backend, key):
                    _verify_source(backend, key, item)
                    backend.delete(key)
                    if backend.exists(key):
                        raise RuntimeError('Report source object absence could not be confirmed.')
                metadata = dict(artifact.metadata_json or {})
                metadata.pop(_PENDING)
                artifact.metadata_json = metadata
                _advance_cleanup_count(artifact)
                db.session.delete(report)
                db.session.commit()
                deleted += 1
        return deleted
    except Exception as exc:
        db.session.rollback()
        raise PartialCleanupError(
            'Generated Report cleanup stopped; verified archive and any pending source receipt are retained.',
            deleted,
        ) from exc


def reconcile_pending_report_source(
    archive_id: str,
    domain: Any,
    policy: RetentionPolicy,
    *,
    actor_id: int,
) -> dict[str, Any]:
    """Explicitly finish only the single durable pending deletion.

    A missing source is acceptable solely after exact receipt, archive copy
    and registry verification. No other archived records are retried. The
    caller must establish fresh authorization; this is not a public route.
    """
    if domain.name != 'generated_report' or db.session.new or db.session.dirty or db.session.deleted:
        raise _deny()
    with storage_runtime_lock('report'), retention_lock('generated_report'), storage_runtime_lock('archive'):
        committed = False
        try:
            artifact = _locked_archive(archive_id, policy, recovery=True)
            receipt = deepcopy((artifact.metadata_json or {}).get(_PENDING))
            if not isinstance(receipt, dict) or type(receipt.get('record_id')) is not int:
                raise _deny()
            record_id = receipt['record_id']
            with TemporaryDirectory(prefix='kaori-source-cleanup-recovery-') as directory:
                root = Path(directory)
                records, copies = _verified_archive_snapshot(artifact, root)
                snapshot, item = records.get(record_id), copies.get(record_id)
                if snapshot is None or item is None:
                    raise _deny()
                report = _locked_report(domain, record_id, policy)
                _require_snapshot(domain, report, snapshot)
                if not report.file_path or _receipt(artifact, report, item) != receipt:
                    raise _deny()
                if (artifact.metadata_json or {}).get(_PENDING) != receipt:
                    raise _deny()
                # Validate count before touching the source.
                count = artifact.cleanup_deleted_count
                if type(count) is not int or not 0 <= count < artifact.record_count:
                    raise _deny()
                with _source(report, root / 'report') as (backend, key):
                    source_existed = backend.exists(key)
                    if source_existed:
                        _verify_source(backend, key, item)
                        backend.delete(key)
                    if backend.exists(key):
                        raise RuntimeError('Report source object absence could not be confirmed.')
                metadata = dict(artifact.metadata_json or {})
                metadata.pop(_PENDING)
                artifact.metadata_json = metadata
                deleted = _advance_cleanup_count(artifact)
                artifact.cleanup_completed_at = datetime.now(UTC)
                artifact.completed_at = artifact.cleanup_completed_at
                artifact.status = (
                    ARCHIVE_STATUS_READY if deleted == artifact.record_count else ARCHIVE_STATUS_CLEANUP_PARTIAL
                )
                artifact.error_message = (
                    None
                    if artifact.status == ARCHIVE_STATUS_READY
                    else 'Pending Report source reconciled; remaining cleanup requires review.'
                )
                db.session.delete(report)
                result = {
                    'archive_id': archive_id,
                    'record_id': record_id,
                    'cleanup_deleted_count': deleted,
                    'status': artifact.status,
                    'source_was_present': source_existed,
                }
                stage_operational_activity(
                    user_id=actor_id,
                    event_type='report_source_cleanup_reconciled',
                    status='success',
                    title='Pending Report Source Reconciled',
                    message='Verified archive copy and exact durable intent; source absence confirmed.',
                    metadata=result,
                )
                db.session.commit()
                committed = True
                return result
        finally:
            if not committed:
                # Preserve the durable pending receipt before releasing the
                # fences. Rollback cannot undo or retry a source deletion.
                db.session.rollback()
