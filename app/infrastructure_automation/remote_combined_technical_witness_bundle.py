"""Public independent witness bundle intake, not a live producer.

The separate deployment owner supplies the independently admitted appointment.
The bundle can carry signed evidence only, never a candidate key, authority
reference, command, credential, or permission. The canonical result summary
still verifies every signature, time window and exact observation separately.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_witness_authority import (
    CLOCK_PURPOSE,
    CombinedWitnessAppointment,
    qualify_combined_witness_appointment,
)
from app.infrastructure_automation.remote_technical_independent_witness import WITNESS_PURPOSES, TechnicalWitnessInput
from app.infrastructure_automation.source import AutomationPilotDenied

_SCHEMA = 'kaori.automation.combined_technical_witness_bundle.v1'
_HEX = re.compile(r'[a-f0-9]+')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedWitnessBundle:
    witnesses: dict[str, TechnicalWitnessInput]
    clock_reference_wire: bytes | None = None
    clock_observer_key: Ed25519PublicKey | None = None
    clock_reference_authority_ref: str | None = None


def _deny():
    return AutomationPilotDenied('Combined independent witness bundle unavailable or unqualified')


def _proof(value, limit):
    if type(value) is not str or not 0 < len(value) <= limit * 2 or len(value) % 2 or _HEX.fullmatch(value) is None:
        raise _deny()
    return bytes.fromhex(value)


def decode_combined_witness_bundle(
    wire: bytes,
    *,
    appointment: CombinedWitnessAppointment,
    binding: CombinedTechnicalResultBinding,
    result_fingerprint: str,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
    excluded_keys: tuple[bytes, ...],
) -> CombinedWitnessBundle:
    try:
        if (
            type(wire) is not bytes
            or not 0 < len(wire) <= 262144
            or type(result_fingerprint) is not str
            or len(result_fingerprint) != 64
            or _HEX.fullmatch(result_fingerprint) is None
        ):
            raise _deny()
        qualified = qualify_combined_witness_appointment(
            appointment,
            binding=binding,
            not_before=not_before,
            not_after=not_after,
            now=now,
            excluded_keys=excluded_keys,
        )
        obj = json.loads(wire)
        if (
            type(obj) is not dict
            or set(obj) != {'schema', 'binding', 'result_fingerprint', 'appointment_fingerprint', 'witnesses', 'clock'}
            or obj['schema'] != _SCHEMA
            or canonical_statement(obj) != wire
            or canonical_statement({'binding': obj['binding']}) != canonical_statement({'binding': binding.statement()})
            or obj['result_fingerprint'] != result_fingerprint
            or obj['appointment_fingerprint'] != appointment.expected_fingerprint
            or type(obj['witnesses']) is not dict
            or set(obj['witnesses']) - WITNESS_PURPOSES
            or (not obj['witnesses'] and obj['clock'] is None)
        ):
            raise _deny()
        pins = qualified.pins
        witnesses = {
            purpose: TechnicalWitnessInput(
                _proof(value, 32768),
                Ed25519PublicKey.from_public_bytes(pins[purpose].public_key),
                pins[purpose].authority_ref,
            )
            for purpose, value in obj['witnesses'].items()
        }
        if obj['clock'] is None:
            return CombinedWitnessBundle(witnesses)
        clock = pins[CLOCK_PURPOSE]
        return CombinedWitnessBundle(
            witnesses,
            _proof(obj['clock'], 16384),
            Ed25519PublicKey.from_public_bytes(clock.public_key),
            clock.authority_ref,
        )
    except Exception:
        raise _deny() from None
