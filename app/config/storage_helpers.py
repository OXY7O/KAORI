from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from app.config.environment import _env_optional_str, _env_str

BASE_DIR = Path(__file__).resolve().parents[2]


def _normalize_storage_backend(value: str | None) -> str:
    backend = (value or 'local').strip().lower()
    return backend if backend in {'local', 's3'} else 'local'


def _resolve_path(value: str | None, default: Path) -> str:
    path = Path((value or str(default)).strip())
    return str(path if path.is_absolute() else BASE_DIR / path)


def _archive_legacy_credentials() -> tuple[str | None, str | None]:
    """Keep legacy ENV semantics only in the explicit/default ENV mode."""
    if _env_str('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env') != 'env':
        return None, None
    return (
        _env_optional_str('ARCHIVE_S3_ACCESS_KEY_ID') or _env_optional_str('REPORT_S3_ACCESS_KEY_ID'),
        _env_optional_str('ARCHIVE_S3_SECRET_ACCESS_KEY') or _env_optional_str('REPORT_S3_SECRET_ACCESS_KEY'),
    )


def select_storage_credential_source(
    domain: str, config: Mapping[str, object], environ: Mapping[str, str]
) -> str:
    """Reject inconsistent database source/revision declarations without legacy fallback.

    Preserve the existing legacy authority (Report config, Archive process ENV)
    when neither side declares a database source or revision.
    """
    prefix = domain.upper()
    if prefix not in {'REPORT', 'ARCHIVE'}:
        return 'unsupported'
    source_key = f'{prefix}_S3_CREDENTIAL_SOURCE'
    revision_key = f'{prefix}_S3_DATABASE_REVISION'
    configured = config.get(source_key, 'env')
    declared = environ.get(source_key, 'env')
    configured_revision = config.get(revision_key, '')
    declared_revision = environ.get(revision_key, '')
    if 'database' in (configured, declared) or configured_revision or declared_revision:
        if (
            configured == declared == 'database'
            and isinstance(configured_revision, str)
            and re.fullmatch(r'[a-f0-9]{32}', configured_revision)
            and configured_revision == declared_revision
        ):
            return 'database'
        return 'unsupported'
    legacy = configured if prefix == 'REPORT' else declared
    return str(legacy) if legacy in ('env', 'openbao') else 'unsupported'
