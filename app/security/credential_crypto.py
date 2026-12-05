"""Shared credential encryption primitives; no credential source selection."""

from __future__ import annotations

import base64
import binascii
import hashlib

from cryptography.fernet import Fernet


class CredentialEncryptionError(RuntimeError):
    """Raised when KAORI cannot encrypt or decrypt an integration credential."""


def normalize_keyring(current: str, previous_raw: str) -> tuple[str, ...]:
    """Canonical effective legacy key ordering, shared with relocation checks."""
    current = current.strip()
    if not current:
        raise CredentialEncryptionError('INTEGRATION_CREDENTIAL_KEY is required for integration credentials.')
    previous = tuple(value.strip() for value in previous_raw.split(',') if value.strip())
    return tuple(dict.fromkeys((current, *previous)))


def _fernet_for(secret_value: str) -> Fernet:
    secret = secret_value.encode('utf-8')
    try:
        decoded = base64.urlsafe_b64decode(secret)
    except (ValueError, binascii.Error):
        decoded = b''
    key = secret if len(decoded) == 32 else base64.urlsafe_b64encode(hashlib.sha256(secret).digest())
    return Fernet(key)
