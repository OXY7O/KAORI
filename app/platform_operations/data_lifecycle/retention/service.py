from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp
from typing import Any, cast

from flask import current_app
from sqlalchemy import or_

from app.artifact_storage.artifact_binding import open_bound_reader
from app.artifact_storage.base import ArtifactStorageBackend
from app.artifact_storage.runtime_lock import runtime_selection, storage_operation, storage_runtime_lock
from app.artifact_storage.runtime_writer import CommittedWriter, open_committed_writer
from app.artifact_storage.service import (
    build_artifact_storage,
    build_artifact_storage_for_backend,
    build_storage_locator,
    resolve_app_path,
)
from app.extensions.db import db
from app.models.archive import (
    ARCHIVE_STATUS_ARCHIVING,
    ARCHIVE_STATUS_CLEANING,
    ARCHIVE_STATUS_CLEANUP_PARTIAL,
    ARCHIVE_STATUS_EXPIRED,
    ARCHIVE_STATUS_FAILED,
    ARCHIVE_STATUS_PENDING,
    ARCHIVE_STATUS_PURGE_FAILED,
    ARCHIVE_STATUS_READY,
    ARCHIVE_STATUS_VERIFYING,
    ArchiveArtifact,
)
from app.models.user import User
from app.platform_operations.data_lifecycle.retention import archive_support
from app.platform_operations.data_lifecycle.retention.archive_support import (
    _build_archive_file_stem,
    _estimate_archive_size,
    _isoformat,
    _iter_archive_record_ids,
    _normalize_trigger_type,
    _serialize_policy,
    _sha256_file,
    _write_jsonl_gzip,
)
from app.platform_operations.data_lifecycle.retention.domains import get_archive_domain
from app.platform_operations.data_lifecycle.retention.lock import retention_lock
from app.platform_operations.data_lifecycle.retention.policy_service import get_policy
from app.platform_operations.data_lifecycle.retention.types import (
    ArchiveBoundary,
    ArchiveHistoryFilters,
    ArchiveSupplement,
    PartialCleanupError,
    RetentionPolicy,
)

logger = logging.getLogger(__name__)


class ArchiveVerificationError(RuntimeError):
    pass


def preview_retention(domain_name: str) -> dict[str, Any]:
    domain = get_archive_domain(domain_name)
    policy = domain.build_policy()
    boundary = domain.inspect_boundary(policy)

    return {
        'domain': domain.name,
        'source_model': domain.source_model,
        'policy': policy,
        'boundary': boundary,
        'estimated_uncompressed_bytes': _estimate_archive_size(domain, boundary, policy),
    }


def _require_audit_event_manual_admission(
    *,
    trigger_type: str,
    triggered_by_user_id: int | None,
) -> None:
    """Recheck the persisted policy and caller identity at execution time.

    A queued job is not authorization: its requester may have lost privileges,
    and direct CLI/task/service calls must not bypass source governance.
    This interim contract allows only explicitly authorized manual archives.
    """
    if trigger_type != 'manual' or triggered_by_user_id is None:
        raise PermissionError('AuditEvent archival requires an authorized manual requester.')

    stored = get_policy('audit_event')
    if stored is None or not stored.enabled or stored.operation_mode != 'archive_only' or stored.schedule_enabled:
        raise PermissionError('AuditEvent requires a persisted, enabled, unscheduled Archive Only policy.')

    requester = db.session.get(User, triggered_by_user_id, populate_existing=True)
    if (
        requester is None
        or not requester.is_active
        or not requester.is_super_admin
        or requester.auth_source != 'database'
    ):
        raise PermissionError('AuditEvent requester must remain an active Local Database Super Admin.')


