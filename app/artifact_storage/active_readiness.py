"""Exact committed readiness identity and canonical strong worker verification.

Readiness pages consume committed shared evidence only. The legacy-only
operation guard still denies committed operations until full admission.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.artifact_storage.base import ArtifactStorageBackend
from app.artifact_storage.committed_adapter import open_committed_s3
from app.artifact_storage.database_cutover import require_custodied_generation
from app.artifact_storage.local_profile import CommittedLocalStorage, require_local_profile
from app.artifact_storage.report_operations import ReportStorageOperationsUnavailable, require_report_operations
from app.artifact_storage.runtime_lock import StorageRuntimeBusy, runtime_selection
from app.artifact_storage.runtime_state import RuntimeSelection, StorageRuntimeFenced


def _profile(domain: str, selection: RuntimeSelection) -> tuple[str, str, str]:
    if selection.source != 'committed':
        raise ValueError('Committed storage selection is required.')
    if selection.backend == 'local' and selection.revision is None:
        profile = require_local_profile(domain)
        if selection.target_digest is not None and profile.verified_digest != selection.target_digest:
            raise ValueError('Committed Local identity differs from activation receipt.')
        return 'local', profile.revision, profile.verified_digest
    if selection.backend == 's3' and selection.revision is not None:
        profile = require_custodied_generation(domain, selection.revision)
        if selection.target_digest is not None and profile.approved_target_digest != selection.target_digest:
            raise ValueError('Committed S3 identity differs from activation receipt.')
        return 's3', profile.revision, profile.approved_target_digest
    raise ValueError('Committed storage selection is unqualified.')


def committed_fingerprint(domain: str, selection: RuntimeSelection, backend_name: str) -> str:
    backend, revision, digest = _profile(domain, selection)
    if backend != backend_name:
        raise ValueError('Requested readiness backend differs from active authority.')
    return hashlib.sha256(
        json.dumps(
            ['committed-readiness-v1', domain, backend, revision, digest, selection.epoch],
            separators=(',', ':'),
        ).encode()
    ).hexdigest()[:16]


def _status(backend: str, verified: bool, *, fenced: bool = False) -> dict[str, Any]:
    return {
        'backend': backend,
        'label': 'Local filesystem' if backend == 'local' else 'S3-compatible storage',
        'configured': not fenced,
        'reachable': verified,
        'available': verified,
        'read_available': verified,
        'write_available': verified,
        'write_verification_required': not verified,
        'state': 'ready' if verified else 'unavailable',
        'status': 'Connected' if verified else 'Needs Review',
        'tone': 'green' if verified else 'amber',
        'icon': 'check-circle' if verified else 'circle-alert',
        'title': 'Committed Report Storage Verified' if verified else 'Committed Report Storage Not Admitted',
        'description': 'Exact committed worker verification is required for artifact writes.',
        'action_label': 'Verify Storage',
    }


def committed_report_status(
    selection: RuntimeSelection,
    backend_name: str,
    *,
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Never probe an ENV adapter or promote a candidate receipt to active readiness."""

    if selection.source == 'fenced':
        if expected_fingerprint is not None:
            raise RuntimeError('Storage runtime transition is fenced.')
        return _status(backend_name, False, fenced=True)
    try:
        fingerprint = committed_fingerprint('report', selection, backend_name)
    except (OSError, ValueError, RuntimeError):
        if expected_fingerprint is not None:
            raise
        return _status(backend_name, False)
    if expected_fingerprint is not None and expected_fingerprint != fingerprint:
        raise RuntimeError('Committed storage readiness identity changed.')
    try:
        status = require_report_operations().get_shared_status(backend_name)
    except (
        RedisError,
        SQLAlchemyError,
        OSError,
        ValueError,
        StorageRuntimeBusy,
        StorageRuntimeFenced,
        ReportStorageOperationsUnavailable,
    ):
        return _status(backend_name, False)
    if (
        status is not None
        and status.get('config_fingerprint') == fingerprint
        and status.get('source') in {'manual_verification', 'periodic'}
        and status.get('readback_verified') is True
        and status.get('cleanup_confirmed') is True
        and status.get('write_available') is True
        and status.get('read_available') is True
        and status.get('available') is True
        and status.get('state') == 'ready'
    ):
        return status
    return {**_status(backend_name, False), 'config_fingerprint': fingerprint}


@contextmanager
def _open_probe(selection: RuntimeSelection, cache_root: Path) -> Iterator[ArtifactStorageBackend]:
    backend, revision, digest = _profile('report', selection)
    if backend == 'local':
        profile = require_local_profile('report')
        if (profile.revision, profile.verified_digest) != (revision, digest):
            raise ValueError('Committed Local identity changed.')
        yield CommittedLocalStorage(Path(profile.root_dir))
    else:
        with open_committed_s3(
            'report',
            revision,
            expected_digest=digest,
            writable=True,
            cache_root=cache_root,
        ) as storage:
            yield storage


def verify_committed_report_readiness(
    *, publish_readiness: bool = True, source: str = 'manual_verification'
) -> dict[str, Any]:
    """Reuse strong Report verification and existing shared evidence publication."""
    operations = require_report_operations()

    if source not in {'manual_verification', 'periodic'}:
        raise ValueError('Committed readiness source is unqualified.')
    selection = runtime_selection('report')
    backend, _, _ = _profile('report', selection)
    fingerprint = committed_fingerprint('report', selection, backend)
    try:
        with TemporaryDirectory(prefix='kaori-committed-report-probe-') as directory:
            with _open_probe(selection, Path(directory)) as storage:
                result = operations.verify_backend(storage, backend, require_readback=True)
        if (
            not all(result.get(key) is True for key in ('verified', 'readback_verified', 'cleanup_confirmed'))
            or runtime_selection('report') != selection
            or committed_fingerprint('report', selection, backend) != fingerprint
        ):
            raise RuntimeError('Committed Report verification proof is incomplete.')
        if publish_readiness:
            status = {
                **_status(backend, True),
                'readback_verified': True,
                'cleanup_confirmed': True,
            }
            readiness = operations.publish_shared_status(
                status,
                source=source,
                expected_fingerprint=fingerprint,
            )
            operations.require_published_status(readiness, expected_fingerprint=fingerprint, expected_source=source)
            return {**result, 'readiness': readiness}
        return result
    except Exception:
        if publish_readiness and committed_fingerprint('report', selection, backend) == fingerprint:
            operations.publish_shared_status(
                _status(backend, False),
                source='manual_verification_failure',
                expected_fingerprint=fingerprint,
            )
        raise


def renew_committed_report_readiness() -> dict[str, Any]:
    """Canonical worker-only readiness; committed Local can initialize an absent snapshot."""
    from app.artifact_storage.runtime_lock import storage_runtime_lock

    with storage_runtime_lock('report'):
        selection = runtime_selection('report')
        backend, _, _ = _profile('report', selection)
        fingerprint = committed_fingerprint('report', selection, backend)
        previous = require_report_operations().get_shared_status(backend, allow_stale=True)
        if previous is None:
            # Local has no external credentials or outbound trust. An exact
            # committed profile can be probed after first boot or cache loss.
            if backend != 'local':
                return _status(backend, False)
        elif (
            previous.get('config_fingerprint') != fingerprint
            or previous.get('source') not in {'manual_verification', 'periodic'}
            or previous.get('write_available') is not True
            or previous.get('readback_verified') is not True
            or previous.get('cleanup_confirmed') is not True
        ):
            return _status(backend, False)
        # The existing worker monitor owns this probe; no web request writes.
        return verify_committed_report_readiness(source='periodic')['readiness']
