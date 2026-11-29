"""Explicit Flask signing-key relocation; no native I/O at startup (#5617)."""

from __future__ import annotations

from collections.abc import Mapping

from app.security.protected_startup_material import parse_version, read_protected_material

SCHEMA = 'kaori.secrets.kv2.flask_signing_key.v1'
DATA_PATH = 'kaori-config/data/application/flask-signing-key'
METADATA_PATH = 'kaori-config/metadata/application/flask-signing-key'


class FlaskSigningKeyError(RuntimeError):
    """Sanitized startup signing-key admission failure."""


def _deny() -> FlaskSigningKeyError:
    return FlaskSigningKeyError('Flask signing key source or protected delivery is unqualified.')


def qualify_signing_payload(payload: object) -> str:
    if type(payload) is not dict or set(payload) != {'schema', 'key'} or payload['schema'] != SCHEMA:
        raise _deny()
    key = payload['key']
    if (
        type(key) is not str
        or not 32 <= len(key) <= 4096
        or not key.strip()
        or any(not char.isprintable() for char in key)
    ):
        raise _deny()
    return key


def select_startup_signing_key(config: Mapping[str, object]) -> str:
    """Preserve literal key bytes and reject mixed sources."""
    source = config.get('SECRET_KEY_SOURCE', 'env')
    legacy = config.get('SECRET_KEY')
    if source == 'env':
        return legacy  # type: ignore[return-value]
    if source != 'protected-file' or legacy not in (None, ''):
        raise _deny()
    try:
        version = parse_version(config.get('FLASK_OPENBAO_VERSION'))
        path = config.get('FLASK_SIGNING_KEY_FILE')
        if type(path) is not str:
            raise _deny()
        return qualify_signing_payload(read_protected_material(path, version=version))
    except Exception:
        raise _deny() from None