@storage_operation('archive')
def run_retention_archive(
    *,
    domain_name: str,
    trigger_type: str,
    cleanup: bool,
    triggered_by_user_id: int | None = None,
    celery_task_id: str | None = None,
) -> dict[str, Any]:
    domain = get_archive_domain(domain_name)
    policy = domain.build_policy()
    # Do not begin an archive job that would later attempt an unsafe cleanup.
    # This opt-in capability defaults to True for existing admitted domains.
    if cleanup and not getattr(domain, 'cleanup_supported', True):
        raise RuntimeError(f'Hot cleanup is not admitted for {domain.name}; use archive-only.')
    # Queue admission is not sufficient: CLI and direct task calls share the
    # engine. Never infer authorization from an adapter's fallback defaults.
    stored_policy = get_policy(domain.name)
    if stored_policy is None:
        raise RuntimeError(f'A persisted retention policy is required for {domain.name}.')
    if not stored_policy.enabled or not policy.enabled:
        raise RuntimeError(f'Retention is disabled for {domain.name}.')

    if domain.name == 'audit_event':
        _require_audit_event_manual_admission(
            trigger_type=trigger_type,
            triggered_by_user_id=triggered_by_user_id,
        )
    if domain.name == 'notification_delivery':
        # Durable identity, historical outcomes and archival authority are
        # pending #2868/#2869/#2870: no unattended or destructive lifecycle.
        if (
            trigger_type not in {'manual', 'cli'}
            or stored_policy.schedule_enabled
            or stored_policy.operation_mode != 'archive_only'
        ):
            raise RuntimeError('Notification Delivery permits manual Archive Only, without scheduling.')

    # Generated-report archival reads and may delete Report artifacts. Hold
    # both storage domains through the archive registry and cleanup commits.
    report_scope = storage_runtime_lock('report') if domain.name == 'generated_report' else nullcontext()
    with report_scope, retention_lock(domain.name):
        boundary = domain.inspect_boundary(policy)
        if boundary.record_count <= 0 or boundary.maximum_record_id is None:
            return {
                'status': 'no_data',
                'domain': domain.name,
                'record_count': 0,
                'cleanup_requested': cleanup,
                'message': 'No records matched the retention boundary.',
            }

        artifact = ArchiveArtifact()
        artifact.domain = domain.name
        artifact.source_model = domain.source_model
        artifact.trigger_type = _normalize_trigger_type(trigger_type)
        artifact.operation_mode = 'archive_and_cleanup' if cleanup else 'archive_only'
        artifact.status = ARCHIVE_STATUS_PENDING
        artifact.schema_version = domain.schema_version
        artifact.archive_format = 'jsonl'
        artifact.compression = 'gzip'
        artifact.cutoff_at = boundary.cutoff_at
        artifact.range_start = boundary.range_start
        artifact.range_end = boundary.range_end
        artifact.boundary_record_id = boundary.maximum_record_id
        artifact.record_count = boundary.record_count
        artifact.triggered_by_user_id = triggered_by_user_id
        artifact.celery_task_id = celery_task_id
        artifact.metadata_json = {
            'policy': _serialize_policy(policy),
            'selection_as_of': _isoformat(boundary.selected_at),
            'protected_record_count': boundary.protected_record_count,
            'protected_cutoff_at': _isoformat(boundary.protected_cutoff_at),
        }
        db.session.add(artifact)
        db.session.commit()

        return _execute_archive(
            artifact_id=artifact.id,
            domain=domain,
            policy=policy,
            boundary=boundary,
            cleanup=cleanup,
        )


@storage_operation('archive')
def verify_archive_artifact(archive_id: str) -> dict[str, Any]:
    artifact = db.session.get(ArchiveArtifact, archive_id)
    if artifact is None:
        raise LookupError('Archive record was not found.')
    if not artifact.is_verifiable:
        raise ArchiveVerificationError('Archive status or integrity metadata does not permit verification.')

    try:
        if not artifact.storage_backend or not artifact.data_object_key or not artifact.manifest_object_key:
            raise ArchiveVerificationError('Archive storage metadata is incomplete.')
        if not artifact.checksum_sha256 or artifact.size_bytes is None:
            raise ArchiveVerificationError('Archive checksum metadata is incomplete.')

        with _open_archive_reader(artifact) as backend:
            _verify_stored_file(
                backend=backend,
                object_key=artifact.data_object_key,
                expected_size=artifact.size_bytes,
                expected_checksum=artifact.checksum_sha256,
            )
            if artifact.manifest_size_bytes is None or not artifact.manifest_checksum_sha256:
                raise ArchiveVerificationError('Archive manifest checksum metadata is incomplete.')
            _verify_stored_file(
                backend=backend,
                object_key=artifact.manifest_object_key,
                expected_size=artifact.manifest_size_bytes,
                expected_checksum=artifact.manifest_checksum_sha256,
            )
            _verify_supplemental_artifacts(backend=backend, artifact=artifact)
    except Exception:
        # A previously downloadable archive must no longer appear verified if
        # its current stored evidence cannot be read and checksum-validated.
        db.session.rollback()
        failed_artifact = db.session.get(ArchiveArtifact, archive_id)
        if failed_artifact is not None:
            failed_artifact.status = ARCHIVE_STATUS_FAILED
            failed_artifact.verified_at = None
            failed_artifact.error_message = (
                'Archive integrity re-verification failed; download is blocked until verification succeeds.'
            )
            db.session.commit()
        raise

    artifact.verified_at = datetime.now(UTC)
    if artifact.status == ARCHIVE_STATUS_FAILED:
        if artifact.operation_mode == 'archive_and_cleanup' and artifact.cleanup_deleted_count < artifact.record_count:
            artifact.status = ARCHIVE_STATUS_CLEANUP_PARTIAL
            artifact.error_message = (
                'Archive integrity verified, but hot cleanup is incomplete; no cleanup was retried.'
            )
        else:
            artifact.status = ARCHIVE_STATUS_READY
            artifact.error_message = None
    elif artifact.status == ARCHIVE_STATUS_READY:
        artifact.error_message = None
    # A pre-existing cleanup_partial remains partial even after successful
    # verification; verification does not authorize a cleanup retry.
    db.session.commit()

    return {
        'archive_id': artifact.id,
        'status': 'verified',
        'checksum_sha256': artifact.checksum_sha256,
        'size_bytes': artifact.size_bytes,
    }


