"""Independently signed reference clock observation for the exact technical result.

The verifier never issues or selects observer keys. A future canonical
owner must resolve purpose-specific current observer authority and bind
native reference timing before accepting this candidate evidence.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_result_binding import (
    TechnicalResultBinding,
    technical_targets_fingerprint,
)
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.source import AutomationPilotDenied

_MAX_REFERENCE_WINDOW_MS = 5000
_HEX = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalClockWitness:
    fingerprint: str
    windows: tuple[tuple[str, int, int], ...]
    execution_authorized: bool = False

    def reference_windows(self) -> dict[str, tuple[int, int]]:
        return {asset: (start, end) for asset, start, end in self.windows}


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Independent technical clock witness is unavailable or unqualified')


def _windows(
    rows: object, targets: tuple[RemoteFactsTarget, ...], *, not_before: datetime, issued_at: datetime
) -> tuple[tuple[str, int, int], ...]:
    expected = _qualified_targets(targets)
    assets = {target.asset_id for target in expected.values()}
    if type(rows) is not list or len(rows) != 3:
        raise _deny()
    earliest = int(not_before.timestamp() * 1000)
    latest = int(issued_at.timestamp() * 1000)
    seen = set()
    windows = []
    for row in rows:
        if (
            type(row) is not dict
            or set(row) != {'asset_id', 'before_epoch_ms', 'after_epoch_ms'}
            or type(row['asset_id']) is not str
            or row['asset_id'] not in assets
            or row['asset_id'] in seen
            or type(row['before_epoch_ms']) is not int
            or type(row['after_epoch_ms']) is not int
            or not earliest <= row['before_epoch_ms'] <= row['after_epoch_ms'] <= latest
            or row['after_epoch_ms'] - row['before_epoch_ms'] > _MAX_REFERENCE_WINDOW_MS
        ):
            raise _deny()
        seen.add(row['asset_id'])
        windows.append((row['asset_id'], row['before_epoch_ms'], row['after_epoch_ms']))
    if seen != assets:
        raise _deny()
    return tuple(sorted(windows))


def verify_technical_clock_witness(
    wire: bytes,
    *,
    binding: TechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    result_fingerprint: str,
    reference_authority_ref: str,
    observer_key: Ed25519PublicKey,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> TechnicalClockWitness:
    try:
        qualify_attempt_window(not_before, not_after, now)
        if (
            type(binding) is not TechnicalResultBinding
            or not isinstance(observer_key, Ed25519PublicKey)
            or binding.targets_fingerprint != technical_targets_fingerprint(targets)
            or type(result_fingerprint) is not str
            or _HEX.fullmatch(result_fingerprint) is None
            or type(reference_authority_ref) is not str
            or _HEX.fullmatch(reference_authority_ref) is None
            or type(wire) is not bytes
            or not 0 < len(wire) <= 16384
        ):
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
            or set(payload)
            != {
                'schema',
                'purpose',
                'binding',
                'result_fingerprint',
                'reference_authority_ref',
                'reference_synchronized',
                'windows',
                'issued_at',
                'expires_at',
            }
            or payload['schema'] != 'kaori.automation.technical_clock_reference.v1'
            or payload['purpose'] != 'independent_clock_reference'
            or canonical_statement({'binding': payload['binding']})
            != canonical_statement({'binding': binding.statement()})
            or payload['result_fingerprint'] != result_fingerprint
            or payload['reference_authority_ref'] != reference_authority_ref
            or payload['reference_synchronized'] is not True
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
        ):
            raise _deny()
        issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
        if not not_before <= issued <= now < expires <= not_after or not verify_statement(
            canonical_statement(payload),
            issued_at=issued,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=observer_key,
            now=now,
        ):
            raise _deny()
        return TechnicalClockWitness(
            sha256(wire).hexdigest(),
            _windows(
                payload['windows'],
                targets,
                not_before=not_before,
                issued_at=issued,
            ),
        )
    except Exception:
        raise _deny() from None
