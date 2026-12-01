"""Strict non-secret Report candidate config; called before Compose interpolation."""
from __future__ import annotations

import hashlib
import os
import re
import ssl
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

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


if __name__ == '__main__':
    try:
        path = Path(sys.argv[1])
        with path.open('rb') as handle:
            values = parse_candidate(handle.read(8193).decode('ascii'))
        identity = trust_identity(values, Path(sys.argv[2]))
        print(values['REPORT_OPENBAO_PROVIDER_ID'], values['REPORT_OPENBAO_VERSION'], values['REPORT_OPENBAO_ROLE_ID'], identity)
    except (IndexError, OSError, ValueError):
        raise SystemExit('ABORT: unqualified non-secret Report candidate settings') from None