@storage_operation('archive')
def get_archive_download_path(
    archive_id: str,
    *,
    kind: str = 'data',
) -> tuple[ArchiveArtifact, Path]:
    artifact = db.session.get(ArchiveArtifact, archive_id, populate_existing=True)
    if artifact is None:
        raise LookupError('Archive record was not found.')
    if artifact.domain == 'audit_event':
        raise PermissionError('AuditEvent archive bundle export is not admitted pending source authorization.')
    if not artifact.is_downloadable:
        raise RuntimeError('Archive is not ready for download.')
    if not artifact.storage_backend:
        raise RuntimeError('Archive storage backend is missing.')

    normalized_kind = kind.strip().lower()
    if normalized_kind == 'manifest':
        object_key = artifact.manifest_object_key
    else:
        normalized_kind = 'data'
        object_key = artifact.data_object_key

    if not object_key:
        raise RuntimeError(f'Archive {normalized_kind} object key is missing.')

    with _open_archive_reader(artifact) as backend:
        if artifact.storage_binding is None:
            return artifact, backend.build_download_path(object_key)
        size, checksum = (
            (artifact.manifest_size_bytes, artifact.manifest_checksum_sha256)
            if normalized_kind == 'manifest'
            else (artifact.size_bytes, artifact.checksum_sha256)
        )
        if size is None or not checksum:
            raise ArchiveVerificationError('Archive checksum metadata is incomplete.')
        return artifact, _verify_stored_file(
            backend=backend,
            object_key=object_key,
            expected_size=size,
            expected_checksum=checksum,
        )


@contextmanager
def _open_archive_reader(
    artifact: ArchiveArtifact,
    *,
    cache_root: Path | None = None,
) -> Iterator[ArtifactStorageBackend]:
    if not artifact.storage_backend:
        raise ArchiveVerificationError('Archive storage backend is missing.')
    if artifact.storage_binding is None:
        if runtime_selection('archive').source != 'legacy':
            raise ArchiveVerificationError('Committed Archive requires an exact retained binding.')
        yield build_artifact_storage_for_backend(
            'archive',
            artifact.storage_backend,
            locator=archive_support.artifact_storage_locator(artifact),
        )
        return
    metadata = artifact.metadata_json or {}
    supplements = metadata.get('supplemental_artifacts', [])
    if not isinstance(supplements, list) or any(not isinstance(item, dict) for item in supplements):
        raise ArchiveVerificationError('Archive supplemental metadata is incomplete.')
    keys = [artifact.data_object_key, artifact.manifest_object_key, *(item.get('object_key') for item in supplements)]
    if any(not isinstance(key, str) or not key for key in keys):
        raise ArchiveVerificationError('Archive bound object metadata is incomplete.')
    backend_name = artifact.storage_backend
    if (
        artifact.data_uri != f'{backend_name}:{artifact.data_object_key}'
        or artifact.manifest_uri != f'{backend_name}:{artifact.manifest_object_key}'
        or any(
            item.get('storage_backend') != backend_name or item.get('uri') != f'{backend_name}:{item.get("object_key")}'
            for item in supplements
        )
    ):
        raise ArchiveVerificationError('Archive bound URI metadata differs.')
    with open_bound_reader(
        'archive',
        backend_name,
        artifact.storage_binding,
        object_keys=cast(list[str], keys),
        cache_root=cache_root
        if cache_root is not None
        else Path(current_app.instance_path) / 'committed-artifact-cache',
    ) as reader:
        yield reader


