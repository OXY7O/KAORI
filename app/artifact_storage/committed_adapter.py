"""Operation-owned exact-generation S3 adapter for future committed consumers.

A verified generation is not active or retained-reader authorization.
Callers must separately prove operation authority before using this adapter.
The first integration is read-only retained-reference preflight.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from app.artifact_storage.base import ArtifactStat, StoredArtifact
from app.artifact_storage.database_cutover import (
    _qualified_pair,
    materialize_custodied_ca,
    require_custodied_generation,
)
from app.artifact_storage.s3 import S3ArtifactStorage, S3TransportOptions


def require_scoped_key(key: str, prefix: str) -> str:
    if (
        not isinstance(key, str)
        or not key
        or key != key.strip()
        or '\\' in key
        or any(part in {'', '.', '..'} for part in key.split('/'))
        or any(ord(char) < 32 or ord(char) == 127 for char in key)
        or (prefix and not key.startswith(prefix + '/'))
    ):
        raise ValueError('Object key is outside the qualified storage scope.')
    return key


class CommittedS3Storage(S3ArtifactStorage):
    """Existing S3 transport with exact key scope and domain metadata."""

    def __init__(self, *, domain: str, writable: bool = False, **kwargs: Any) -> None:
        if domain not in {'report', 'archive'}:
            raise ValueError('Unsupported storage domain.')
        self.domain = domain
        self._writable = writable
        super().__init__(**kwargs)

    def _build_key(self, object_key: str) -> str:
        # Validate the input before the legacy adapter can normalize it.
        require_scoped_key(object_key, '')
        return require_scoped_key(super()._build_key(object_key), self.prefix)

    def save_file(
        self,
        source_path: Path,
        object_key: str,
        *,
        content_type: str = 'application/octet-stream',
        metadata: Mapping[str, str] | None = None,
    ) -> StoredArtifact:
        if not self._writable:
            raise RuntimeError('Committed storage operation is read-only.')
        if self.domain == 'report':
            metadata = {'artifact-kind': 'report', **dict(metadata or {})}
        return super().save_file(source_path, object_key, content_type=content_type, metadata=metadata)

    def build_download_path(self, object_key: str) -> Path:
        return super().build_download_path(require_scoped_key(object_key, self.prefix))

    def exists(self, object_key: str) -> bool:
        return super().exists(require_scoped_key(object_key, self.prefix))

    def stat(self, object_key: str) -> ArtifactStat:
        return super().stat(require_scoped_key(object_key, self.prefix))

    def delete(self, object_key: str) -> None:
        if not self._writable:
            raise RuntimeError('Committed storage operation is read-only.')
        super().delete(require_scoped_key(object_key, self.prefix))


@contextmanager
def open_committed_s3(
    domain: str,
    revision: str,
    *,
    cache_root: Path,
    writable: bool = False,
    expected_digest: str | None = None,
    retained_reader: bool = False,
) -> Iterator[CommittedS3Storage]:
    """Own TLS material and client lifetime for one exact generation.

    No active selector or historical artifact is inferred. The caller owns
    the cache root and must retain returned downloads for the required lifetime.
    No own-domain ENV destination, credential, CA or timeout is consulted.
    """
    if retained_reader and writable:
        raise ValueError('Historical reader cannot grant write or purge authority.')
    row = (
        require_custodied_generation(domain, revision, secrets=True, retained_reader=True)
        if retained_reader
        else require_custodied_generation(domain, revision, secrets=True)
    )
    if expected_digest is not None and row.approved_target_digest != expected_digest:
        raise ValueError('Committed S3 target differs from the artifact binding.')
    access_key, secret_key = _qualified_pair(domain, row)
    if not access_key or not secret_key:
        raise ValueError('Committed S3 credentials are unavailable.')
    root = cache_root.resolve()
    cache = (root / domain / revision).resolve()
    if cache != root / domain / revision:
        raise ValueError('Committed storage cache namespace is unqualified.')
    with TemporaryDirectory(prefix='kaori-committed-storage-ca-') as directory:
        backend = CommittedS3Storage(
            domain=domain,
            writable=writable,
            bucket=row.bucket,
            region=row.region,
            endpoint_url=row.endpoint_url,
            prefix=row.prefix,
            force_path_style=row.force_path_style,
            access_key_id=access_key,
            secret_access_key=secret_key,
            cache_dir=cache,
            transport=S3TransportOptions(
                ca_bundle=(
                    materialize_custodied_ca(domain, row, Path(directory), retained_reader=True)
                    if retained_reader
                    else materialize_custodied_ca(domain, row, Path(directory))
                ),
                explicit_tls_trust=True,
                strict_profile=True,
            ),
        )
        try:
            yield backend
        finally:
            backend.client.close()
