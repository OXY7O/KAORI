"""Protected startup delivery candidate for the existing Resolver HMAC key (#5613).

No provider calls during app startup. Deployment must separately establish
native version, provenance, material equivalence and recovery custody.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from app.security.protected_startup_material import parse_version, read_protected_material

SCHEMA = 'kaori.secrets.kv2.resolver_token_signing_key.v1'
DATA_PATH = 'kaori-config/data/resolver/token-signing-key'
METADATA_PATH = 'kaori-config/metadata/resolver/token-signing-key'


class ResolverSigningKeyError(RuntimeError):
    """Sanitized protected signing material admission failure."""


def _deny() -> ResolverSigningKeyError:
    return ResolverSigningKeyError('Resolver signing key source or protected delivery is unqualified.')


@dataclass(frozen=True, slots=True, repr=False)
class ResolverSigningMaterial:
    key: str = field(repr=False)


def qualify_signing_payload(payload: object) -> ResolverSigningMaterial:
    """Preserve exact existing effective HMAC key; never derive or rotate it."""
    if type(payload) is not dict or set(payload) != {'schema', 'key'} or payload['schema'] != SCHEMA:
        raise _deny()
    key = payload['key']
    if (
        type(key) is not str
        or not 32 <= len(key) <= 4096
        or key != key.strip()
        or any(not char.isprintable() for char in key)
    ):
        raise _deny()
    return ResolverSigningMaterial(key)


def read_protected_signing_key(path: str, *, version: int) -> ResolverSigningMaterial:
    """Consume an owner-protected deployment envelope."""
    try:
        return qualify_signing_payload(read_protected_material(path, version=version))
    except Exception:
        raise _deny() from None


def select_startup_signing_key(config: Mapping[str, object]) -> str:
    """ENV remains default; explicit protected delivery never falls back."""
    source = config.get('RESOLVER_TOKEN_SIGNING_KEY_SOURCE', 'env')
    legacy = str(config.get('RESOLVER_TOKEN_SIGNING_KEY') or '')
    if source == 'env':
        return legacy
    if source != 'protected-file' or legacy:
        raise _deny()
    try:
        version = parse_version(config.get('RESOLVER_OPENBAO_VERSION'))
        path = config.get('RESOLVER_SIGNING_KEY_FILE')
        if type(path) is not str:
            raise _deny()
        return read_protected_signing_key(path, version=version).key
    except Exception:
        raise _deny() from None