def list_archives(
    *,
    domain_name: str,
    limit: int = 10,
) -> list[ArchiveArtifact]:
    normalized_limit = max(1, min(limit, 100))
    return (
        ArchiveArtifact.query.filter(ArchiveArtifact.domain == domain_name)
        .order_by(ArchiveArtifact.created_at.desc(), ArchiveArtifact.id.desc())
        .limit(normalized_limit)
        .all()
    )


def paginate_archives(
    *,
    domain_name: str | None,
    page: int = 1,
    per_page: int = 5,
    filters: ArchiveHistoryFilters = ArchiveHistoryFilters(),
    exclude_domains: tuple[str, ...] = (),
):
    normalized_page = max(int(page or 1), 1)
    normalized_per_page = int(per_page or 5)
    if normalized_per_page not in {5, 10, 25, 50}:
        normalized_per_page = 5

    query = ArchiveArtifact.query
    if exclude_domains:
        query = query.filter(ArchiveArtifact.domain.notin_(exclude_domains))
    if domain_name:
        query = query.filter(ArchiveArtifact.domain == domain_name)

    if filters.status != 'all':
        query = query.filter(ArchiveArtifact.status == filters.status)
    if filters.trigger_type != 'all':
        query = query.filter(ArchiveArtifact.trigger_type == filters.trigger_type)
    if filters.operation_mode != 'all':
        query = query.filter(ArchiveArtifact.operation_mode == filters.operation_mode)
    if filters.storage_backend != 'all':
        query = query.filter(ArchiveArtifact.storage_backend == filters.storage_backend)

    normalized_search = str(filters.search or '').strip()
    if normalized_search:
        pattern = f'%{normalized_search}%'
        query = query.filter(
            or_(
                ArchiveArtifact.id.ilike(pattern),
                ArchiveArtifact.celery_task_id.ilike(pattern),
                ArchiveArtifact.error_message.ilike(pattern),
                ArchiveArtifact.data_object_key.ilike(pattern),
                ArchiveArtifact.manifest_object_key.ilike(pattern),
            )
        )

    return query.order_by(
        ArchiveArtifact.created_at.desc(),
        ArchiveArtifact.id.desc(),
    ).paginate(
        page=normalized_page,
        per_page=normalized_per_page,
        error_out=False,
    )


def count_expired_archives(
    *,
    domain_name: str,
    retention_days: int,
) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=max(retention_days, 1))
    return ArchiveArtifact.query.filter(
        ArchiveArtifact.domain == domain_name,
        ArchiveArtifact.status.in_([ARCHIVE_STATUS_READY, ARCHIVE_STATUS_CLEANUP_PARTIAL, ARCHIVE_STATUS_PURGE_FAILED]),
        ArchiveArtifact.completed_at.is_not(None),
        ArchiveArtifact.completed_at < cutoff,
    ).count()


