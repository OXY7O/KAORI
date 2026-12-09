"""Canonical Archive reader and checksum verification primitives."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from flask import current_app

from app.artifact_storage.artifact_binding import open_bound_reader
from app.artifact_storage.base import ArtifactStorageBackend
from app.artifact_storage.runtime_lock import runtime_selection
from app.artifact_storage.service import build_artifact_storage_for_backend
from app.models.archive import ArchiveArtifact
from app.platform_operations.data_lifecycle.retention import archive_support
from app.platform_operations.data_lifecycle.retention.archive_support import _sha256_file, _supplemental_artifacts


class ArchiveVerificationError(RuntimeError):
    pass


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
