"""Strict non-secret Report candidate config; called before Compose interpolation."""
from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

KEYS = frozenset({
    'REPORT_OPENBAO_PROVIDER_ID', 'REPORT_OPENBAO_VERSION', 'REPORT_OPENBAO_ROLE_ID',
    'REPORT_S3_BUCKET', 'REPORT_S3_REGION', 'REPORT_S3_ENDPOINT_URL',
    'REPORT_S3_PREFIX', 'REPORT_S3_FORCE_PATH_STYLE', 'ARCHIVE_S3_BUCKET',
})


OPTIONAL_KEYS = frozenset({'REPORT_S3_CA_MODE'})


def parse_candidate(raw: str) -> dict[str, str]:
    if len(raw) > 8192 or not raw.isascii():
        raise ValueError('Unqualified candidate settings')
    values: dict[str, str] = {}
    for line in raw.splitlines():
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if (not sep or key not in (KEYS | OPTIONAL_KEYS) or key in values
                or not re.fullmatch(r'[A-Za-z0-9._:/-]*', value)):
            raise ValueError('Unqualified candidate assignment')
        values[key] = value
    if not KEYS <= values.keys():
        raise ValueError('Incomplete candidate settings')
    for key in ('REPORT_OPENBAO_PROVIDER_ID', 'REPORT_OPENBAO_VERSION'):
        if not re.fullmatch(r'[1-9][0-9]{0,9}', values[key]) or int(values[key]) > 2147483647:
            raise ValueError('Unqualified exact selector')
    if values['REPORT_OPENBAO_VERSION'] != '1' or values['ARCHIVE_S3_BUCKET']:
        raise ValueError('Fresh Report-only candidate required')
    if not re.fullmatch(r'[A-Za-z0-9-]{1,255}', values['REPORT_OPENBAO_ROLE_ID']):
        raise ValueError('Unqualified RoleID')
    if not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', values['REPORT_S3_BUCKET']):
        raise ValueError('Unqualified bucket')
    if not re.fullmatch(r'[a-z0-9-]{1,64}', values['REPORT_S3_REGION']):
        raise ValueError('Unqualified region')
    prefix = values['REPORT_S3_PREFIX']
    if not prefix or prefix.startswith('/') or any(p in ('', '.', '..') for p in prefix.split('/')):
        raise ValueError('Unqualified object prefix')
    endpoint = values['REPORT_S3_ENDPOINT_URL']
    if endpoint:
        url = urlsplit(endpoint)
        if url.scheme != 'https' or not url.hostname or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment:
            raise ValueError('Approved HTTPS endpoint required')
        if url.port is not None and not 1 <= url.port <= 65535:
            raise ValueError('Unqualified endpoint port')
    if values['REPORT_S3_FORCE_PATH_STYLE'] not in ('true', 'false'):
        raise ValueError('Unqualified path style')
    if values.get('REPORT_S3_CA_MODE', 'system') not in ('system', 'private-ca'):
        raise ValueError('Unqualified S3 trust mode')
    if values.get('REPORT_S3_CA_MODE') == 'private-ca' and not endpoint:
        raise ValueError('Private CA requires an explicit HTTPS endpoint')
    return values


def parse_archive_candidate(raw: str) -> dict[str, str]:
    """Reuse the existing storage selector rules without accepting Report settings."""
    if len(raw) > 8192 or not raw.isascii():
        raise ValueError('Unqualified Archive candidate settings')
    translated = []
    for line in raw.splitlines():
        if not line or line.startswith('#'):
            continue
        if not line.startswith('ARCHIVE_') or line.startswith('ARCHIVE_STORAGE_BACKEND='):
            raise ValueError('Archive candidate accepts only independent selectors')
        translated.append('REPORT_' + line.removeprefix('ARCHIVE_'))
    values = parse_candidate('\n'.join(translated) + '\nARCHIVE_S3_BUCKET=\n')
    if values['REPORT_OPENBAO_ROLE_ID'] != 'kaori-archive-reader-jwt' or not values['REPORT_S3_ENDPOINT_URL']:
        raise ValueError('Exact Archive JWT reader and explicit independent HTTPS endpoint required')
    return {'ARCHIVE_' + key.removeprefix('REPORT_'): value for key, value in values.items()
            if key.startswith('REPORT_')}


