"""Bounded Development-only Archive transport migration (#5688).

Only the current admitted HTTPS destination is contacted. Historical data,
manifest and supplemental objects are verified before any registry update.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from flask import current_app
from sqlalchemy import select, text

from app.artifact_storage.runtime_lock import storage_operation
from app.artifact_storage.s3 import S3ArtifactStorage
from app.artifact_storage.service import build_artifact_storage_for_backend, build_storage_locator
from app.extensions.db import db
from app.models.archive import ACTIVE_ARCHIVE_STATUSES, ARCHIVE_STATUS_READY, ArchiveArtifact
from app.platform_operations.data_lifecycle.retention.service import _verify_stored_file

_MAX_ROWS = 250
_CHECKSUM = re.compile(r'[a-f0-9]{64}')
_SCOPE_KEYS = ('profile_name', 'backend', 's3_bucket', 's3_region', 's3_prefix')


def _deny() -> ValueError:
    return ValueError('Archive HTTPS migration scope or evidence is unqualified.')


def _origin(endpoint: object, scheme: str) -> str:
    if not isinstance(endpoint, str) or any(ord(char) <= 32 for char in endpoint):
        raise _deny()
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != scheme
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.port is None
        or endpoint != f'{scheme}://{parsed.netloc}'
    ):
        raise _deny()
    return parsed.netloc


def _target(old_endpoint: str) -> dict[str, object]:
    if (
        os.getenv('APP_ENV') != 'development'
        or current_app.config.get('APP_ENV') != 'development'
        or os.getenv('ARCHIVE_S3_CREDENTIAL_SOURCE') != 'openbao'
    ):
        raise _deny()
    target = build_storage_locator('archive')
    if (
        target['backend'] != 's3'
        or target['s3_force_path_style'] is not True
        or not target['s3_bucket']
        or not target['s3_prefix']
        or _origin(old_endpoint, 'http') != _origin(target['s3_endpoint_url'], 'https')
    ):
        raise _deny()
    ca = Path(os.getenv('AWS_CA_BUNDLE', ''))
    if not ca.is_absolute() or not ca.is_file():
        raise _deny()
    context = ssl.create_default_context(cafile=str(ca))
    if not context.get_ca_certs():
        raise _deny()
    return target


def _candidate_locator(locator: dict[str, object], target: dict[str, object], old_endpoint: str) -> dict[str, object]:
    if (
        locator.get('s3_endpoint_url') != old_endpoint
        or locator.get('s3_force_path_style') is not False
        or any(locator.get(key) != target.get(key) for key in _SCOPE_KEYS)
    ):
        raise _deny()
    return {
        **locator,
        's3_endpoint_url': target['s3_endpoint_url'],
        's3_force_path_style': True,
    }


def _object_evidence(row: ArchiveArtifact, prefix: str) -> list[tuple[str, int, str]]:
    if row.status != ARCHIVE_STATUS_READY or not row.is_verifiable:
        raise _deny()
    metadata = row.metadata_json or {}
    supplements = metadata.get('supplemental_artifacts', [])
    if not isinstance(supplements, list) or any(not isinstance(item, dict) for item in supplements):
        raise _deny()
    values = [
        (row.data_object_key, row.size_bytes, row.checksum_sha256),
        (row.manifest_object_key, row.manifest_size_bytes, row.manifest_checksum_sha256),
        *((item.get('object_key'), item.get('size_bytes'), item.get('checksum_sha256')) for item in supplements),
    ]
    result: list[tuple[str, int, str]] = []
    for key, size, checksum in values:
        if (
            not isinstance(key, str)
            or not key.startswith(prefix + '/')
            or any(part in ('', '.', '..') for part in key.split('/'))
            or '\\' in key
            or type(size) is not int
            or size < 0
            or not isinstance(checksum, str)
            or _CHECKSUM.fullmatch(checksum) is None
        ):
            raise _deny()
        result.append((key, size, checksum))
    if len({key for key, _, _ in result}) != len(result):
        raise _deny()
    return result


@storage_operation('archive')
def migrate_archive_https(
    *,
    old_endpoint: str,
    execute: bool = False,
    expected_count: int | None = None,
    expected_fingerprint: str | None = None,
    quiescent: bool = False,
) -> dict[str, object]:
    """Preview exact registry scope; execute only after offline operator approval."""
    try:
        target = _target(old_endpoint)
        if execute:
            if (
                not quiescent
                or expected_count is None
                or not 1 <= expected_count <= _MAX_ROWS
                or not expected_fingerprint
                or db.engine.dialect.name != 'postgresql'
            ):
                raise _deny()
            # Offline writer drain is mandatory. The table lock additionally
            # excludes concurrent registry writes; it cannot fence provider I/O.
            db.session.execute(text('LOCK TABLE archive_artifacts IN SHARE ROW EXCLUSIVE MODE NOWAIT'))
            if (
                db.session.scalar(
                    select(ArchiveArtifact.id).where(ArchiveArtifact.status.in_(ACTIVE_ARCHIVE_STATUSES)).limit(1)
                )
                is not None
            ):
                raise _deny()

        rows = db.session.scalars(
            select(ArchiveArtifact).where(ArchiveArtifact.storage_backend == 's3').order_by(ArchiveArtifact.id)
        ).all()
        candidates = []
        evidence = []
        prefix = str(target['s3_prefix'])
        for row in rows:
            metadata = row.metadata_json or {}
            locator = metadata.get('storage_locator')
            if not isinstance(locator, dict) or locator.get('s3_endpoint_url') != old_endpoint:
                continue
            if row.storage_binding is not None or 'https_locator_migration' in metadata:
                raise _deny()
            updated = _candidate_locator(locator, target, old_endpoint)
            objects = _object_evidence(row, prefix)
            candidates.append((row, locator, updated, objects))
            evidence.append(
                {
                    'id': row.id,
                    'updated_at': str(row.updated_at),
                    'metadata': metadata,
                    'status': row.status,
                    'objects': objects,
                }
            )
        count = len(candidates)
        if not 1 <= count <= _MAX_ROWS:
            raise _deny()
        fingerprint = hashlib.sha256(
            json.dumps({'target': target, 'rows': evidence}, sort_keys=True, separators=(',', ':')).encode()
        ).hexdigest()
        object_count = sum(len(objects) for _, _, _, objects in candidates)
        result: dict[str, object] = {
            'matched_count': count,
            'object_count': object_count,
            'fingerprint': fingerprint,
            'verified_objects': 0,
            'updated_count': 0,
            'dry_run': not execute,
        }
        if not execute:
            db.session.rollback()
            return result
        if count != expected_count or fingerprint != expected_fingerprint:
            raise _deny()

        backend = build_artifact_storage_for_backend('archive', 's3', locator=target)
        if not isinstance(backend, S3ArtifactStorage):
            raise _deny()
        # Temporary private cache only; no persistent artifact copy or output.
        with TemporaryDirectory(prefix='kaori-archive-https-') as directory:
            backend.cache_dir = Path(directory)
            for _, _, _, objects in candidates:
                for key, size, checksum in objects:
                    path = _verify_stored_file(
                        backend=backend, object_key=key, expected_size=size, expected_checksum=checksum
                    )
                    path.unlink()
        timestamp = datetime.now(UTC).isoformat()
        for row, original, updated, _ in candidates:
            row.metadata_json = {
                **(row.metadata_json or {}),
                'storage_locator': updated,
                'https_locator_migration': {
                    'schema_version': 1,
                    'previous_locator': original,
                    'verified_at': timestamp,
                    'scope_fingerprint': fingerprint,
                },
            }
        db.session.commit()
        result.update(verified_objects=object_count, updated_count=count)
        return result
    except Exception:
        db.session.rollback()
        # Do not expose provider exceptions, credentials or object contents.
        raise _deny() from None
