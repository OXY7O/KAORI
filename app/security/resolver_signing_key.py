"""Protected startup delivery candidate for the existing Resolver HMAC key (#5613).

No provider calls during app startup. Deployment must separately establish
native version, provenance, material equivalence and recovery custody.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.common.resolver_contracts import ResolverError

SCHEMA = 'kaori.secrets.kv2.resolver_token_signing_key.v1'
DATA_PATH = 'kaori-config/data/resolver/token-signing-key'
METADATA_PATH = 'kaori-config/metadata/resolver/token-signing-key'
_MAX_DOCUMENT_BYTES = 32768


def _deny() -> ResolverError:
    return ResolverError('Resolver signing key source or protected delivery is unqualified.')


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


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _deny()
        result[key] = value
    return result


def read_protected_signing_key(path: str, *, version: int) -> ResolverSigningMaterial:
    """Consume only a bounded owner-protected deployment envelope.

    The envelope version is a local consistency check, not native proof.
    Its parent directory and read-only mount remain deployment authority.
    """
    try:
        if not os.path.isabs(path) or type(version) is not int or version <= 0:
            raise _deny()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or not 1 <= info.st_size <= _MAX_DOCUMENT_BYTES
            ):
                raise _deny()
            raw = stream.read(_MAX_DOCUMENT_BYTES + 1)
        if len(raw) > _MAX_DOCUMENT_BYTES:
            raise _deny()
        envelope = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
        if (
            type(envelope) is not dict
            or set(envelope) != {'version', 'material'}
            or type(envelope['version']) is not int
            or envelope['version'] != version
        ):
            raise _deny()
        return qualify_signing_payload(envelope['material'])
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
    version = config.get('RESOLVER_OPENBAO_VERSION')
    if (
        type(version) not in (str, int)
        or not str(version).isascii()
        or not str(version).isdigit()
        or len(str(version)) > 10
        or not 1 <= int(version) <= 2_147_483_647
    ):
        raise _deny()
    path = config.get('RESOLVER_SIGNING_KEY_FILE')
    if type(path) is not str:
        raise _deny()
    return read_protected_signing_key(path, version=int(version)).key
