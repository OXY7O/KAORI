"""Exact legacy destination and immutable storage target identity."""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from flask import current_app


def _require_legacy_destination(domain: str, row: Any) -> None:
    """Preserve the exact legacy destination fence without reading trust."""
    prefix = domain.upper()
    config = current_app.config
    endpoint = str(config.get(f'{prefix}_S3_ENDPOINT_URL') or '')
    bucket = str(config.get(f'{prefix}_S3_BUCKET') or '')
    region = str(config.get(f'{prefix}_S3_REGION') or 'us-east-1')
    key_prefix = str(config.get(f'{prefix}_S3_PREFIX') or '').strip().strip('/')
    style = config.get(f'{prefix}_S3_FORCE_PATH_STYLE', False)
    if type(style) is not bool or not endpoint.startswith('https://'):
        raise ValueError('Storage target is unqualified.')
    if row.endpoint_url != endpoint:
        raise ValueError('Storage endpoint differs from the deployment target.')
    if row.bucket != bucket:
        raise ValueError('Storage bucket differs from the deployment target.')
    if row.region != region:
        raise ValueError('Storage region differs from the deployment target.')
    if row.prefix != key_prefix:
        raise ValueError('Storage prefix differs from the deployment target.')
    if row.force_path_style != style:
        raise ValueError('Storage addressing style differs from the deployment target.')
    if domain == 'archive':
        # All destination fields must be independently declared; no Report defaults.
        for suffix in ('ENDPOINT_URL', 'BUCKET', 'REGION', 'PREFIX', 'FORCE_PATH_STYLE'):
            if f'ARCHIVE_S3_{suffix}' not in os.environ:
                raise ValueError('Independent Archive target required.')
        raw_style = os.environ['ARCHIVE_S3_FORCE_PATH_STYLE'].strip().lower()
        if raw_style not in {'true', 'false'} or (
            os.environ['ARCHIVE_S3_ENDPOINT_URL'].strip(),
            os.environ['ARCHIVE_S3_BUCKET'].strip(),
            os.environ['ARCHIVE_S3_REGION'].strip(),
            os.environ['ARCHIVE_S3_PREFIX'].strip().strip('/'),
            raw_style == 'true',
        ) != (endpoint, bucket, region, key_prefix, style):
            raise ValueError('Independent Archive target differs.')
    # Both domains independently reject a shared destination.
    peer = 'ARCHIVE' if domain == 'report' else 'REPORT'
    if bucket == str(config.get(f'{peer}_S3_BUCKET') or '') and endpoint.rstrip('/') == str(
        config.get(f'{peer}_S3_ENDPOINT_URL') or ''
    ).rstrip('/'):
        raise ValueError('Archive and Report targets must be independent.')


def _profile_digest(domain: str, row: Any, trust: str) -> str:
    return hashlib.sha256(
        json.dumps(
            [
                domain,
                row.revision,
                row.endpoint_url,
                row.bucket,
                row.region,
                row.prefix,
                row.force_path_style,
                trust,
                *(['report-readback-v1'] if domain == 'report' else []),
            ],
            separators=(',', ':'),
        ).encode()
    ).hexdigest()
