"""Independent Publish authority for an untrusted live-reloading editor.

The editor cannot issue grants. The writer consumes neither browser identity
claims nor a grant minted with its own OpenBao key.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublicationIntent
from app.security.authority_files import read_authority_file

DIRECTORY = Path('/run/kaori/inventory-editor-publish-authority')
_SCHEMA = 'kaori.inventory.editor_publication_grant.v1'


def _time(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('Invalid publication grant timestamp.')
    result = datetime.fromisoformat(value)
    if result.tzinfo != UTC or result.isoformat() != value:
        raise ValueError('Invalid publication grant timestamp.')
    return result


def editor_publication_binding(intent: PublicationIntent) -> dict[str, str | int]:
    return {
        'schema': _SCHEMA,
        'actor': intent.actor,
        'connection': intent.connection,
        'provider': intent.dispatch.scope.provider_id,
        'cluster': intent.cluster,
        'review_event': intent.review_event,
        'fingerprint': intent.fingerprint,
        'operation': intent.operation,
    }


def editor_publication_deadline(
    intent: PublicationIntent,
    *,
    now: datetime,
    directory: Path = DIRECTORY,
) -> datetime | None:
    """Read a protected reviewer pin and verify an exact, short-lived grant.

    The intent must come from the writer's current DB review lookup, never
    the socket peer. This does not consume the writer's one-attempt marker.
    """
    try:
        name = editor_publication_grant_name(intent)
    except (TypeError, ValueError, AttributeError):
        return None
    pin = read_authority_file(directory, 'editor-publish-reviewer.pub', max_bytes=128)
    raw = read_authority_file(directory, name, max_bytes=4096)
    return verify_editor_publication_grant(intent, raw=raw, pin=pin, now=now)


def editor_publication_grant_name(intent: PublicationIntent) -> str:
    if str(UUID(intent.operation)) != intent.operation:
        raise ValueError('Invalid editor publication operation.')
    return f'editor-publish-{intent.operation}.json'


def verify_editor_publication_grant(
    intent: PublicationIntent,
    *,
    raw: bytes | None,
    pin: bytes | None,
    now: datetime,
) -> datetime | None:
    if not raw or len(raw) > 4096 or not pin or len(pin) > 128:
        return None
    try:
        key = pin.decode('ascii').strip()
        envelope = json.loads(raw)
        if (
            re.fullmatch(r'[a-f0-9]{64}', key) is None
            or type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != raw
        ):
            return None
        payload, signature = envelope['payload'], envelope['signature']
        binding = editor_publication_binding(intent)
        if (
            type(payload) is not dict
            or payload.keys() != binding.keys() | {'issued_at', 'expires_at'}
            or any(type(payload[name]) is not type(value) or payload[name] != value for name, value in binding.items())
            or type(signature) is not str
            or re.fullmatch(r'[a-f0-9]{128}', signature) is None
        ):
            return None
        issued, expires = _time(payload['issued_at']), _time(payload['expires_at'])
        if (
            now.tzinfo != UTC
            or not issued <= now < expires <= intent.expires
            or expires - issued > timedelta(minutes=5)
            or not verify_statement(
                canonical_statement(payload),
                issued_at=issued,
                expires_at=expires,
                signature=bytes.fromhex(signature),
                verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)),
                now=now,
            )
        ):
            return None
        return expires
    except (ValueError, TypeError, RecursionError):
        return None
