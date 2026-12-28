"""Verify independently issued, distinct combined technical result public-key receipt.

No authority-file read, key selection or issuance. The future transaction
owner supplies a verified root, exact current attempt and rechecks receipt
currentness under the existing canonical authority locks.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.source import AutomationPilotDenied

_KEY = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedTechnicalKeyReceipt:
    fingerprint: str
    result_key: bytes
    issued_at: datetime
    expires_at: datetime


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Independent technical result key is unavailable or unqualified')


def verify_combined_technical_key_receipt(
    wire: bytes,
    *,
    binding: CombinedTechnicalResultBinding,
    root_key: Ed25519PublicKey,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> CombinedTechnicalKeyReceipt:
    try:
        qualify_attempt_window(not_before, not_after, now)
        if type(binding) is not CombinedTechnicalResultBinding or not isinstance(root_key, Ed25519PublicKey):
            raise _deny()
        if type(wire) is not bytes or not 0 < len(wire) <= 16384:
            raise _deny()
        envelope = json.loads(wire)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != wire
        ):
            raise _deny()
        payload, signature = envelope['payload'], envelope['signature']
        if (
            type(payload) is not dict
            or set(payload) != {'schema', 'purpose', 'state', 'binding', 'public_key', 'issued_at', 'expires_at'}
            or payload['schema'] != 'kaori.automation.combined_technical_result_key.v1'
            or payload['purpose'] != 'combined_technical_observation_result'
            or payload['state'] != 'active'
            or canonical_statement({'binding': payload['binding']})
            != canonical_statement({'binding': binding.statement()})
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
            or type(payload['public_key']) is not str
            or _KEY.fullmatch(payload['public_key']) is None
            or bytes.fromhex(payload['public_key']) == root_key.public_bytes_raw()
        ):
            raise _deny()
        issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
        if not not_before <= issued <= now < expires <= not_after or not verify_statement(
            canonical_statement(payload),
            issued_at=issued,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=root_key,
            now=now,
        ):
            raise _deny()
        return CombinedTechnicalKeyReceipt(
            sha256(wire).hexdigest(), bytes.fromhex(payload['public_key']), issued, expires
        )
    except Exception:
        raise _deny() from None