def trust_identity(values: dict[str, str], path: Path) -> str:
    if values.get('REPORT_S3_CA_MODE', 'system') == 'system':
        if os.path.lexists(path):
            raise ValueError('Unexpected private CA in system trust mode')
        return 'system'
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError('Noncanonical CA input')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o644 or not 0 < info.st_size <= 1048576):
            raise ValueError('Unqualified public CA file')
        raw = handle.read(1048577)
    return ca_bundle_identity(raw)


def ca_bundle_identity(raw: bytes) -> str:
    if len(raw) > 1048576 or not re.fullmatch(
            rb'\s*(?:-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----\s*)+', raw):
        raise ValueError('Only public PEM certificates are admitted')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=raw.decode('ascii'))
    if not context.get_ca_certs():
        raise ValueError('No CA certificates admitted')
    return 'private-ca:' + hashlib.sha256(raw).hexdigest()


# The active profile uses the existing portable app.env and checkpoint hash.
# Only public identity digests and non-secret selectors are persisted.
CONSUMERS = ('web', 'maintenance-worker', 'reports-worker')
READER_KEYS = {name: 'KAORI_REPORT_NATIVE_' + name.upper().replace('-', '_') + '_PUBLIC_SHA256'
               for name in CONSUMERS}
ACTIVE_KEYS = {
    'KAORI_REPORT_NATIVE_ACTIVE', 'KAORI_REPORT_NATIVE_CLUSTER_ID', 'KAORI_REPORT_NATIVE_S3_CA',
    'REPORT_OPENBAO_SECRET_ID_FILE', 'REPORT_S3_CA_BUNDLE', 'REPORT_S3_CREDENTIAL_SOURCE',
    'REPORT_S3_CA_MODE',
    *READER_KEYS.values(),
}
ACTIVE_SCHEMA = 'kaori.report.native-active.v1'
ARCHIVE_CONSUMERS = ('web', 'maintenance-worker')
ARCHIVE_READER_KEYS = {name: 'KAORI_ARCHIVE_NATIVE_' + name.upper().replace('-', '_') + '_PUBLIC_SHA256'
                       for name in ARCHIVE_CONSUMERS}
ARCHIVE_KEYS = frozenset('ARCHIVE_' + key.removeprefix('REPORT_') for key in KEYS if key.startswith('REPORT_'))
ARCHIVE_ACTIVE_KEYS = {
    'KAORI_ARCHIVE_NATIVE_ACTIVE', 'KAORI_ARCHIVE_NATIVE_CLUSTER_ID', 'KAORI_ARCHIVE_NATIVE_S3_CA',
    'ARCHIVE_OPENBAO_SECRET_ID_FILE', 'ARCHIVE_S3_CA_BUNDLE', 'ARCHIVE_S3_CREDENTIAL_SOURCE',
    'ARCHIVE_S3_CA_MODE', *ARCHIVE_READER_KEYS.values(),
}


def app_assignments(raw: str) -> dict[str, str]:
    if len(raw) > 262144 or '\x00' in raw or '\r' in raw:
        raise ValueError('Unqualified application profile')
    values: dict[str, str] = {}
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        name, sep, value = line.partition('=')
        if not sep or not re.fullmatch(r'[A-Z][A-Z0-9_]*', name) or name in values:
            raise ValueError('Unqualified or duplicate application assignment')
        values[name] = value
    return values