@storage_operation('archive')
def purge_expired_archives(
    *,
    domain_name: str,
    retention_days: int,
    dry_run: bool = False,
) -> dict[str, Any]:
    if domain_name == 'audit_event' and not dry_run:
        raise RuntimeError('AuditEvent archive-object purge is not admitted pending retention governance.')
    if domain_name == 'notification_delivery' and not dry_run:
        raise RuntimeError('Notification Delivery archive purge is blocked pending durable evidence governance.')
    cutoff = datetime.now(UTC) - timedelta(days=max(retention_days, 1))
    candidate_query = ArchiveArtifact.query.filter(
        ArchiveArtifact.domain == domain_name,
        ArchiveArtifact.status.in_([ARCHIVE_STATUS_READY, ARCHIVE_STATUS_CLEANUP_PARTIAL, ARCHIVE_STATUS_PURGE_FAILED]),
        ArchiveArtifact.completed_at.is_not(None),
        ArchiveArtifact.completed_at < cutoff,
    )
    matched_count = candidate_query.count()
    if dry_run:
        return {
            'matched_count': matched_count,
            'attempted_count': 0,
            'purged_count': 0,
            'failed_count': 0,
            'dry_run': True,
        }

    batch_size = max(25, min(int(current_app.config.get('ARCHIVE_PURGE_BATCH_SIZE', 250) or 250), 2500))
    candidates = (
        candidate_query.order_by(ArchiveArtifact.completed_at.asc(), ArchiveArtifact.id.asc()).limit(batch_size).all()
    )
    purged_count = 0
    with retention_lock(f'{domain_name}:archive-purge'):
        for artifact in candidates:
            archive_id = artifact.id
            try:
                artifact = db.session.get(ArchiveArtifact, archive_id, populate_existing=True)
                if (
                    artifact is None
                    or artifact.status
                    not in {
                        ARCHIVE_STATUS_READY,
                        ARCHIVE_STATUS_CLEANUP_PARTIAL,
                        ARCHIVE_STATUS_PURGE_FAILED,
                    }
                    or artifact.purged_at is not None
                ):
                    continue
                if artifact.storage_binding is not None:
                    from app.platform_operations.data_lifecycle.retention.retained_purge import purge_bound_archive

                    artifact = purge_bound_archive(archive_id, domain_name=domain_name, retention_days=retention_days)
                elif runtime_selection('archive').source != 'legacy':
                    raise ArchiveVerificationError('Unbound archive cannot use committed purge authority.')
                elif artifact.storage_backend:
                    backend = build_artifact_storage_for_backend(
                        'archive',
                        artifact.storage_backend,
                        locator=archive_support.artifact_storage_locator(artifact),
                    )
                    for supplemental in _supplemental_artifacts(artifact):
                        object_key = str(supplemental.get('object_key') or '').strip()
                        if object_key:
                            backend.delete(object_key)
                    if artifact.data_object_key:
                        backend.delete(artifact.data_object_key)
                    if artifact.manifest_object_key:
                        backend.delete(artifact.manifest_object_key)

                artifact.status = ARCHIVE_STATUS_EXPIRED
                artifact.purged_at = datetime.now(UTC)
                artifact.error_message = None
                db.session.commit()
                purged_count += 1
            except Exception as exc:
                db.session.rollback()
                logger.exception('Could not purge archive %s.', archive_id)
                failed_artifact = db.session.get(ArchiveArtifact, archive_id, populate_existing=True)
                if (
                    failed_artifact is not None
                    and failed_artifact.status
                    in {
                        ARCHIVE_STATUS_READY,
                        ARCHIVE_STATUS_CLEANUP_PARTIAL,
                        ARCHIVE_STATUS_PURGE_FAILED,
                    }
                    and failed_artifact.purged_at is None
                ):
                    failed_artifact.status = ARCHIVE_STATUS_PURGE_FAILED
                    failed_artifact.error_message = archive_support.error_text(exc)
                    db.session.commit()

    return {
        'matched_count': matched_count,
        'attempted_count': len(candidates),
        'purged_count': purged_count,
        'failed_count': len(candidates) - purged_count,
        'dry_run': False,
    }


