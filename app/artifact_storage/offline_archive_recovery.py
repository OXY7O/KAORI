"""Offline Archive object recovery from a protected native checkpoint catalog.

Invoke with python -m app.artifact_storage.offline_archive_recovery. No app
factory, database, Redis, runtime credential resolver or provider write API.
The independent recovery reader is provisioned externally with read-only
permission for the exact Archive bucket/prefix; it is never exported from DB.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from app.artifact_storage.s3 import S3ArtifactStorage, S3TransportOptions
from app.artifact_storage.transport_policy import https_origin

_MAX_INPUT = 16 * 1024 * 1024
_MAX_OBJECTS = 1000


def _private_file(path: Path, limit: int) -> bytes:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError('Recovery custody path is unqualified.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or not 0 < info.st_size <= limit
        ):
            raise ValueError('Owner-only recovery custody is required.')
        value = stream.read(limit + 1)
        if not 0 < len(value) <= limit:
            raise ValueError('Recovery input is unqualified.')
        return value


def _checkpoint_catalog(path: Path) -> dict[str, Any]:
    """Require the exact catalog entry from the protected v2 checkpoint inventory."""
    if path.name != 'archive-recovery-catalog.json':
        raise ValueError('Native Archive recovery catalog is required.')
    raw = _private_file(path, _MAX_INPUT)
    manifest = _private_file(path.parent / 'SHA256SUMS', 16384).decode('ascii')
    checkpoint_format = _private_file(path.parent / 'checkpoint-format', 128)
    entries: dict[str, str] = {}
    for line in manifest.splitlines():
        match = re.fullmatch(r'([a-f0-9]{64})  ([a-zA-Z0-9._-]+)', line)
        if match is None or match[2] in entries:
            raise ValueError('Recovery checkpoint checksum inventory is unqualified.')
        entries[match[2]] = match[1]
    if (
        checkpoint_format != b'native-server-v2\n'
        or entries.get('checkpoint-format') != hashlib.sha256(checkpoint_format).hexdigest()
        or entries.get(path.name) != hashlib.sha256(raw).hexdigest()
    ):
        raise ValueError('Archive recovery checkpoint checksum differs.')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Recovery catalog schema is unqualified.')
    return value


def _json_file(path: Path, limit: int = _MAX_INPUT) -> dict[str, Any]:
    value = json.loads(_private_file(path, limit))
    if not isinstance(value, dict):
        raise ValueError('Recovery input schema is unqualified.')
    return value


def _key(value: object, prefix: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 1024
        or '\\' in value
        or any(part in ('', '.', '..') for part in value.split('/'))
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
        or (prefix and not value.startswith(prefix + '/'))
    ):
        raise ValueError('Recovery object scope is unqualified.')
    return value


def _object(key: object, size: object, digest: object, prefix: str) -> tuple[str, int, str]:
    if type(size) is not int or size < 0 or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('Recovery content evidence is unqualified.')
    return _key(key, prefix), size, digest


def _select(catalog: dict[str, Any], archive_id: str) -> dict[str, Any]:
    if (
        type(catalog.get('schema_version')) is not int
        or catalog['schema_version'] != 1
        or not isinstance(catalog.get('archives'), list)
    ):
        raise ValueError('Recovery catalog is unqualified.')
    matches = [row for row in catalog['archives'] if isinstance(row, dict) and row.get('id') == archive_id]
    if len(matches) != 1 or not re.fullmatch(r'[a-f0-9-]{36}', archive_id):
        raise ValueError('Exact Archive identity is required.')
    return matches[0]


def _recovery_objects(row: dict[str, Any], prefix: str) -> list[tuple[str, int, str]]:
    if row.get('data_uri') != f's3:{row.get("data_key")}' or row.get('manifest_uri') != f's3:{row.get("manifest_key")}':
        raise ValueError('Recovery object URI differs from catalog.')
    objects = [
        _object(row.get('data_key'), row.get('data_size'), row.get('data_checksum'), prefix),
        _object(row.get('manifest_key'), row.get('manifest_size'), row.get('manifest_checksum'), prefix),
    ]
    supplements = row.get('supplements')
    if not isinstance(supplements, list) or len(supplements) > _MAX_OBJECTS - 2:
        raise ValueError('Recovery supplements are unqualified.')
    for item in supplements:
        if (
            not isinstance(item, dict)
            or item.get('storage_backend') != 's3'
            or item.get('uri') != f's3:{item.get("object_key")}'
        ):
            raise ValueError('Recovery supplement locator is unqualified.')
        objects.append(_object(item.get('object_key'), item.get('size_bytes'), item.get('checksum_sha256'), prefix))
    keys = {item[0] for item in objects}
    if len(keys) != len(objects):
        raise ValueError('Recovery object keys overlap.')
    return objects


def _require_recovery_binding(
    row: dict[str, Any], reader: dict[str, Any], target: dict[str, Any], keys: set[str]
) -> None:
    binding = row.get('binding')
    if binding is not None and (
        not isinstance(binding, dict)
        or binding.get('domain') != 'archive'
        or binding.get('backend') != 's3'
        or type(binding.get('schema_version')) is not int
        or binding['schema_version'] != 1
        or not isinstance(binding.get('object_keys'), list)
        or sorted(keys) != binding['object_keys']
        or not isinstance(binding.get('revision'), str)
        or not re.fullmatch(r'[a-f0-9]{32}', binding['revision'])
        or not isinstance(binding.get('target_digest'), str)
        or not re.fullmatch(r'[a-f0-9]{64}', binding['target_digest'])
    ):
        raise ValueError('Recovery binding is unqualified.')
    if binding is not None:
        trust = row.get('ca_sha256')
        if not isinstance(trust, str) or trust != reader['ca_sha256']:
            raise ValueError('Recovery trust differs from committed custody.')
        digest = hashlib.sha256(
            json.dumps(
                [
                    'archive',
                    binding['revision'],
                    target['endpoint_url'],
                    target['bucket'],
                    target['region'],
                    target['prefix'],
                    target['force_path_style'],
                    trust,
                ],
                separators=(',', ':'),
            ).encode()
        ).hexdigest()
        if digest != binding['target_digest']:
            raise ValueError('Recovery target differs from committed binding.')


def _profile(row: dict[str, Any], reader: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, int, str]]]:
    if row.get('backend') != 's3' or not isinstance(row.get('locator'), dict):
        raise ValueError('Offline S3 recovery requires an exact S3 Archive locator.')
    locator = row['locator']
    fields = {
        'endpoint_url': 's3_endpoint_url',
        'bucket': 's3_bucket',
        'region': 's3_region',
        'prefix': 's3_prefix',
        'force_path_style': 's3_force_path_style',
    }
    if locator.get('profile_name') != 'archive' or locator.get('backend') != 's3':
        raise ValueError('Archive-specific destination is required.')
    target = {name: locator.get(key) for name, key in fields.items()}
    if (
        set(reader) != {*fields, 'schema_version', 'domain', 'access_key_id', 'secret_access_key', 'ca_sha256'}
        or type(reader.get('schema_version')) is not int
        or reader['schema_version'] != 1
        or reader.get('domain') != 'archive'
        or any(type(reader[name]) is not type(value) or reader[name] != value for name, value in target.items())
        or any(not isinstance(target[name], str) for name in ('endpoint_url', 'bucket', 'region', 'prefix'))
        or type(target['force_path_style']) is not bool
        or any(
            not isinstance(reader[key], str)
            or not re.fullmatch(r'[!-~]{1,4096}', reader[key])
            or reader[key].startswith('enc:v1:')
            for key in ('access_key_id', 'secret_access_key')
        )
    ):
        raise ValueError('Independent Archive recovery reader does not match the catalog.')
    https_origin(target['endpoint_url'], endpoint=True)
    prefix = target['prefix']
    if prefix and _key(prefix, '') != prefix:
        raise ValueError('Recovery prefix is unqualified.')
    objects = _recovery_objects(row, prefix)
    _require_recovery_binding(row, reader, target, {item[0] for item in objects})
    return target, objects


def _download(storage: S3ArtifactStorage, evidence: tuple[str, int, str], root: Path) -> None:
    key, size, checksum = evidence
    if storage.stat(key).size_bytes != size:
        raise ValueError('Recovery object size differs.')
    # Bounded streaming avoids accepting an oversized replacement object.
    response = storage.client.get_object(Bucket=storage.bucket, Key=key)
    body = response['Body']
    digest = hashlib.sha256()
    count = 0
    target = root / key
    try:
        if response.get('ContentLength') != size:
            raise ValueError('Recovery object size differs.')
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                count += len(chunk)
                if count > size:
                    raise ValueError('Recovery object size differs.')
                digest.update(chunk)
                stream.write(chunk)
    finally:
        body.close()
    if count != size or digest.hexdigest() != checksum:
        raise ValueError('Recovery object checksum differs.')


def recover(
    catalog_path: Path, reader_path: Path, archive_id: str, output: Path, *, ca_path: Path | None = None
) -> int:
    """Recover verified object bytes into a new owner-only directory, never restore DB."""
    row = _select(_checkpoint_catalog(catalog_path), archive_id)
    reader = _json_file(reader_path, 16384)
    target, objects = _profile(row, reader)
    parent = output.parent
    info = parent.stat()
    if (
        not output.is_absolute()
        or parent.resolve(strict=True) != parent
        or output.exists()
        or output.is_symlink()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
        or sum(size for _, size, _ in objects) > shutil.disk_usage(parent).free
    ):
        raise ValueError('Private new recovery output and sufficient capacity are required.')
    expected_ca = reader['ca_sha256']
    if expected_ca == 'system' and ca_path is None:
        ca = None
    elif isinstance(expected_ca, str) and re.fullmatch(r'[a-f0-9]{64}', expected_ca) and ca_path is not None:
        ca = _private_file(ca_path, 1024 * 1024)
        if hashlib.sha256(ca).hexdigest() != expected_ca:
            raise ValueError('Independent recovery CA differs.')
    else:
        raise ValueError('Independent recovery CA is unqualified.')
    with TemporaryDirectory(prefix='.kaori-archive-recovery-', dir=parent) as temporary:
        work = Path(temporary)
        data = work / 'objects'
        data.mkdir(mode=0o700)
        bundle = work / 'ca.pem'
        if ca is not None:
            bundle.write_bytes(ca)
            bundle.chmod(0o600)
        storage = S3ArtifactStorage(
            **target,
            access_key_id=reader['access_key_id'],
            secret_access_key=reader['secret_access_key'],
            cache_dir=work / 'unused-cache',
            transport=S3TransportOptions(
                ca_bundle=str(bundle) if ca is not None else None,
                explicit_tls_trust=True,
                strict_profile=True,
            ),
        )
        try:
            for evidence in objects:
                _download(storage, evidence, data)
        finally:
            storage.client.close()
        manifest = json.loads((data / row['manifest_key']).read_text(encoding='utf-8'))
        if (
            not isinstance(manifest, dict)
            or manifest.get('archive_id') != archive_id
            or manifest.get('domain') != row.get('domain')
            or manifest.get('supplemental_artifacts') != row['supplements']
            or not isinstance(manifest.get('archive'), dict)
            or manifest['archive'].get('object_key') != row['data_key']
            or manifest['archive'].get('size_bytes') != row['data_size']
            or manifest['archive'].get('checksum') != {'algorithm': 'sha256', 'value': row['data_checksum']}
        ):
            raise ValueError('Recovered Archive manifest differs from the catalog.')
        # Parent is private; no provider credentials or CA are copied to output.
        if output.exists() or output.is_symlink():
            raise ValueError('Recovery output already exists.')
        data.rename(output)
    return len(objects)


def main() -> None:
    parser = argparse.ArgumentParser(description='Recover exact archived bytes before application database restore.')
    parser.add_argument('--catalog', required=True, type=Path)
    parser.add_argument('--reader', required=True, type=Path)
    parser.add_argument('--archive-id', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--ca', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        count = recover(args.catalog, args.reader, args.archive_id, args.output, ca_path=args.ca)
    except Exception:
        raise SystemExit(
            'ARCHIVE_OFFLINE_RECOVERY=FAIL; review private custody, exact scope and content evidence.'
        ) from None
    print(f'ARCHIVE_OFFLINE_RECOVERY=PASS; verified_objects={count}; database_unchanged=true')


if __name__ == '__main__':
    main()
