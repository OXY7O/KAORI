"""Atomic relocation candidate for the existing integration encryption keyring (#5615).

No provider I/O or key rotation; protected startup delivery is explicit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from hmac import compare_digest

from app.security.credential_crypto import CredentialEncryptionError, _fernet_for, normalize_keyring
from app.security.protected_startup_material import parse_version, read_protected_material

SCHEMA = 'kaori.secrets.kv2.integration_credential_keyring.v1'
DATA_PATH = 'kaori-config/data/application/integration-credential-keyring'
METADATA_PATH = 'kaori-config/metadata/application/integration-credential-keyring'


def _deny() -> CredentialEncryptionError:
    return CredentialEncryptionError('Integration encryption keyring material is unqualified.')


@dataclass(frozen=True, slots=True, repr=False)
class IntegrationKeyring:
    """Memory-only current key and ordered decryption history."""

    current: str = field(repr=False)
    previous: tuple[str, ...] = field(repr=False)


def _qualified_key(value: object) -> bool:
    return (
        type(value) is str
        and 1 <= len(value) <= 4096
        and value == value.strip()
        and all(char.isprintable() for char in value)
    )


def qualify_keyring_payload(payload: object) -> IntegrationKeyring:
    """Accept the exact canonical effective keyring, never a partial history."""
    try:
        if (
            type(payload) is not dict
            or set(payload) != {'schema', 'current', 'previous'}
            or payload['schema'] != SCHEMA
        ):
            raise _deny()
        current = payload['current']
        previous = payload['previous']
        if not _qualified_key(current) or type(previous) is not list or len(previous) > 64:
            raise _deny()
        if not all(_qualified_key(key) and ',' not in key for key in previous):
            raise _deny()
        keys = (current, *previous)
        if len(set(keys)) != len(keys):
            raise _deny()
        # Preserve the existing Fernet derivation and reject material that
        # the canonical implementation cannot actually initialize.
        for key in keys:
            _fernet_for(key)
        return IntegrationKeyring(current, tuple(previous))
    except Exception:
        raise _deny() from None


def require_legacy_equivalence(material: IntegrationKeyring, *, current: str, previous_raw: str) -> None:
    """Compare the entire ordered effective legacy keyring without emitting a digest."""
    try:
        expected = normalize_keyring(current, previous_raw)
        actual = (material.current, *material.previous)
        if len(expected) != len(actual):
            raise _deny()
        if not all(
            compare_digest(left.encode('utf-8'), right.encode('utf-8'))
            for left, right in zip(expected, actual, strict=True)
        ):
            raise _deny()
    except Exception:
        raise _deny() from None


def select_protected_keyring(config: Mapping[str, object]) -> IntegrationKeyring:
    """Select one exact protected envelope; no partial ENV or implicit fallback."""
    try:
        if config.get('INTEGRATION_CREDENTIAL_KEY_SOURCE') != 'protected-file':
            raise _deny()
        if config.get('INTEGRATION_CREDENTIAL_KEY') not in (None, ''):
            raise _deny()
        if config.get('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS') not in (None, ''):
            raise _deny()
        path = config.get('INTEGRATION_KEYRING_FILE')
        if type(path) is not str:
            raise _deny()
        version = parse_version(config.get('INTEGRATION_OPENBAO_VERSION'))
        return qualify_keyring_payload(read_protected_material(path, version=version))
    except Exception:
        raise _deny() from None