def _execute_archive(
    *,
    artifact_id: str,
    domain,
    policy: RetentionPolicy,
    boundary: ArchiveBoundary,
    cleanup: bool,
) -> dict[str, Any]:
    managed_staging = Path(current_app.instance_path) / 'archive-staging'
    staging_root = (
        managed_staging
        if runtime_selection('archive').source == 'committed'
        else resolve_app_path(
            current_app.config.get('ARCHIVE_STAGING_DIR', 'instance/archive-staging'),
            managed_staging,
        )
    )
    staging_root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(mkdtemp(prefix=f'{domain.name}-', dir=staging_root))
    cleanup_started = False
    deleted_count = 0
    stack = ExitStack()

    try:
        artifact = _require_archive(artifact_id)
        artifact.status = ARCHIVE_STATUS_ARCHIVING
        db.session.commit()

        file_stem = _build_archive_file_stem(artifact, boundary)
        data_path = work_dir / f'{file_stem}.jsonl.gz'
        manifest_path = work_dir / f'{file_stem}.manifest.json'

        written_count = _write_jsonl_gzip(
            data_path=data_path,
            records=domain.iter_records(boundary, policy),
        )
        if written_count != boundary.record_count:
            raise RuntimeError(
                f'Archive selection changed while writing: expected {boundary.record_count}, wrote {written_count}.'
            )

        checksum = _sha256_file(data_path)
        writer = None
        if runtime_selection('archive').source == 'legacy':
            storage_locator = build_storage_locator('archive')
            backend = build_artifact_storage('archive')
        else:
            writer = stack.enter_context(open_committed_writer('archive'))
            storage_locator = writer.locator
            backend = writer
        object_prefix = _build_archive_object_prefix(artifact, committed=writer is not None)
        data_object_key = f'{object_prefix}/{data_path.name}'
        manifest_object_key = f'{object_prefix}/{manifest_path.name}'

        stored_data = backend.save_file(
            data_path,
            data_object_key,
            content_type='application/gzip',
            metadata={
                'sha256': checksum,
                'archive-domain': artifact.domain,
                'schema-version': str(artifact.schema_version),
            },
        )

        artifact.storage_backend = stored_data.backend
        artifact.data_object_key = stored_data.object_key
        artifact.data_uri = stored_data.uri
        artifact.storage_binding = writer.binding() if writer is not None else None
        artifact.size_bytes = stored_data.size_bytes
        artifact.checksum_sha256 = checksum
        artifact.metadata_json = {
            **(artifact.metadata_json or {}),
            'storage_locator': storage_locator,
        }
        artifact.archived_at = datetime.now(UTC)
        artifact.status = ARCHIVE_STATUS_VERIFYING
        db.session.commit()

        verified_data_path = _verify_stored_file(
            backend=backend,
            object_key=stored_data.object_key,
            expected_size=stored_data.size_bytes,
            expected_checksum=checksum,
        )

        _archive_supplements_for_artifact(
            artifact=artifact,
            domain=domain,
            boundary=boundary,
            policy=policy,
            backend=backend,
            object_prefix=object_prefix,
        )

        manifest = _build_manifest(
            artifact=artifact,
            boundary=boundary,
            policy=policy,
            cleanup_requested=cleanup,
        )
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + '\n',
            encoding='utf-8',
        )
        manifest_checksum = _sha256_file(manifest_path)
        stored_manifest = backend.save_file(
            manifest_path,
            manifest_object_key,
            content_type='application/json',
            metadata={
                'archive-domain': artifact.domain,
                'archive-id': artifact.id,
                'sha256': manifest_checksum,
            },
        )
        artifact.manifest_object_key = stored_manifest.object_key
        artifact.manifest_uri = stored_manifest.uri
        if writer is not None:
            artifact.storage_binding = writer.binding()
        artifact.manifest_size_bytes = stored_manifest.size_bytes
        artifact.manifest_checksum_sha256 = manifest_checksum
        db.session.commit()

        _verify_stored_file(
            backend=backend,
            object_key=stored_manifest.object_key,
            expected_size=stored_manifest.size_bytes,
            expected_checksum=manifest_checksum,
        )

        artifact.verified_at = datetime.now(UTC)
        db.session.commit()

        if cleanup:
            cleanup_started = True
            artifact, deleted_count = _complete_archive_cleanup(
                artifact_id=artifact_id,
                artifact=artifact,
                domain=domain,
                policy=policy,
                boundary=boundary,
                verified_data_path=verified_data_path,
            )
        else:
            artifact.status = ARCHIVE_STATUS_READY
            artifact.error_message = None

        artifact.completed_at = datetime.now(UTC)
        db.session.commit()

        return {
            'status': artifact.status,
            'archive_id': artifact.id,
            'domain': artifact.domain,
            'record_count': artifact.record_count,
            'cleanup_deleted_count': artifact.cleanup_deleted_count,
            'storage_backend': artifact.storage_backend,
            'data_uri': artifact.data_uri,
            'manifest_uri': artifact.manifest_uri,
            'checksum_sha256': artifact.checksum_sha256,
        }
    except Exception as exc:
        if isinstance(exc, PartialCleanupError):
            deleted_count = exc.deleted_count
            cleanup_started = True
        db.session.rollback()
        logger.exception('Retention archive %s failed.', artifact_id)
        artifact = db.session.get(ArchiveArtifact, artifact_id)
        if artifact is not None:
            pending_source = (artifact.metadata_json or {}).get('report_source_cleanup_pending') is not None
            if domain.name == 'generated_report' and artifact.storage_binding is not None:
                # Per-record cleanup commits are authoritative even if the
                # worker lost its response after committing a deletion.
                deleted_count = max(deleted_count, artifact.cleanup_deleted_count)
            artifact.status = (
                ARCHIVE_STATUS_CLEANUP_PARTIAL
                if cleanup_started and (deleted_count > 0 or pending_source)
                else ARCHIVE_STATUS_FAILED
            )
            artifact.cleanup_deleted_count = deleted_count
            artifact.error_message = archive_support.error_text(exc)
            artifact.completed_at = datetime.now(UTC)
            db.session.commit()
        raise
    finally:
        try:
            stack.close()
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)


