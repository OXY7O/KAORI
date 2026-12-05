"""Shared static S3 configuration validation; no credentials or provider I/O."""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from app.artifact_storage.transport_policy import https_origin


def validate_candidate_profile(values: Mapping[str, str]) -> dict[str, str | bool]:
    endpoint = values['endpoint_url'].strip()
    parsed = urlsplit(endpoint)
    if (
        len(endpoint) > 500
        or parsed.scheme != 'https'
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {'', '/'}
        or parsed.query
        or parsed.fragment
        or any(char.isspace() for char in endpoint)
    ):
        raise ValueError('Use an HTTPS S3 endpoint without credentials or path.')
    https_origin(endpoint, endpoint=True)
    bucket = values['bucket'].strip()
    region = values['region'].strip()
    prefix = values['prefix'].strip().strip('/')
    path_style = values['force_path_style']
    if (
        not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', bucket)
        or not re.fullmatch(r'[a-z0-9-]{1,80}', region)
        or len(prefix) > 500
        or any(part in {'.', '..'} for part in prefix.split('/'))
        or any(ord(char) < 32 for char in prefix)
        or '\\' in prefix
        or path_style not in {'true', 'false'}
    ):
        raise ValueError('Invalid S3 profile.')
    return {
        'endpoint_url': endpoint,
        'bucket': bucket,
        'region': region,
        'prefix': prefix,
        'force_path_style': path_style == 'true',
    }
