from __future__ import annotations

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