def _complete_archive_cleanup(
    *,
    artifact_id: str,
    artifact: ArchiveArtifact,
    domain,
    policy: RetentionPolicy,
    boundary: ArchiveBoundary,
    verified_data_path: Path,
) -> tuple[ArchiveArtifact, int]:
    artifact.status = ARCHIVE_STATUS_CLEANING
    db.session.commit()
    if domain.name == 'generated_report' and runtime_selection('report').source == 'committed':
        from app.platform_operations.data_lifecycle.retention.report_source_cleanup import cleanup_committed_reports

        deleted_count = cleanup_committed_reports(artifact_id, domain, policy)
    else:
        deleted_count = domain.cleanup_records(_iter_archive_record_ids(verified_data_path), policy)
    artifact = _require_archive(artifact_id)
    artifact.cleanup_deleted_count = deleted_count
    artifact.cleanup_completed_at = datetime.now(UTC)
    if deleted_count != boundary.record_count:
        artifact.status = ARCHIVE_STATUS_CLEANUP_PARTIAL
        artifact.error_message = (
            f'Archive contains {boundary.record_count} records, but cleanup removed {deleted_count}. '
            'The archive remains valid; review concurrent data changes before retrying cleanup.'
        )
    else:
        artifact.status = ARCHIVE_STATUS_READY
        artifact.error_message = None
    return artifact, deleted_count


def _verify_stored_file(
    *,
    backend,
    object_key: str,
    expected_size: int,
    expected_checksum: str,
) -> Path:
    object_stat = backend.stat(object_key)
    if object_stat.size_bytes != expected_size:
        raise ArchiveVerificationError(
            f'Archive size verification failed: expected {expected_size}, found {object_stat.size_bytes}.'
        )

    downloaded_path = backend.build_download_path(object_key)
    actual_checksum = _sha256_file(downloaded_path)
    if actual_checksum != expected_checksum:
        raise ArchiveVerificationError('Archive SHA-256 checksum verification failed.')
    return downloaded_path


def _build_manifest(
    *,
    artifact: ArchiveArtifact,
    boundary: ArchiveBoundary,
    policy: RetentionPolicy,
    cleanup_requested: bool,
) -> dict[str, Any]:
    return {
        'schema_version': 1,
        'archive_id': artifact.id,
        'domain': artifact.domain,
        'source_model': artifact.source_model,
        'generated_at': datetime.now(UTC).isoformat(),
        'trigger_type': artifact.trigger_type,
        'operation_mode': artifact.operation_mode,
        'selection': {
            'selected_at': _isoformat(boundary.selected_at),
            'cutoff_at': _isoformat(boundary.cutoff_at),
            'maximum_record_id': boundary.maximum_record_id,
            'range_start': _isoformat(boundary.range_start),
            'range_end': _isoformat(boundary.range_end),
            'record_count': boundary.record_count,
            'protected_record_count': boundary.protected_record_count,
            'protected_cutoff_at': _isoformat(boundary.protected_cutoff_at),
        },
        'archive': {
            'format': 'jsonl',
            'compression': 'gzip',
            'content_type': 'application/gzip',
            'size_bytes': artifact.size_bytes,
            'checksum': {
                'algorithm': 'sha256',
                'value': artifact.checksum_sha256,
            },
            'storage_backend': artifact.storage_backend,
            'object_key': artifact.data_object_key,
            'storage_locator': archive_support.artifact_storage_locator(artifact),
        },
        'supplemental_artifacts': _supplemental_artifacts(artifact),
        'retention_policy': _serialize_policy(policy),
        'cleanup_requested': cleanup_requested,
    }


