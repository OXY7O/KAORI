"""Read-only retained S3 reference qualification before coordinated cutover.

This does not admit a runtime reader, rewrite locators, select a backend,
publish active readiness, or authorize cleanup. The eventual transition must
recheck the returned exact estate fingerprint under its writer-drain fence.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from flask import current_app
from sqlalchemy import or_, select

from app.artifact_storage.database_cutover import (
    _qualified_pair,
    materialize_candidate_ca,
    qualification_digest,
    require_verified_committed_generation,
)
from app.artifact_storage.s3 import S3ArtifactStorage
from app.config.storage_helpers import select_storage_credential_source
from app.extensions.db import db
from app.models.archive import ARCHIVE_STATUS_EXPIRED, ArchiveArtifact
from app.models.report import Report

_MAX_ROWS = 250
_MAX_OBJECTS = 1000
_CHECKSUM = re.compile(r'[a-f0-9]{64}')


def _deny() -> ValueError:
    return ValueError('Retained storage reference or evidence is unqualified.')


def _key(value: object, prefix: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or '\\' in value
        or any(part in ('', '.', '..') for part in value.split('/'))
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or (prefix and not value.startswith(prefix + '/'))
    ):
        raise _deny()
    return value


def _size(value: object) -> int:
    if type(value) is not int or value < 0:
        raise _deny()
    return value


def _checksum(value: object) -> str:
    if not isinstance(value, str) or _CHECKSUM.fullmatch(value) is None:
        raise _deny()
    return value


def _locator(row: Any, domain: str) -> dict[str, object]:
    return {
        'profile_name': domain, 'backend': 's3', 's3_bucket': row.bucket,
        's3_region': row.region, 's3_endpoint_url': row.endpoint_url,
        's3_prefix': row.prefix, 's3_force_path_style': row.force_path_style,
    }


def _match_locator(actual: object, expected: dict[str, object]) -> None:
    if not isinstance(actual, dict) or any(
        key not in actual or type(actual[key]) is not type(value) or actual[key] != value
        for key, value in expected.items()
    ):
        raise _deny()


def _report_inventory(prefix: str) -> list[dict[str, Any]]:
    rows = db.session.scalars(
        select(Report).where(Report.file_path.is_not(None), Report.file_path != '')
        .order_by(Report.id).limit(_MAX_ROWS + 1).execution_options(populate_existing=True)
    ).all()
    if len(rows) > _MAX_ROWS:
        raise _deny()
    result = []
    for row in rows:
        uri = row.file_path or ''
        if uri.startswith('local:'):
            _key(uri[6:], '')
            continue
        if not uri.startswith('s3:'):
            raise _deny()
        result.append({
            'id': row.id, 'updated_at': str(row.updated_at), 'status': row.status,
            'key': _key(uri[3:], prefix), 'size': _size(row.file_size_bytes),
        })
    return result


def _archive_inventory(expected: dict[str, object], prefix: str) -> list[dict[str, Any]]:
    rows = db.session.scalars(
        select(ArchiveArtifact).where(or_(
            ArchiveArtifact.storage_backend == 's3',
            ArchiveArtifact.data_uri.like('s3:%'),
            ArchiveArtifact.manifest_uri.like('s3:%'),
        )).order_by(ArchiveArtifact.id).limit(_MAX_ROWS + 1).execution_options(populate_existing=True)
    ).all()
    if len(rows) > _MAX_ROWS:
        raise _deny()
    result = []
    count = 0
    for row in rows:
        if row.status == ARCHIVE_STATUS_EXPIRED and row.purged_at is not None:
            continue
        if row.storage_backend != 's3' or not row.is_verifiable:
            raise _deny()
        metadata = row.metadata_json or {}
        _match_locator(metadata.get('storage_locator'), expected)
        supplements = metadata.get('supplemental_artifacts', [])
        if not isinstance(supplements, list) or any(not isinstance(item, dict) for item in supplements):
            raise _deny()
        if row.data_uri != f's3:{row.data_object_key}' or row.manifest_uri != f's3:{row.manifest_object_key}':
            raise _deny()
        values = [
            (row.data_object_key, row.size_bytes, row.checksum_sha256),
            (row.manifest_object_key, row.manifest_size_bytes, row.manifest_checksum_sha256),
            *((item.get('object_key'), item.get('size_bytes'), item.get('checksum_sha256')) for item in supplements),
        ]
        objects = [(_key(key, prefix), _size(size), _checksum(checksum)) for key, size, checksum in values]
        if len({key for key, _, _ in objects}) != len(objects):
            raise _deny()
        count += len(objects)
        if count > _MAX_OBJECTS:
            raise _deny()
        result.append({
            'id': row.id, 'updated_at': str(row.updated_at), 'status': row.status,
            'locator': metadata['storage_locator'], 'objects': objects,
        })
    return result


def _fingerprint(domain: str, revision: str, digest: str, inventory: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(
        [domain, revision, digest, inventory], sort_keys=True, separators=(',', ':'),
    ).encode()).hexdigest()


def _read_digest(backend: S3ArtifactStorage, key: str, size: int) -> str:
    if backend.stat(key).size_bytes != size:
        raise _deny()
    path = backend.build_download_path(key)
    try:
        digest = hashlib.sha256()
        actual = 0
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                actual += len(chunk)
                if actual > size:
                    raise _deny()
                digest.update(chunk)
        if actual != size:
            raise _deny()
        return digest.hexdigest()
    finally:
        path.unlink(missing_ok=True)


@contextmanager
def _candidate_reader(domain: str, revision: str, directory: Path) -> Iterator[S3ArtifactStorage]:
    row = require_verified_committed_generation(domain, revision, secrets=True)
    access_key, secret_key = _qualified_pair(domain, row)
    if not access_key or not secret_key:
        raise _deny()
    backend = S3ArtifactStorage(
        bucket=row.bucket, region=row.region, endpoint_url=row.endpoint_url,
        prefix=row.prefix, force_path_style=row.force_path_style,
        access_key_id=access_key, secret_access_key=secret_key,
        cache_dir=directory / 'candidate-cache',
        ca_bundle=materialize_candidate_ca(domain, row, directory),
        explicit_tls_trust=True,
    )
    try:
        yield backend
    finally:
        backend.client.close()


def _legacy_report_reader(row: Any, directory: Path) -> S3ArtifactStorage:
    from app.reports.storage.s3 import build_s3_report_storage

    # A historical Report URI has no destination or checksum. Only compare
    # against the exact existing reader; never assume a candidate's key match
    # proves continuity or let the SDK resolve an ambient identity.
    if qualification_digest('report', row) != row.approved_target_digest:
        raise _deny()
    source = select_storage_credential_source('report', current_app.config, os.environ)
    if source == 'env':
        for key in ('REPORT_S3_ACCESS_KEY_ID', 'REPORT_S3_SECRET_ACCESS_KEY'):
            if not os.getenv(key) or current_app.config.get(key) != os.getenv(key):
                raise _deny()
    elif source not in {'openbao', 'database'}:
        raise _deny()
    backend = build_s3_report_storage()
    backend.cache_dir = directory / 'legacy-cache'
    return backend


def qualify_retained_s3_references(domain: str, revision: str) -> dict[str, object]:
    """Bounded exact content proof for the full selected S3 reference estate.

    Zero retained references are a valid empty preflight, not an admission.
    More than the bounded scope is rejected, never silently sampled.
    """
    row = require_verified_committed_generation(domain, revision)
    digest = row.approved_target_digest
    expected = _locator(row, domain)
    prefix = row.prefix
    if domain == 'report':
        inventory = _report_inventory(prefix)
    elif domain == 'archive':
        inventory = _archive_inventory(expected, prefix)
    else:
        raise _deny()
    fingerprint = _fingerprint(domain, revision, digest, inventory)
    verified_objects = 0
    with TemporaryDirectory(prefix='kaori-retained-s3-') as temporary:
        directory = Path(temporary)
        if inventory:
            with _candidate_reader(domain, revision, directory) as candidate:
                if domain == 'report':
                    legacy = _legacy_report_reader(row, directory)
                    try:
                        for reference in inventory:
                            key, size = reference['key'], reference['size']
                            if _read_digest(legacy, key, size) != _read_digest(candidate, key, size):
                                raise _deny()
                            verified_objects += 1
                    finally:
                        legacy.client.close()
                else:
                    for reference in inventory:
                        for key, size, checksum in reference['objects']:
                            if _read_digest(candidate, key, size) != checksum:
                                raise _deny()
                            verified_objects += 1
    refreshed = require_verified_committed_generation(domain, revision)
    after = _report_inventory(prefix) if domain == 'report' else _archive_inventory(expected, prefix)
    if refreshed.approved_target_digest != digest or _fingerprint(domain, revision, digest, after) != fingerprint:
        raise _deny()
    return {
        'domain': domain, 'revision': revision, 'target_digest': digest,
        'estate_fingerprint': fingerprint, 'reference_count': len(inventory),
        'verified_objects': verified_objects, 'qualification_only': True,
    }
