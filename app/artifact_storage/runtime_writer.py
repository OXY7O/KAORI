"""Operation-owned committed writer and exact new artifact identity.

No activation API. The shared runtime selection currently admits legacy
only; the coordinator must later admit committed operations explicitly.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from flask import current_app

from app.artifact_storage.artifact_binding import build_artifact_binding
from app.artifact_storage.base import ArtifactStat, ArtifactStorageBackend, StoredArtifact
from app.artifact_storage.committed_adapter import open_committed_s3, require_scoped_key
from app.artifact_storage.database_cutover import require_custodied_generation
from app.artifact_storage.local_profile import CommittedLocalStorage, require_local_profile
from app.artifact_storage.runtime_lock import runtime_selection
from app.artifact_storage.runtime_state import RuntimeSelection


class CommittedWriter:
    """Track actual stored keys; deny arbitrary retained-object mutation."""

    def __init__(
        self,
        domain: str,
        selection: RuntimeSelection,
        revision: str,
        digest: str,
        backend: ArtifactStorageBackend,
        locator: dict[str, object],
    ) -> None:
        self._domain = domain
        self._selection = selection
        self._revision = revision
        self._digest = digest
        self._backend = backend
        self.backend_name = backend.backend_name
        self.locator = dict(locator)
        self._keys: set[str] = set()
        self._open = True

    def _require_open(self) -> None:
        if not self._open or runtime_selection(self._domain) != self._selection:
            raise RuntimeError('Committed writer operation authority changed.')

    def save_file(
        self,
        source_path: Path,
        object_key: str,
        *,
        content_type: str = 'application/octet-stream',
        metadata: Mapping[str, str] | None = None,
    ) -> StoredArtifact:
        self._require_open()
        require_scoped_key(object_key, '')
        prefix = str(self.locator.get('s3_prefix') or '') if self.backend_name == 's3' else ''
        expected_key = object_key if not prefix or object_key.startswith(prefix + '/') else f'{prefix}/{object_key}'
        require_scoped_key(expected_key, prefix)
        if expected_key in self._keys or self._backend.exists(expected_key):
            raise ValueError('Committed writer refuses an existing object key.')
        if len(self._keys) >= 1000:
            raise ValueError('Committed artifact exceeds bounded object scope.')
        stored = self._backend.save_file(source_path, object_key, content_type=content_type, metadata=metadata)
        if (
            stored.backend != self.backend_name
            or stored.uri != f'{stored.backend}:{stored.object_key}'
            or stored.object_key != expected_key
            or stored.size_bytes != source_path.stat().st_size
        ):
            raise ValueError('Stored artifact evidence differs from the writer scope.')
        require_scoped_key(stored.object_key, '')
        self._keys.add(stored.object_key)
        if self._domain == 'report':
            # Report publication needs actual content readback, not upload acknowledgement.
            downloaded = self.build_download_path(stored.object_key)
            with source_path.open('rb') as original, downloaded.open('rb') as copied:
                if hashlib.file_digest(original, 'sha256').digest() != hashlib.file_digest(copied, 'sha256').digest():
                    raise ValueError('Committed report content readback differs.')
        return stored

    def binding(self) -> dict[str, Any]:
        self._require_open()
        binding = build_artifact_binding(
            self._domain,
            self.backend_name,
            revision=self._revision,
            object_keys=self._keys,
        )
        if binding['target_digest'] != self._digest:
            raise ValueError('Committed writer target changed.')
        return binding

    def _key(self, object_key: str) -> str:
        self._require_open()
        if object_key not in self._keys:
            raise ValueError('Object is outside the current write operation.')
        return object_key

    def build_download_path(self, object_key: str) -> Path:
        return self._backend.build_download_path(self._key(object_key))

    def exists(self, object_key: str) -> bool:
        return self._backend.exists(self._key(object_key))

    def stat(self, object_key: str) -> ArtifactStat:
        return self._backend.stat(self._key(object_key))

    def delete(self, object_key: str) -> None:
        raise RuntimeError('Committed writer does not authorize artifact deletion.')

    def close(self) -> None:
        self._open = False


@contextmanager
def open_committed_writer(domain: str) -> Iterator[CommittedWriter]:
    selection = runtime_selection(domain)
    if selection.source != 'committed':
        raise RuntimeError('Committed active storage authority is required.')
    if selection.backend == 'local' and selection.revision is None:
        row = require_local_profile(domain)
        if selection.target_digest is not None and row.verified_digest != selection.target_digest:
            raise ValueError('Selected Local target differs from activation receipt.')
        writer = CommittedWriter(
            domain,
            selection,
            row.revision,
            row.verified_digest,
            CommittedLocalStorage(Path(row.root_dir)),
            {'profile_name': domain, 'backend': 'local', 'local_root': row.root_dir},
        )
        try:
            yield writer
        finally:
            writer.close()
    elif selection.backend == 's3' and selection.revision is not None:
        row = require_custodied_generation(domain, selection.revision)
        digest = row.approved_target_digest
        if selection.target_digest is not None and digest != selection.target_digest:
            raise ValueError('Selected S3 target differs from activation receipt.')
        locator = {
            'profile_name': domain,
            'backend': 's3',
            's3_bucket': row.bucket,
            's3_region': row.region,
            's3_endpoint_url': row.endpoint_url,
            's3_prefix': row.prefix,
            's3_force_path_style': row.force_path_style,
        }
        with open_committed_s3(
            domain,
            selection.revision,
            expected_digest=digest,
            writable=True,
            cache_root=Path(current_app.instance_path) / 'committed-artifact-cache',
        ) as backend:
            writer = CommittedWriter(domain, selection, selection.revision, digest, backend, locator)
            try:
                yield writer
            finally:
                writer.close()
    else:
        raise RuntimeError('Committed active storage selector is unqualified.')
