"""Exact bounded retained registry fingerprint and readback under the drain."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from app.artifact_storage import retained_readers as retained
from app.artifact_storage.artifact_binding import build_artifact_binding
from app.artifact_storage.binding_migration import _read_local_digest, _registry_rows
from app.artifact_storage.committed_adapter import open_committed_s3
from app.artifact_storage.database_cutover import require_custodied_generation
from app.artifact_storage.local_profile import CommittedLocalStorage, require_local_profile
from app.artifact_storage.runtime_lock import require_exclusive_runtime_lock


def bound_estate_fingerprint(domain: str, *, readback: bool = False) -> str:
    """All retained rows must have exact, typed bindings; no sampling or repin.

    Exclude mutable timestamps: initial binding persistence itself changes
    updated_at. Fingerprint includes registry identity/status, size/checksum,
    locator and exact committed binding. Readback uses each historical revision.
    """
    require_exclusive_runtime_lock(domain)
    entries: list[dict[str, Any]] = []
    total = 0
    with TemporaryDirectory(prefix='kaori-transition-estate-') as directory:
        cache = Path(directory)
        for row in _registry_rows(domain):
            binding = row.storage_binding
            if not isinstance(binding, dict) or not isinstance(binding.get('revision'), str):
                raise ValueError('Retained artifact is missing exact storage binding.')
            backend = binding.get('backend')
            revision = binding['revision']
            if backend == 'local':
                target = require_local_profile(domain)
                prefix = ''
                locator = {'profile_name': domain, 'backend': 'local', 'local_root': target.root_dir}
            elif backend == 's3':
                target = (
                    require_custodied_generation(domain, revision, retained_reader=True)
                    if domain == 'report'
                    else require_custodied_generation(domain, revision)
                )
                prefix = target.prefix
                locator = retained._locator(target, domain)
            else:
                raise ValueError('Retained artifact backend is unqualified.')
            objects: list[tuple[str, int, str | None]]
            if domain == 'report':
                if not row.file_path or not row.file_path.startswith(backend + ':'):
                    raise ValueError('Retained Report URI differs from binding.')
                items = retained._report_inventory(prefix, backend, rows=[row])
                if len(items) != 1:
                    raise ValueError('Retained Report inventory is unqualified.')
                item = items[0]
                objects = [(item['key'], item['size'], None)]
            elif domain == 'archive':
                items = retained._archive_inventory(locator, prefix, backend, rows=[row])
                if len(items) != 1:
                    raise ValueError('Retained Archive inventory is unqualified.')
                objects = items[0]['objects']
            else:
                raise ValueError('Unsupported storage domain.')
            expected = build_artifact_binding(
                domain, backend, revision=revision, object_keys=[obj[0] for obj in objects]
            )
            if binding != expected or any(type(binding[key]) is not type(value) for key, value in expected.items()):
                raise ValueError('Retained artifact binding differs.')
            total += len(objects)
            if total > retained._MAX_OBJECTS:
                raise ValueError('Retained estate exceeds bounded object qualification.')
            if readback:
                if backend == 'local':
                    storage = CommittedLocalStorage(Path(target.root_dir))
                    for key, size, checksum in objects:
                        observed = _read_local_digest(storage, key, size)
                        if checksum is not None and observed != checksum:
                            raise ValueError('Retained Local content differs.')
                else:
                    with open_committed_s3(
                        domain,
                        revision,
                        cache_root=cache,
                        expected_digest=expected['target_digest'],
                        **({'retained_reader': True} if domain == 'report' else {}),
                    ) as storage:
                        for key, size, checksum in objects:
                            observed = retained._read_digest(storage, key, size)
                            if checksum is not None and observed != checksum:
                                raise ValueError('Retained S3 content differs.')
            entries.append(
                {'id': row.id, 'status': row.status, 'binding': expected, 'objects': objects, 'locator': locator}
            )
    return hashlib.sha256(json.dumps([domain, entries], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
