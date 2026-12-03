from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parents[2]


def _load_environment_files() -> None:
    """Load one canonical .env without overriding real process variables.

    Explicit process mode never reads dotenv files. Runtime environment
    selection belongs to the adapter, not a second configuration filename.
    In dotenv mode, process values (including empty values) take priority.
    """
    # Read the selector from the process only, never from a dotenv file.
    mode = os.getenv('KAORI_CONFIG_ENV_MODE', 'dotenv')
    if mode == 'process':
        return
    if mode != 'dotenv':
        raise ValueError('Unsupported KAORI_CONFIG_ENV_MODE')

    for key, value in dotenv_values(BASE_DIR / '.env').items():
        if value is not None:
            os.environ.setdefault(key, value)


def _env_str(name: str, default: str = '') -> str:
    return os.getenv(name, default)


def _env_optional_str(name: str) -> str | None:
    value = os.getenv(name, '').strip()
    return value or None


def _env_int(name: str, default: int = 0) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {'1', 'true', 'yes', 'y', 'on'}


def _bounded_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(_env_int(name, default), maximum))
