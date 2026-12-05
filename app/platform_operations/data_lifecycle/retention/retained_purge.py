"""Exact retained Archive purge under committed runtime and lifecycle policy.

A durable intent precedes any deletion. A failed retry never falls back to
active storage or guesses a historical target. Not a public mutation API.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from flask import current_app
from sqlalchemy import select

from app.artifact_storage.artifact_binding import require_exact_binding
from app.artifact_storage.base import ArtifactStorageBackend
from app.artifact_storage.committed_adapter import open_committed_s3
from app.artifact_storage.database_cutover import require_custodied_generation
from app.artifact_storage.local_profile import CommittedLocalStorage, _roots_overlap, require_local_profile
from app.artifact_storage.retained_readers import _checksum, _key, _locator, _match_locator, _size
from app.artifact_storage.runtime_lock import runtime_selection, runtime_status_selection
from app.artifact_storage.service import resolve_app_path
from app.extensions.db import db
from app.models.archive import (
    ARCHIVE_STATUS_CLEANUP_PARTIAL,
    ARCHIVE_STATUS_EXPIRED,
    ARCHIVE_STATUS_PURGE_FAILED,
    ARCHIVE_STATUS_READY,
    ArchiveArtifact,
)
from app.models.lifecycle import DataLifecyclePolicy
from app.models.storage_runtime import StorageLocalProfile
from app.platform_operations.data_lifecycle.retention.lock import retention_lock

_RECEIPT_KEY = 'retained_purge_v1'
_MAX_OBJECTS = 1000
_MAX_REGISTRY_ROWS = 250
_BLOCKED_DOMAINS = {'audit_event', 'notification_delivery'}


def _deny() -> ValueError:
    return ValueError('Retained Archive purge scope or evidence is unqualified.')


def _lock_eligible(archive_id: str, domain_name: str, retention_days: int) -> ArchiveArtifact:
    if runtime_selection('archive').source != 'committed' or domain_name in _BLOCKED_DOMAINS:
        raise _deny()
    policy = db.session.scalars(
        select(DataLifecyclePolicy)
        .where(
            DataLifecyclePolicy.domain == domain_name,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if policy is None or not policy.enabled:
        raise _deny()
    cutoff = datetime.now(UTC) - timedelta(days=max(int(policy.archive_retention_days), retention_days, 1))
    artifact = db.session.scalars(
        select(ArchiveArtifact)
        .where(
            ArchiveArtifact.id == archive_id,
            ArchiveArtifact.domain == domain_name,
            ArchiveArtifact.status.in_(
                [ARCHIVE_STATUS_READY, ARCHIVE_STATUS_CLEANUP_PARTIAL, ARCHIVE_STATUS_PURGE_FAILED]
            ),
            ArchiveArtifact.completed_at.is_not(None),
            ArchiveArtifact.completed_at < cutoff,
            ArchiveArtifact.purged_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if artifact is None or artifact.storage_binding is None or artifact.verified_at is None:
        raise _deny()
    if (artifact.metadata_json or {}).get('report_source_cleanup_pending') is not None:
        raise _deny()
    return artifact


def _objects(artifact: ArchiveArtifact) -> list[tuple[str, int, str]]:
    backend = artifact.storage_backend
    if backend not in {'local', 's3'}:
        raise _deny()
    metadata = artifact.metadata_json
    if not isinstance(metadata, dict):
        raise _deny()
    supplements = metadata.get('supplemental_artifacts', [])
    if not isinstance(supplements, list) or any(not isinstance(item, dict) for item in supplements):
        raise _deny()
    if (
        artifact.data_uri != f'{backend}:{artifact.data_object_key}'
        or artifact.manifest_uri != f'{backend}:{artifact.manifest_object_key}'
        or any(
            item.get('storage_backend') != backend or item.get('uri') != f'{backend}:{item.get("object_key")}'
            for item in supplements
        )
    ):
        raise _deny()
    raw = [
        *((item.get('object_key'), item.get('size_bytes'), item.get('checksum_sha256')) for item in supplements),
        (artifact.data_object_key, artifact.size_bytes, artifact.checksum_sha256),
        (artifact.manifest_object_key, artifact.manifest_size_bytes, artifact.manifest_checksum_sha256),
    ]
    objects = [(_key(key, ''), _size(size), _checksum(checksum)) for key, size, checksum in raw]
    if len(objects) > _MAX_OBJECTS or len({key for key, _, _ in objects}) != len(objects):
        raise _deny()
    return objects


def _require_distinct_local_reference(
    row: ArchiveArtifact, metadata: dict[str, Any], other_keys: set[str], local_root: Path | None
) -> None:
    if local_root is not None and row.storage_backend == 'local' and other_keys:
        locator = metadata.get('storage_locator')
        if not isinstance(locator, dict) or not isinstance(locator.get('local_root'), str):
            raise _deny()
        other_root = Path(locator['local_root'])
        if not other_root.is_absolute() or other_root.resolve() != other_root:
            raise _deny()
        if other_root != local_root and _roots_overlap(local_root, other_root):
            raise _deny()
        if any((other_root / key).resolve() != other_root / key for key in other_keys):
            raise _deny()


def _require_no_other_references(
    artifact: ArchiveArtifact,
    keys: set[str],
    *,
    local_root: Path | None = None,
) -> None:
    """Conservative full-registry check, including unbound historical references.

    Different targets with identical keys also deny purge. Never sample.
    External writers and pre-existing readers must be excluded by admission.
    """
    rows = db.session.scalars(
        select(ArchiveArtifact)
        .where(
            ArchiveArtifact.id != artifact.id,
        )
        .order_by(ArchiveArtifact.id)
        .limit(_MAX_REGISTRY_ROWS + 1)
        .execution_options(populate_existing=True)
    ).all()
    if len(rows) > _MAX_REGISTRY_ROWS:
        raise _deny()
    for row in rows:
        if row.status == ARCHIVE_STATUS_EXPIRED and row.purged_at is not None:
            continue
        metadata = row.metadata_json or {}
        if not isinstance(metadata, dict):
            raise _deny()
        supplements = metadata.get('supplemental_artifacts', [])
        if not isinstance(supplements, list) or any(not isinstance(item, dict) for item in supplements):
            raise _deny()
        other = [row.data_object_key, row.manifest_object_key, *(item.get('object_key') for item in supplements)]
        for uri in (row.data_uri, row.manifest_uri, *(item.get('uri') for item in supplements)):
            if uri:
                if not isinstance(uri, str) or ':' not in uri:
                    raise _deny()
                other.append(uri.partition(':')[2])
        if row.storage_binding is not None:
            bound_keys = row.storage_binding.get('object_keys') if isinstance(row.storage_binding, dict) else None
            if not isinstance(bound_keys, list):
                raise _deny()
            other.extend(bound_keys)
        other_keys = {_key(key, '') for key in other if key is not None}
        if other_keys & keys:
            raise _deny()
        _require_distinct_local_reference(row, metadata, other_keys, local_root)


def _require_independent_local_root(root: Path) -> None:
    peer = db.session.get(StorageLocalProfile, 'report', populate_existing=True)
    selection = runtime_status_selection('report')
    roots: list[Path] = []
    if selection is None or selection.source != 'committed':
        roots.append(
            resolve_app_path(
                current_app.config.get('REPORT_LOCAL_STORAGE_DIR'),
                Path(current_app.instance_path),
            )
        )
    if peer is not None:
        roots.append(Path(require_local_profile('report').root_dir))
    elif selection is not None and selection.source == 'committed' and selection.backend == 'local':
        raise _deny()
    if any(_roots_overlap(root, other) for other in roots):
        raise _deny()


@contextmanager
def _open_target(
    artifact: ArchiveArtifact,
    objects: list[tuple[str, int, str]],
    cache: Path,
) -> Iterator[tuple[ArtifactStorageBackend, dict[str, Any]]]:
    backend = artifact.storage_backend
    if backend not in {'local', 's3'}:
        raise _deny()
    binding = require_exact_binding(
        'archive', backend, artifact.storage_binding, object_keys=[key for key, _, _ in objects]
    )
    locator = (artifact.metadata_json or {}).get('storage_locator')
    if backend == 'local':
        profile = require_local_profile('archive')
        if (profile.revision, profile.verified_digest) != (binding['revision'], binding['target_digest']):
            raise _deny()
        _match_locator(locator, {'profile_name': 'archive', 'backend': 'local', 'local_root': profile.root_dir})
        root = Path(profile.root_dir)
        _require_independent_local_root(root)
        yield CommittedLocalStorage(root), binding
    else:
        profile = require_custodied_generation('archive', binding['revision'])
        _match_locator(locator, _locator(profile, 'archive'))
        with open_committed_s3(
            'archive',
            binding['revision'],
            expected_digest=binding['target_digest'],
            writable=True,
            cache_root=cache,
        ) as storage:
            yield storage, binding


def _identity(artifact: ArchiveArtifact, binding: dict[str, Any], objects: list[tuple[str, int, str]]) -> str:
    return hashlib.sha256(
        json.dumps(
            [artifact.id, artifact.domain, binding, objects],
            sort_keys=True,
            separators=(',', ':'),
        ).encode()
    ).hexdigest()


def _verify_remaining(
    backend: ArtifactStorageBackend,
    objects: list[tuple[str, int, str]],
    *,
    allow_missing: bool,
) -> None:
    # Validate every remaining object before deleting any of them.
    from app.platform_operations.data_lifecycle.retention.archive_reader import _verify_stored_file

    for key, size, checksum in objects:
        if not backend.exists(key):
            if allow_missing:
                continue
            raise _deny()
        _verify_stored_file(backend=backend, object_key=key, expected_size=size, expected_checksum=checksum)


def _require_receipt(receipt: object, fingerprint: str) -> None:
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {'schema_version', 'fingerprint', 'started_at'}
        or type(receipt['schema_version']) is not int
        or receipt['schema_version'] != 1
        or receipt['fingerprint'] != fingerprint
        or not isinstance(receipt['started_at'], str)
    ):
        raise _deny()
    try:
        started_at = datetime.fromisoformat(receipt['started_at'])
        if started_at.tzinfo is None or started_at > datetime.now(UTC):
            raise _deny()
    except (TypeError, ValueError) as exc:
        raise _deny() from exc


def purge_bound_archive(archive_id: str, *, domain_name: str, retention_days: int) -> ArchiveArtifact:
    """Called only by canonical retention purge while runtime/retention locks are held.

    Commit non-downloadable intent before provider mutation. On retry, missing
    keys are accepted only under the identical persisted intent. Reverify all
    remaining content before mutation. Caller commits terminal lifecycle state
    or rolls back and records failure; this cannot guarantee physical S3
    erasure when provider versioning or object lock is enabled.
    """
    if runtime_selection('archive').source != 'committed':
        raise _deny()
    with retention_lock('archive:bound-purge'):
        return _purge_locked(archive_id, domain_name, retention_days)


def _purge_locked(archive_id: str, domain_name: str, retention_days: int) -> ArchiveArtifact:
    artifact = _lock_eligible(archive_id, domain_name, retention_days)
    objects = _objects(artifact)
    with TemporaryDirectory(prefix='kaori-retained-purge-') as directory:
        cache = Path(directory)
        with _open_target(artifact, objects, cache) as (backend, binding):
            _require_no_other_references(
                artifact,
                {key for key, _, _ in objects},
                local_root=backend.root_dir if isinstance(backend, CommittedLocalStorage) else None,
            )
            fingerprint = _identity(artifact, binding, objects)
            metadata = dict(artifact.metadata_json or {})
            receipt = metadata.get(_RECEIPT_KEY)
            if receipt is None:
                _verify_remaining(backend, objects, allow_missing=False)
                metadata[_RECEIPT_KEY] = {
                    'schema_version': 1,
                    'fingerprint': fingerprint,
                    'started_at': datetime.now(UTC).isoformat(),
                }
                artifact.metadata_json = metadata
                artifact.status = ARCHIVE_STATUS_PURGE_FAILED
                artifact.error_message = 'Retained purge intent committed; completion not confirmed.'
                db.session.commit()
            else:
                _require_receipt(receipt, fingerprint)
                if artifact.status != ARCHIVE_STATUS_PURGE_FAILED:
                    raise _deny()

        # Reacquire policy and registry row locks after intent commit.
        artifact = _lock_eligible(archive_id, domain_name, retention_days)
        objects = _objects(artifact)
        with _open_target(artifact, objects, cache) as (backend, binding):
            _require_no_other_references(
                artifact,
                {key for key, _, _ in objects},
                local_root=backend.root_dir if isinstance(backend, CommittedLocalStorage) else None,
            )
            if artifact.status != ARCHIVE_STATUS_PURGE_FAILED:
                raise _deny()
            receipt = (artifact.metadata_json or {}).get(_RECEIPT_KEY)
            current_fingerprint = _identity(artifact, binding, objects)
            _require_receipt(receipt, fingerprint)
            if current_fingerprint != fingerprint:
                raise _deny()
            _verify_remaining(backend, objects, allow_missing=True)
            for key, _, _ in objects:
                if backend.exists(key):
                    backend.delete(key)
                if backend.exists(key):
                    raise RuntimeError('Retained object absence could not be confirmed.')
    return artifact
