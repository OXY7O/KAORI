"""Source-only independent observer appointment qualification.

The protected deployment owner must read the exact appointment and its
verification root from independently admitted, immutable authority. No
observer is appointed by a result, browser, worker or this module. Neither
the fixture nor this parser provisions a native key or enables collection.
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
from app.infrastructure_automation.remote_technical_independent_witness import WITNESS_PURPOSES
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.source import AutomationPilotDenied

CLOCK_PURPOSE = 'independent_clock_reference'
PURPOSES = WITNESS_PURPOSES | {CLOCK_PURPOSE}
_SCHEMA = 'kaori.automation.combined_technical_observer_appointment.v1'
_HEX = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedWitnessAppointment:
    # All three values are protected owner readback, never supplied by the witness.
    wire: bytes
    expected_fingerprint: str
    root_public_key: bytes


@dataclass(frozen=True, slots=True, repr=False)
class CombinedWitnessPin:
    public_key: bytes
    authority_ref: str


@dataclass(frozen=True, slots=True, repr=False)
class QualifiedCombinedWitnessAppointment:
    pins: dict[str, CombinedWitnessPin]
    issued_at: datetime
    expires_at: datetime


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Independent technical observer appointment unavailable or unqualified')


def qualify_combined_witness_appointment(
    appointment: CombinedWitnessAppointment,
    *,
    binding: CombinedTechnicalResultBinding,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
    excluded_keys: tuple[bytes, ...] = (),
) -> QualifiedCombinedWitnessAppointment:
    """Verify all four purpose pins independent of result/worker keys.

    The exact digest and root are separate admitted owner inputs. A correctly
    signed witness cannot manufacture an appointment, extend its window,
    or choose its own verification key.
    """
    try:
        qualify_attempt_window(not_before, not_after, now)
        if (
            type(appointment) is not CombinedWitnessAppointment
            or type(binding) is not CombinedTechnicalResultBinding
            or type(appointment.wire) is not bytes
            or not 0 < len(appointment.wire) <= 16384
            or type(appointment.expected_fingerprint) is not str
            or _HEX.fullmatch(appointment.expected_fingerprint) is None
            or sha256(appointment.wire).hexdigest() != appointment.expected_fingerprint
            or type(appointment.root_public_key) is not bytes
            or len(appointment.root_public_key) != 32
            or type(excluded_keys) is not tuple
            or any(type(key) is not bytes or len(key) != 32 for key in excluded_keys)
            or appointment.root_public_key in excluded_keys
        ):
            raise _deny()
        envelope = json.loads(appointment.wire)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != appointment.wire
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
                'pins',
                'issued_at',
                'expires_at',
                'execution_authorized',
                'mutation_authorized',
            }
            or payload['schema'] != _SCHEMA
            or payload['purpose'] != 'combined_technical_observer_appointment'
            or canonical_statement({'binding': payload['binding']})
            != canonical_statement({'binding': binding.statement()})
            or payload['execution_authorized'] is not False
            or payload['mutation_authorized'] is not False
            or type(payload['pins']) is not dict
            or set(payload['pins']) != PURPOSES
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
            verification_key=Ed25519PublicKey.from_public_bytes(appointment.root_public_key),
            now=now,
        ):
            raise _deny()
        keys = {*excluded_keys, appointment.root_public_key}
        refs: set[str] = set()
        pins = {}
        for purpose, row in sorted(payload['pins'].items()):
            if (
                type(row) is not dict
                or set(row) != {'public_key', 'authority_ref'}
                or type(row['public_key']) is not str
                or _HEX.fullmatch(row['public_key']) is None
                or type(row['authority_ref']) is not str
                or _HEX.fullmatch(row['authority_ref']) is None
                or row['authority_ref'] in refs
            ):
                raise _deny()
            key = bytes.fromhex(row['public_key'])
            Ed25519PublicKey.from_public_bytes(key)
            if key in keys:
                raise _deny()
            keys.add(key)
            refs.add(row['authority_ref'])
            pins[purpose] = CombinedWitnessPin(key, row['authority_ref'])
        return QualifiedCombinedWitnessAppointment(pins, issued, expires)
    except Exception:
        raise _deny() from None