def public_identity(path: Path, owner: int) -> str:
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError('Noncanonical reader path')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 8192):
            raise ValueError('Unqualified private reader identity')
        raw = stream.read(8193)
    if len(raw) > 8192 or not raw.startswith(b'-----BEGIN PRIVATE KEY-----'):
        raise ValueError('Unqualified reader identity format')
    result = subprocess.run(
        ['openssl', 'pkey', '-in', '/dev/stdin', '-passin', 'pass:', '-pubout', '-outform', 'DER'],
        input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=5,
    )
    if result.returncode or not result.stdout:
        raise ValueError('Unqualified reader public identity')
    return hashlib.sha256(result.stdout).hexdigest()


def active_authority(raw: str, readers: Path, ca: Path, owner: int) -> dict[str, object]:
    values = app_assignments(raw)
    if (values.get('KAORI_REPORT_NATIVE_ACTIVE') != 'true' or values.get('REPORT_STORAGE_BACKEND') != 's3'
            or values.get('REPORT_S3_CREDENTIAL_SOURCE') != 'openbao'
            or values.get('REPORT_OPENBAO_SECRET_ID_FILE') != '/run/kaori/report-openbao/secret-id'
            or values.get('REPORT_OPENBAO_ROLE_ID') != 'kaori-report-reader-jwt'
            or values.get('AWS_CA_BUNDLE') or values.get('REPORT_S3_ACCESS_KEY_ID')
            or values.get('REPORT_S3_SECRET_ACCESS_KEY')):
        raise ValueError('Unqualified active Report profile')
    cluster = values['KAORI_REPORT_NATIVE_CLUSTER_ID']
    if str(UUID(cluster)) != cluster:
        raise ValueError('Unqualified active cluster')
    if values.get('ARCHIVE_STORAGE_BACKEND') == 's3':
        if (values.get('KAORI_ARCHIVE_NATIVE_ACTIVE') != 'true'
                or values.get('KAORI_ARCHIVE_NATIVE_CLUSTER_ID') != cluster
                or values.get('ARCHIVE_S3_CREDENTIAL_SOURCE') != 'openbao'
                or values.get('ARCHIVE_S3_BUCKET') in ('', values['REPORT_S3_BUCKET'])):
            raise ValueError('Independent Archive active profile required')
    elif values.get('ARCHIVE_STORAGE_BACKEND') != 'local' or values.get('ARCHIVE_S3_BUCKET'):
        raise ValueError('Unqualified Archive profile')
    # Keep the committed Report authority schema stable: its empty Archive
    # selector is the original candidate fence, not Archive runtime authority.
    candidate = parse_candidate(''.join(f'{key}={values[key]}\n' for key in sorted(KEYS - {'ARCHIVE_S3_BUCKET'})) +
                                f"ARCHIVE_S3_BUCKET=\nREPORT_S3_CA_MODE={values['REPORT_S3_CA_MODE']}\n")
    trust = trust_identity(candidate, ca)
    if trust != 'system' and ca.stat().st_size > 16384:
        raise ValueError('Active Report public CA exceeds authority-file bound')
    expected_ca = '' if trust == 'system' else '/run/kaori/report-active/s3-ca.crt'
    if values.get('KAORI_REPORT_NATIVE_S3_CA') != trust or values.get('REPORT_S3_CA_BUNDLE') != expected_ca:
        raise ValueError('Active Report trust identity differs')
    digests = {name: public_identity(readers / (name + '.secret-id'), owner) for name in CONSUMERS}
    if len(set(digests.values())) != len(CONSUMERS) or any(values.get(READER_KEYS[name]) != digest
                                                        for name, digest in digests.items()):
        raise ValueError('Active reader identity differs')
    return {'schema': ACTIVE_SCHEMA, 'cluster_id': cluster, 'settings': candidate,
            'readers': digests, 'trust': trust}


