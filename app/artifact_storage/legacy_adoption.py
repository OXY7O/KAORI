"""Explicit first-generation adoption of an already admitted storage target (#5820).

No activation, provider publication, ambient SDK identity or ENV modification.
Only the existing domain credential source may supply its own complete pair.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

from flask import current_app

from app.artifact_storage.candidate_profile import validate_candidate_profile
from app.artifact_storage.database_cutover import qualification_digest
from app.artifact_storage.report_operations import require_report_operations
from app.config.storage_helpers import select_storage_credential_source


def _legacy_profile(domain: str) -> tuple[str, dict[str, str]]:
    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    prefix = domain.upper()
    config = current_app.config
    source = select_storage_credential_source(domain, config, os.environ)
    if (
        config.get(f'{prefix}_STORAGE_BACKEND') != 's3'
        or os.getenv(f'{prefix}_STORAGE_BACKEND') != 's3'
        or source not in {'env', 'openbao'}
        or config.get(f'{prefix}_S3_CREDENTIAL_SOURCE', 'env') != source
        or os.getenv(f'{prefix}_S3_CREDENTIAL_SOURCE', 'env') != source
    ):
        raise ValueError('Independent legacy S3 configuration is not qualified.')
    style = config.get(f'{prefix}_S3_FORCE_PATH_STYLE')
    if type(style) is not bool:
        raise ValueError('Legacy addressing style is not qualified.')
    values = {
        'endpoint_url': str(config.get(f'{prefix}_S3_ENDPOINT_URL') or ''),
        'bucket': str(config.get(f'{prefix}_S3_BUCKET') or ''),
        'region': str(config.get(f'{prefix}_S3_REGION') or ''),
        'prefix': str(config.get(f'{prefix}_S3_PREFIX') or ''),
        'force_path_style': 'true' if style else 'false',
    }
    # Validate the actual configured destination, not a caller-provided URL.
    profile = validate_candidate_profile(values)
    qualification_digest(domain, SimpleNamespace(revision='0' * 32, **profile))
    # ENV credentials must be a complete, explicitly declared domain pair;
    # never adopt Archive's historical Report fallback.
    keys = tuple(f'{prefix}_S3_{suffix}' for suffix in ('ACCESS_KEY_ID', 'SECRET_ACCESS_KEY'))
    if source == 'env':
        if any(not os.getenv(key) or config.get(key) != os.getenv(key) for key in keys):
            raise ValueError('Independent legacy credential pair is not qualified.')
    elif any(os.getenv(key) or config.get(key) for key in keys):
        raise ValueError('Ambiguous legacy credential source.')
    return source, values


def legacy_adoption_presentation(domain: str) -> dict[str, object]:
    """Metadata-only GET: never resolve/decrypt an external credential pair."""
    try:
        source, values = _legacy_profile(domain)
    except (ValueError, OSError):
        return {}
    return {
        **values,
        'force_path_style': values['force_path_style'] == 'true',
        'legacy_adoption_available': True,
        'legacy_source': source,
    }


def legacy_adoption_values(domain: str) -> dict[str, str]:
    """Read a qualified independent pair only after the caller's POST assurance."""
    source, values = _legacy_profile(domain)
    prefix = domain.upper()
    if source == 'env':
        access_key = os.environ[f'{prefix}_S3_ACCESS_KEY_ID']
        secret_key = os.environ[f'{prefix}_S3_SECRET_ACCESS_KEY']
    elif domain == 'report':
        pair = require_report_operations().resolve_runtime_credentials()
        access_key, secret_key = pair.access_key_id, pair.secret_access_key
    else:
        from app.artifact_storage.openbao_credentials import resolve_runtime_credentials

        pair = resolve_runtime_credentials()
        access_key, secret_key = pair.access_key_id, pair.secret_access_key
    if not access_key or not secret_key:
        raise ValueError('Legacy credentials are unavailable.')
    # Recheck target/source after provider resolution. No new reader authority.
    if _legacy_profile(domain) != (source, values):
        raise ValueError('Legacy configuration changed during adoption.')
    return {**values, 'revision': '', 'access_key_id': access_key, 'secret_access_key': secret_key}
