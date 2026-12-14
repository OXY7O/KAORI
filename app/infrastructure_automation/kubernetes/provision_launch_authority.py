"""Read a bounded independent provision grant, never a worker execution permit.

Only a future canonical worker caller may supply current data derived under
the Run and target locks. No signature check commits or consumes a claim.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.kubernetes.provision_launch_binding import (
    ProvisionLaunchBinding,
    ProvisionLaunchGrant,
    _well_formed,
    matches_provision_launch_grant,
)
from app.security.authority_files import read_authority_file

_DIRECTORY = Path('/run/kaori/automation-worker-authority')
_SCHEMA = 'kaori.kubespray.provision_launch_grant.v2'
_KEY = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedProvisionGrant:
    grant: ProvisionLaunchGrant
    fingerprint: str


def _utc_time(value: object) -> datetime | None:
    if type(value) is not str or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo == UTC and parsed.isoformat() == value else None


def read_verified_provision_grant(*, current: ProvisionLaunchBinding, now: datetime) -> VerifiedProvisionGrant | None:
    """Verify issuer signature and exact current tuple using only a dedicated read-only root."""
    if not _well_formed(current):
        return None
    pin = read_authority_file(_DIRECTORY, 'provision-root.pub')
    raw = read_authority_file(_DIRECTORY, f'provision-{current.run_public_id}.json')
    if pin is None or raw is None:
        return None
    try:
        key = pin.decode('ascii').strip()
        envelope = json.loads(raw)
        if (
            _KEY.fullmatch(key) is None
            or type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != raw
        ):
            return None
        payload, signature = envelope['payload'], envelope['signature']
        if (
            type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
            or type(payload) is not dict
            or set(payload) != {'schema', 'binding', 'approved_by', 'approved_at', 'opens_at', 'expires_at'}
            or payload['schema'] != _SCHEMA
            or canonical_statement({'binding': payload['binding']}) != canonical_statement({'binding': asdict(current)})
        ):
            return None
        approved_at = _utc_time(payload['approved_at'])
        opens_at = _utc_time(payload['opens_at'])
        expires_at = _utc_time(payload['expires_at'])
        if approved_at is None or opens_at is None or expires_at is None:
            return None
        grant = ProvisionLaunchGrant(current, payload['approved_by'], approved_at, opens_at, expires_at)
        if not matches_provision_launch_grant(grant, current=current, now=now) or not verify_statement(
            canonical_statement(payload),
            issued_at=approved_at,
            expires_at=expires_at,
            signature=bytes.fromhex(signature),
            verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)),
            now=now,
        ):
            return None
        return VerifiedProvisionGrant(grant, sha256(raw).hexdigest())
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None