def build_active_profile(raw: str, candidate: dict[str, str], cluster: str, readers: Path, owner: int) -> str:
    values = app_assignments(raw)
    if (values.get('REPORT_STORAGE_BACKEND') != 'local' or values.get('ARCHIVE_STORAGE_BACKEND') != 'local'
            or values.get('ARCHIVE_S3_BUCKET') or any(key in values for key in ACTIVE_KEYS)
            or any(key.startswith('REPORT_OPENBAO_') for key in values)
            or candidate['REPORT_OPENBAO_ROLE_ID'] != 'kaori-report-reader-jwt'):
        raise ValueError('Virgin Local Report profile required')
    trust = trust_identity(candidate, readers / 's3-ca.crt')
    updates = {**candidate, 'REPORT_S3_CA_MODE': candidate.get('REPORT_S3_CA_MODE', 'system'),
               'REPORT_STORAGE_BACKEND': 's3', 'REPORT_S3_CREDENTIAL_SOURCE': 'openbao',
               'REPORT_OPENBAO_SECRET_ID_FILE': '/run/kaori/report-openbao/secret-id',
               'REPORT_S3_CA_BUNDLE': '' if trust == 'system' else '/run/kaori/report-active/s3-ca.crt',
               'KAORI_REPORT_NATIVE_ACTIVE': 'true', 'KAORI_REPORT_NATIVE_CLUSTER_ID': cluster,
               'KAORI_REPORT_NATIVE_S3_CA': trust}
    updates.update({key: public_identity(readers / (name + '.secret-id'), owner)
                    for name, key in READER_KEYS.items()})
    lines = [line for line in raw.splitlines() if line.partition('=')[0] not in updates]
    result = '\n'.join(lines) + '\n' + ''.join(f'{k}={v}\n' for k, v in sorted(updates.items()))
    active_authority(result, readers, readers / 's3-ca.crt', owner)
    return result


def archive_active_authority(raw: str, readers: Path, ca: Path, owner: int) -> dict[str, object]:
    values = app_assignments(raw)
    if (values.get('KAORI_ARCHIVE_NATIVE_ACTIVE') != 'true' or values.get('ARCHIVE_STORAGE_BACKEND') != 's3'
            or values.get('ARCHIVE_S3_CREDENTIAL_SOURCE') != 'openbao'
            or values.get('ARCHIVE_OPENBAO_SECRET_ID_FILE') != '/run/kaori/archive-openbao/secret-id'
            or values.get('ARCHIVE_OPENBAO_ROLE_ID') != 'kaori-archive-reader-jwt'
            or values.get('AWS_CA_BUNDLE') or values.get('ARCHIVE_S3_ACCESS_KEY_ID')
            or values.get('ARCHIVE_S3_SECRET_ACCESS_KEY')):
        raise ValueError('Unqualified active Archive profile')
    cluster = values['KAORI_ARCHIVE_NATIVE_CLUSTER_ID']
    if str(UUID(cluster)) != cluster:
        raise ValueError('Unqualified Archive cluster')
    candidate = parse_archive_candidate(''.join(f'{key}={values[key]}\n' for key in sorted(ARCHIVE_KEYS)) +
                                        f"ARCHIVE_S3_CA_MODE={values['ARCHIVE_S3_CA_MODE']}\n")
    if values.get('REPORT_STORAGE_BACKEND') == 's3':
        if (values.get('KAORI_REPORT_NATIVE_ACTIVE') != 'true'
                or values.get('KAORI_REPORT_NATIVE_CLUSTER_ID') != cluster
                or values.get('REPORT_S3_BUCKET') == candidate['ARCHIVE_S3_BUCKET']):
            raise ValueError('Independent Report profile required')
    elif values.get('REPORT_STORAGE_BACKEND') != 'local':
        raise ValueError('Unqualified Report backend')
    trust = trust_identity({'REPORT_S3_CA_MODE': candidate['ARCHIVE_S3_CA_MODE']}, ca)
    if trust != 'system' and ca.stat().st_size > 16384:
        raise ValueError('Archive public CA exceeds authority-file bound')
    if (values.get('KAORI_ARCHIVE_NATIVE_S3_CA') != trust
            or values.get('ARCHIVE_S3_CA_BUNDLE') != ('' if trust == 'system' else '/run/kaori/archive-active/s3-ca.crt')):
        raise ValueError('Archive trust differs')
    digests = {name: public_identity(readers / (name + '.secret-id'), owner) for name in ARCHIVE_CONSUMERS}
    if (len(set(digests.values())) != len(ARCHIVE_CONSUMERS)
            or any(values.get(ARCHIVE_READER_KEYS[name]) != digest for name, digest in digests.items())
            or set(digests.values()) & {values.get(key) for key in READER_KEYS.values()}):
        raise ValueError('Archive reader identity differs or is shared with Report')
    return {'schema': 'kaori.archive.native-active.v1', 'cluster_id': cluster, 'settings': candidate,
            'readers': digests, 'trust': trust}


