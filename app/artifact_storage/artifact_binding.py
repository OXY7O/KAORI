"""Non-secret exact artifact reader identity for coordinated runtime admission.

A binding identifies a qualified destination and exact object scope. It is
not evidence that a historical object has been migrated or verified, and
must only be persisted by a coordinator after actual content qualification.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.artifact_storage.base import ArtifactStat, ArtifactStorageBackend, StoredArtifact
from app.artifact_storage.committed_adapter import open_committed_s3, require_scoped_key
from app.artifact_storage.database_cutover import require_custodied_generation
from app.artifact_storage.local_profile import CommittedLocalStorage, require_local_profile
from app.artifact_storage.runtime_lock import require_runtime_lock

_REVISION = re.compile(r'[a-f0-9]{32}')
_DIGEST = re.compile(r'[a-f0-9]{64}')


def _identity(domain: str, backend: str, revision: str, digest: str, keys: Iterable[str]) -> dict[str, Any]:
    if domain not in {'report', 'archive'} or backend not in {'local', 's3'}:
        raise ValueError('Unsupported artifact binding.')
    if not _REVISION.fullmatch(revision) or not _DIGEST.fullmatch(digest):
        raise ValueError('Invalid artifact binding identity.')
    values = sorted(require_scoped_key(key, '') for key in keys)
    if not values or len(values) != len(set(values)) or len(values) > 1000:
        raise ValueError('Invalid artifact binding object scope.')
    return {
        'schema_version': 1,
        'domain': domain,
        'backend': backend,
        'revision': revision,
        'target_digest': digest,
        'object_keys': values,
    }


def build_artifact_binding(
    domain: str,
    backend: str,
    *,
    revision: str,
    object_keys: Iterable[str],
) -> dict[str, Any]:
    """Build identity from verified metadata, not supplied endpoint or credentials."""
    if backend == 'local':
        row = require_local_profile(domain)
        if row.revision != revision:
            raise ValueError('Local profile revision differs.')
        return _identity(domain, backend, revision, row.verified_digest, object_keys)
    if backend == 's3':
        row = (
            require_custodied_generation(domain, revision, retained_reader=True)
            if domain == 'report'
            else require_custodied_generation(domain, revision)
        )
        keys = [require_scoped_key(key, row.prefix) for key in object_keys]
        return _identity(domain, backend, revision, row.approved_target_digest, keys)
    raise ValueError('Unsupported artifact binding.')


def require_exact_binding(
    domain: str,
    backend: str,
    binding: object,
    *,
    object_keys: Iterable[str],
) -> dict[str, Any]:
    require_runtime_lock(domain)
    if not isinstance(binding, dict) or not isinstance(binding.get('revision'), str):
        raise ValueError('Artifact reader binding is missing.')
    expected = build_artifact_binding(domain, backend, revision=binding['revision'], object_keys=object_keys)
    if binding != expected or any(type(binding[k]) is not type(v) for k, v in expected.items()):
        raise ValueError('Artifact reader binding differs from committed authority.')
    return expected


@contextmanager
def open_bound_reader(
    domain: str,
    backend: str,
    binding: object,
    *,
    object_keys: Iterable[str],
    cache_root: Path,
) -> Iterator[ArtifactStorageBackend]:
    """Resolve a complete binding, never infer a destination from active state.

    Caller must own the runtime fence and pass the complete registry object
    set. The returned adapter is for read-only operations; purge admission
    requires its own lifecycle authorization.
    """
    expected = require_exact_binding(domain, backend, binding, object_keys=object_keys)
    if backend == 'local':
        row = require_local_profile(domain)
        if row.revision != expected['revision'] or row.verified_digest != expected['target_digest']:
            raise ValueError('Local profile changed.')
        with _reader_scope(domain, CommittedLocalStorage(Path(row.root_dir)), expected) as reader:
            yield reader
    else:
        with (
            open_committed_s3(
                domain,
                expected['revision'],
                cache_root=cache_root,
                expected_digest=expected['target_digest'],
                **({'retained_reader': True} if domain == 'report' else {}),
            ) as storage,
            _reader_scope(domain, storage, expected) as reader,
        ):
            yield reader


@contextmanager
def _reader_scope(
    domain: str, storage: ArtifactStorageBackend, identity: dict[str, Any]
) -> Iterator[ArtifactStorageBackend]:
    reader = _BoundReader(domain, storage, set(identity['object_keys']))
    try:
        yield reader
    finally:
        reader.close()


class _BoundReader:
    """Enforce the exact artifact object set, not merely a bucket prefix."""

    def __init__(self, domain: str, backend: ArtifactStorageBackend, keys: set[str]) -> None:
        self._domain = domain
        self._open = True
        self._backend = backend
        self.backend_name = backend.backend_name
        self._keys = keys

    def close(self) -> None:
        self._open = False

    def _key(self, key: str) -> str:
        require_runtime_lock(self._domain)
        if not self._open:
            raise RuntimeError('Artifact reader scope has closed.')
        if key not in self._keys:
            raise ValueError('Object is outside the committed artifact binding.')
        return key

    def build_download_path(self, object_key: str) -> Path:
        return self._backend.build_download_path(self._key(object_key))

    def exists(self, object_key: str) -> bool:
        return self._backend.exists(self._key(object_key))

    def stat(self, object_key: str) -> ArtifactStat:
        return self._backend.stat(self._key(object_key))

    def save_file(self, source_path: Path, object_key: str, **kwargs: Any) -> StoredArtifact:
        raise RuntimeError('Bound artifact reader is read-only.')

    def delete(self, object_key: str) -> None:
        raise RuntimeError('Bound artifact reader is read-only.')
