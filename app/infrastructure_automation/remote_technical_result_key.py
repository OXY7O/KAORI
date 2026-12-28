"""Verify independently issued, distinct technical result public-key receipt.

No authority-file read, key selection or issuance. The future transaction
owner supplies a verified root, exact current attempt and rechecks receipt
currentness under the existing canonical authority locks.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_result_binding import TechnicalResultBinding
from app.infrastructure_automation.source import AutomationPilotDenied

_MAX_ATTEMPT = timedelta(seconds=90)
_KEY = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalKeyReceipt:
    fingerprint: str
    result_key: bytes
    issued_at: datetime
    expires_at: datetime


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Independent technical result key is unavailable or unqualified')


def qualify_attempt_window(not_before: datetime, not_after: datetime, now: datetime) -> None:
    if (
        any(not isinstance(value, datetime) or value.utcoffset() is None for value in (not_before, not_after, now))
        or not timedelta(0) < not_after - not_before <= _MAX_ATTEMPT
        or not not_before <= now < not_after
    ):
        raise _deny()


def verify_technical_key_receipt(
    wire: bytes,
    *,
    binding: TechnicalResultBinding,
    root_key: Ed25519PublicKey,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> TechnicalKeyReceipt:
    try:
        qualify_attempt_window(not_before, not_after, now)
        if type(binding) is not TechnicalResultBinding or not isinstance(root_key, Ed25519PublicKey):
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
            or payload['schema'] != 'kaori.automation.technical_result_key.v1'
            or payload['purpose'] != 'technical_observation_result'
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
        return TechnicalKeyReceipt(sha256(wire).hexdigest(), bytes.fromhex(payload['public_key']), issued, expires)
    except Exception:
        raise _deny() from None