def build_archive_active_profile(raw: str, candidate: dict[str, str], cluster: str, readers: Path, owner: int) -> str:
    values = app_assignments(raw)
    if (values.get('ARCHIVE_STORAGE_BACKEND') != 'local' or values.get('ARCHIVE_S3_BUCKET')
            or any(key in values for key in ARCHIVE_ACTIVE_KEYS)
            or any(key.startswith('ARCHIVE_OPENBAO_') for key in values)
            or candidate.get('ARCHIVE_OPENBAO_ROLE_ID') != 'kaori-archive-reader-jwt'):
        raise ValueError('Virgin Local Archive required')
    trust = trust_identity({'REPORT_S3_CA_MODE': candidate.get('ARCHIVE_S3_CA_MODE', 'system')}, readers / 's3-ca.crt')
    updates = {**candidate, 'ARCHIVE_S3_CA_MODE': candidate.get('ARCHIVE_S3_CA_MODE', 'system'),
               'ARCHIVE_STORAGE_BACKEND': 's3', 'ARCHIVE_S3_CREDENTIAL_SOURCE': 'openbao',
               'ARCHIVE_OPENBAO_SECRET_ID_FILE': '/run/kaori/archive-openbao/secret-id',
               'ARCHIVE_S3_CA_BUNDLE': '' if trust == 'system' else '/run/kaori/archive-active/s3-ca.crt',
               'KAORI_ARCHIVE_NATIVE_ACTIVE': 'true', 'KAORI_ARCHIVE_NATIVE_CLUSTER_ID': cluster,
               'KAORI_ARCHIVE_NATIVE_S3_CA': trust}
    updates.update({key: public_identity(readers / (name + '.secret-id'), owner)
                    for name, key in ARCHIVE_READER_KEYS.items()})
    lines = [line for line in raw.splitlines() if line.partition('=')[0] not in updates]
    result = '\n'.join(lines) + '\n' + ''.join(f'{key}={value}\n' for key, value in sorted(updates.items()))
    archive_active_authority(result, readers, readers / 's3-ca.crt', owner)
    return result


def _private_profile(path: Path) -> str:
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError('Noncanonical application profile')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 262144):
            raise ValueError('Unqualified private profile')
        return stream.read(262145).decode('utf-8')


