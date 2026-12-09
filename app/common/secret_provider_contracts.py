"""Shared Secrets & PKI operation contracts; no provider requests or authority."""

from __future__ import annotations

from dataclasses import dataclass, field

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class SecretProviderError(ValueError):
    """Sanitized provider failure; never holds raw response or credentials."""


@dataclass(frozen=True, slots=True, repr=False)
class SSHCredentialMaterial:
    """Worker-memory-only value. Never serialize, log or persist this object."""

    username: str
    private_key: Ed25519PrivateKey = field(repr=False)


def validate_auth_mount(value: str) -> str:
    """Only an approved single mount segment; never arbitrary API paths."""
    mount = str(value or '').strip('/')
    if not mount or len(mount) > 160 or not all(c.isascii() and (c.isalnum() or c in '-_') for c in mount):
        raise ValueError('AppRole auth mount must be one safe path segment.')
    return mount
