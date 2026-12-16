"""Verify current signed runtime measurements for an already claimed Kubespray Apply.

The caller must establish the committed claim and exact local worker identity.
This read-only verifier does not measure a runtime, resolve credentials, consume
an additional claim, or grant launch authority.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.kubernetes.provision_launch_authority import VerifiedProvisionGrant, _utc_time
from app.infrastructure_automation.kubernetes.provision_launch_binding import matches_provision_launch_grant
from app.infrastructure_automation.kubernetes.provision_launch_claim import StagedProvisionLaunchClaim
from app.security.authority_files import read_authority_file

_DIRECTORY = Path('/run/kaori/automation-worker-authority')
_SCHEMA = 'kaori.kubespray.provision_runtime_measurement.v1'
_PROFILE = 'isolated_kubespray_apply_v1'
_MAX_AGE = timedelta(minutes=5)
_DIGEST = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class ProvisionRuntimeMeasurement:
    fingerprint: str
    measured_at: datetime
    expires_at: datetime
    execution_authorized: Literal[False] = field(default=False, init=False)
    credentials_authorized: Literal[False] = field(default=False, init=False)


def _digest(value: object) -> bool:
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def read_provision_runtime_measurement(
    *, claim: StagedProvisionLaunchClaim, grant: VerifiedProvisionGrant, now: datetime
) -> ProvisionRuntimeMeasurement | None:
    """Check the separate runtime root and exact Apply selector, never facts evidence."""
    if (
        type(claim) is not StagedProvisionLaunchClaim
        or type(grant) is not VerifiedProvisionGrant
        or type(now) is not datetime
        or now.tzinfo is not UTC
        or not _digest(claim.fingerprint)
        or not _digest(grant.fingerprint)
    ):
        return None
    binding = grant.grant.binding
    if (
        not matches_provision_launch_grant(grant.grant, current=binding, now=now)
        or claim.run_public_id != binding.run_public_id
    ):
        return None

    key_raw = read_authority_file(_DIRECTORY, 'provision-runtime-root.pub')
    raw = read_authority_file(_DIRECTORY, f'provision-runtime-{binding.run_public_id}.json')
    if key_raw is None or raw is None:
        return None
    try:
        key = key_raw.decode('ascii').strip()
        envelope = json.loads(raw)
        if (
            not _digest(key)
            or type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != raw
        ):
            return None
        payload, signature = envelope['payload'], envelope['signature']
        if type(payload) is not dict or type(signature) is not str or _SIGNATURE.fullmatch(signature) is None:
            return None
        measured = _utc_time(payload.get('measured_at'))
        expires = _utc_time(payload.get('expires_at'))
        if (
            measured is None
            or expires is None
            or not grant.grant.approved_at <= measured
            or not grant.grant.opens_at <= measured <= now < expires <= grant.grant.expires_at
            or expires - measured > _MAX_AGE
        ):
            return None
        expected = {
            'schema': _SCHEMA,
            'binding': asdict(binding),
            'grant_fingerprint': grant.fingerprint,
            'claim_fingerprint': claim.fingerprint,
            'profile': _PROFILE,
            'measured_at': measured.isoformat(),
            'expires_at': expires.isoformat(),
        }
        statement = canonical_statement(payload)
        if statement != canonical_statement(expected) or not verify_statement(
            statement,
            issued_at=measured,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)),
            now=now,
        ):
            return None
        return ProvisionRuntimeMeasurement(sha256(raw).hexdigest(), measured, expires)
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None