def stage_database_profiles(raw: str, revision: str) -> tuple[str, str]:
    """Build offline profiles without changing target, trust or Local root."""
    values = app_assignments(raw)
    if not re.fullmatch(r'[a-f0-9]{32}', revision):
        raise ValueError('Exact database revision required')
    if (values.get('REPORT_STORAGE_BACKEND') != 'local'
            or values.get('ARCHIVE_STORAGE_BACKEND') != 'local'
            or values.get('ARCHIVE_S3_BUCKET') != ''):
        raise ValueError('Explicit independent Local Report and Archive profile required')
    if any(key.startswith(('KAORI_REPORT_NATIVE_', 'KAORI_ARCHIVE_NATIVE_',
                           'REPORT_OPENBAO_', 'ARCHIVE_OPENBAO_')) for key in values):
        raise ValueError('Native storage profile is not eligible')
    if any(key in values for key in (
        'AWS_CA_BUNDLE', 'REPORT_S3_CA_BUNDLE', 'ARCHIVE_S3_CA_BUNDLE',
        'REPORT_S3_CA_MODE', 'ARCHIVE_S3_CA_MODE',
        'REPORT_S3_DATABASE_REVISION', 'ARCHIVE_S3_DATABASE_REVISION',
        'ARCHIVE_S3_CREDENTIAL_SOURCE',
        'REPORT_S3_ACCESS_KEY_ID', 'REPORT_S3_SECRET_ACCESS_KEY',
        'ARCHIVE_S3_ACCESS_KEY_ID', 'ARCHIVE_S3_SECRET_ACCESS_KEY',
    )) or values.get('REPORT_S3_CREDENTIAL_SOURCE', 'env') != 'env':
        raise ValueError('Only system trust and an unselected Report database source are eligible')
    target = ('REPORT_S3_ENDPOINT_URL', 'REPORT_S3_BUCKET', 'REPORT_S3_REGION',
              'REPORT_S3_PREFIX', 'REPORT_S3_FORCE_PATH_STYLE')
    if any(key not in values or not re.fullmatch(r'[A-Za-z0-9._:/-]*', values[key]) for key in target):
        raise ValueError('Explicit literal destination required')
    endpoint = urlsplit(values['REPORT_S3_ENDPOINT_URL'])
    if (endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username or endpoint.password
            or endpoint.path not in ('', '/') or endpoint.query or endpoint.fragment
            or (endpoint.port is not None and not 1 <= endpoint.port <= 65535)):
        raise ValueError('Approved HTTPS destination required')
    if (not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', values['REPORT_S3_BUCKET'])
            or not re.fullmatch(r'[a-z0-9-]{1,64}', values['REPORT_S3_REGION'])
            or values['REPORT_S3_FORCE_PATH_STYLE'] not in ('true', 'false')):
        raise ValueError('Unqualified destination fields')
    prefix = values['REPORT_S3_PREFIX']
    if prefix and any(part in ('', '.', '..') for part in prefix.split('/')):
        raise ValueError('Unqualified object prefix')
    updates = {'REPORT_STORAGE_BACKEND', 'REPORT_S3_CREDENTIAL_SOURCE', 'REPORT_S3_DATABASE_REVISION'}
    unchanged = '\n'.join(line for line in raw.splitlines() if line.partition('=')[0] not in updates)
    shared = f'REPORT_S3_CREDENTIAL_SOURCE=database\nREPORT_S3_DATABASE_REVISION={revision}\n'
    return (
        unchanged + '\nREPORT_STORAGE_BACKEND=s3\n' + shared,
        unchanged + '\nREPORT_STORAGE_BACKEND=local\n' + shared,
    )


def write_database_stage(source: Path, revision: str, destination: Path) -> None:
    """Stage only in a new private directory; never replace the active profile."""
    if not destination.is_absolute() or destination.resolve() != destination:
        raise ValueError('Canonical stage destination required')
    parent = destination.parent.stat()
    if parent.st_uid != 0 or stat.S_IMODE(parent.st_mode) != 0o700 or not stat.S_ISDIR(parent.st_mode):
        raise ValueError('Root-owned private stage parent required')
    forward, retained = stage_database_profiles(_private_profile(source), revision)
    destination.mkdir(mode=0o700, exist_ok=False)
    # If an interrupted write leaves an incomplete stage, preserve it for
    # inspection. Do not retry over it or publish a completion marker.
    for name, profile in (('s3-write.env', forward), ('local-write-retain-s3.env', retained)):
        fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(profile)
            stream.flush()
            os.fsync(stream.fileno())


def verify_database_stage(source: Path, revision: str, destination: Path) -> None:
    """Reconstruct both profiles and require exact private staged file content."""
    if not destination.is_absolute() or destination.resolve() != destination:
        raise ValueError('Canonical stage destination required')
    info = destination.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o700
            or {path.name for path in destination.iterdir()} != {
                's3-write.env', 'local-write-retain-s3.env',
            }):
        raise ValueError('Unqualified staged profile directory')
    forward, retained = stage_database_profiles(_private_profile(source), revision)
    for name, expected in (('s3-write.env', forward), ('local-write-retain-s3.env', retained)):
        if _private_profile(destination / name) != expected:
            raise ValueError('Staged database profile differs')