def _require_archive(archive_id: str) -> ArchiveArtifact:
    artifact = db.session.get(ArchiveArtifact, archive_id)
    if artifact is None:
        raise LookupError('Archive registry row disappeared during processing.')
    return artifact


def _build_archive_object_prefix(artifact: ArchiveArtifact, *, committed: bool = False) -> str:
    generated_at = (
        artifact.created_at.astimezone(UTC) if artifact.created_at.tzinfo else artifact.created_at.replace(tzinfo=UTC)
    )
    root_prefix = (
        'archives'
        if committed
        else str(current_app.config.get('ARCHIVE_OBJECT_PREFIX', 'archives') or 'archives').strip().strip('/')
    )
    return '/'.join([root_prefix, artifact.domain, generated_at.strftime('%Y'), generated_at.strftime('%m')])


def _archive_supplements_for_artifact(
    *,
    artifact: ArchiveArtifact,
    domain,
    boundary: ArchiveBoundary,
    policy: RetentionPolicy,
    backend,
    object_prefix: str,
) -> None:
    supplemental_artifacts = _store_supplemental_artifacts(
        artifact=artifact,
        domain=domain,
        boundary=boundary,
        policy=policy,
        backend=backend,
        object_prefix=object_prefix,
    )
    if not supplemental_artifacts:
        return
    artifact.metadata_json = {
        **(artifact.metadata_json or {}),
        'supplemental_artifacts': supplemental_artifacts,
        'supplemental_size_bytes': sum(int(item.get('size_bytes') or 0) for item in supplemental_artifacts),
    }
    if isinstance(backend, CommittedWriter):
        artifact.storage_binding = backend.binding()
    db.session.commit()


def _store_supplemental_artifacts(
    *,
    artifact: ArchiveArtifact,
    domain,
    boundary: ArchiveBoundary,
    policy: RetentionPolicy,
    backend,
    object_prefix: str,
) -> list[dict[str, Any]]:
    provider = getattr(domain, 'iter_supplements', None)
    if not callable(provider):
        return []

    archived: list[dict[str, Any]] = []
    supplements = cast(Callable[[ArchiveBoundary, RetentionPolicy], Iterable[ArchiveSupplement]], provider)(
        boundary, policy
    )
    for item in supplements:
        if not isinstance(item, ArchiveSupplement):
            raise TypeError('Archive supplemental providers must yield ArchiveSupplement values.')
        source_path = Path(item.source_path)
        if not source_path.is_file():
            raise RuntimeError(f'Supplemental archive source is unavailable: {source_path.name}.')

        relative_path = archive_support.normalize_supplement_path(item.relative_path)
        checksum = _sha256_file(source_path)
        object_key = f'{object_prefix}/{artifact.id}/artifacts/{relative_path}'
        stored = backend.save_file(
            source_path,
            object_key,
            content_type=item.content_type,
            metadata={
                'sha256': checksum,
                'archive-domain': str(domain.name),
                'source-record-id': str(item.record_id),
            },
        )
        _verify_stored_file(
            backend=backend,
            object_key=stored.object_key,
            expected_size=stored.size_bytes,
            expected_checksum=checksum,
        )
        archived.append(
            {
                'record_id': item.record_id,
                'relative_path': relative_path,
                'storage_backend': stored.backend,
                'object_key': stored.object_key,
                'uri': stored.uri,
                'size_bytes': stored.size_bytes,
                'content_type': item.content_type,
                'checksum_sha256': checksum,
                'metadata': dict(item.metadata or {}),
            }
        )
    return archived


def _verify_supplemental_artifacts(*, backend, artifact: ArchiveArtifact) -> None:
    for item in _supplemental_artifacts(artifact):
        object_key = str(item.get('object_key') or '').strip()
        checksum = str(item.get('checksum_sha256') or '').strip()
        size_bytes = item.get('size_bytes')
        if not object_key or not checksum or size_bytes is None:
            raise ArchiveVerificationError('Supplemental archive metadata is incomplete.')
        _verify_stored_file(
            backend=backend,
            object_key=object_key,
            expected_size=int(size_bytes),
            expected_checksum=checksum,
        )


def _supplemental_artifacts(artifact: ArchiveArtifact) -> list[dict[str, Any]]:
    metadata = artifact.metadata_json or {}
    items = metadata.get('supplemental_artifacts') if isinstance(metadata, dict) else None
    return [dict(item) for item in items if isinstance(item, dict)] if isinstance(items, list) else []
