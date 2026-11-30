"""Strict non-secret Report candidate config; called before Compose interpolation."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

KEYS = frozenset({
    'REPORT_OPENBAO_PROVIDER_ID', 'REPORT_OPENBAO_VERSION', 'REPORT_OPENBAO_ROLE_ID',
    'REPORT_S3_BUCKET', 'REPORT_S3_REGION', 'REPORT_S3_ENDPOINT_URL',
    'REPORT_S3_PREFIX', 'REPORT_S3_FORCE_PATH_STYLE', 'ARCHIVE_S3_BUCKET',
})


def parse_candidate(raw: str) -> dict[str, str]:
    if len(raw) > 8192 or not raw.isascii():
        raise ValueError('Unqualified candidate settings')
    values: dict[str, str] = {}
    for line in raw.splitlines():
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if not sep or key not in KEYS or key in values or not re.fullmatch(r'[A-Za-z0-9._:/-]*', value):
            raise ValueError('Unqualified candidate assignment')
        values[key] = value
    if set(values) != KEYS:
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
    return values


if __name__ == '__main__':
    try:
        path = Path(sys.argv[1])
        with path.open('rb') as handle:
            values = parse_candidate(handle.read(8193).decode('ascii'))
        print(values['REPORT_OPENBAO_PROVIDER_ID'], values['REPORT_OPENBAO_VERSION'])
    except (IndexError, OSError, ValueError):
        raise SystemExit('ABORT: unqualified non-secret Report candidate settings') from None