def _authority_json(authority: dict[str, object]) -> str:
    return json.dumps(authority, sort_keys=True, separators=(',', ':')) + '\n'


def active_main(args: list[str]) -> None:
    archive = args[0].startswith('archive-')
    mode = args[0].removeprefix('archive-') if archive else args[0]
    parser = parse_archive_candidate if archive else parse_candidate
    builder = build_archive_active_profile if archive else build_active_profile
    derive = archive_active_authority if archive else active_authority
    if mode == 'active-build' and len(args) == 6:
        _, app, settings, cluster, directory, owner = args
        candidate = parser(_private_profile(Path(settings)))
        print(builder(_private_profile(Path(app)), candidate, cluster, Path(directory), int(owner)), end='')
    elif mode in ('active-authority', 'active-verify') and len(args) == (5 if mode == 'active-authority' else 6):
        _, app, directory, ca, owner, *rest = args
        authority = derive(_private_profile(Path(app)), Path(directory), Path(ca), int(owner))
        expected = _authority_json(authority)
        if mode == 'active-authority':
            print(expected, end='')
        else:
            path = Path(rest[0])
            info = path.lstat()
            parent = path.parent.lstat()
            if (path.resolve() != path or not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o644
                    or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
                    or stat.S_IMODE(parent.st_mode) != 0o755 or not 0 < info.st_size <= 16384
                    or path.read_text() != expected):
                raise ValueError('Active Report authority differs')
            print(authority['trust'])
    else:
        raise ValueError('Unknown active profile action')


if __name__ == '__main__':
    try:
        if len(sys.argv) == 5 and sys.argv[1] == 'database-stage-verify':
            verify_database_stage(Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
            print('REPORT_DATABASE_STAGE_BINDING=PASS')
            sys.exit(0)
        if len(sys.argv) == 5 and sys.argv[1] == 'database-stage':
            write_database_stage(Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
            print('REPORT_DATABASE_PROFILES_STAGED=PASS; offline only')
            sys.exit(0)
        if len(sys.argv) > 1 and sys.argv[1].startswith(('active-', 'archive-active-')):
            active_main(sys.argv[1:])
            sys.exit(0)
        if len(sys.argv) == 5 and sys.argv[1] == 'archive-candidate':
            values = parse_archive_candidate(_private_profile(Path(sys.argv[2])))
            trust = trust_identity({'REPORT_S3_CA_MODE': values.get('ARCHIVE_S3_CA_MODE', 'system')}, Path(sys.argv[3]))
            app = app_assignments(_private_profile(Path(sys.argv[4])))
            if app.get('ARCHIVE_STORAGE_BACKEND') != 'local' or app.get('ARCHIVE_S3_BUCKET'):
                raise ValueError('Virgin Local Archive required')
            if app.get('REPORT_STORAGE_BACKEND') == 's3' and app.get('REPORT_S3_BUCKET') == values['ARCHIVE_S3_BUCKET']:
                raise ValueError('Independent Archive bucket required')
            print(values['ARCHIVE_OPENBAO_PROVIDER_ID'], values['ARCHIVE_OPENBAO_VERSION'], values['ARCHIVE_OPENBAO_ROLE_ID'], trust)
            sys.exit(0)
        path = Path(sys.argv[1])
        with path.open('rb') as handle:
            values = parse_candidate(handle.read(8193).decode('ascii'))
        identity = trust_identity(values, Path(sys.argv[2]))
        print(values['REPORT_OPENBAO_PROVIDER_ID'], values['REPORT_OPENBAO_VERSION'], values['REPORT_OPENBAO_ROLE_ID'], identity)
    except (IndexError, KeyError, OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit('ABORT: unqualified non-secret Report candidate settings') from None
