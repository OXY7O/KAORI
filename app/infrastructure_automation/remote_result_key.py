"""Independent result-key receipt candidate (#5557), not execution admission."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import (
    RemoteResultBinding,
    RemoteResultReview,
    _binding,
    _timestamp,
    verify_remote_result_handoff,
)
from app.infrastructure_automation.remote_runtime_measurement import _AUTHORITY_DIR, RuntimeMeasurementEvidence
from app.infrastructure_automation.source import AutomationPilotDenied
from app.integrations.secrets_management.secrets_pki.providers.credential_version_proof import (
    canonical_statement,
    verify_statement,
)
from app.security.authority_files import read_authority_file

_SCHEMA = 'kaori.automation.remote_result_key.v1'
_HEX = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class _ResultKeyReceipt:
    fingerprint: str
    root_key: bytes
    result_key: bytes
    issued_at: datetime
    expires_at: datetime


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Independent remote result key is unavailable or unqualified')


def _read_receipt(
    binding: RemoteResultBinding, measurement: RuntimeMeasurementEvidence, *, now: datetime
) -> _ResultKeyReceipt:
    selector = _binding(binding)
    if (
        type(measurement) is not RuntimeMeasurementEvidence
        or measurement.fingerprint != binding.runtime_evidence_fingerprint
        or measurement.runtime_activation_authorized is not False
        or measurement.execution_authorized is not False
        or measurement.mutation_authorized is not False
        or any(value.utcoffset() is None for value in (measurement.measured_at, measurement.expires_at, now))
        or not measurement.measured_at <= now < measurement.expires_at
        or now - measurement.measured_at > timedelta(seconds=60)
    ):
        raise _deny()
    selector_statement: dict[str, object] = {**selector}
    name = 'result-key-' + sha256(canonical_statement(selector_statement)).hexdigest() + '.json'
    pin = read_authority_file(_AUTHORITY_DIR, 'runtime-root.pub')
    raw = read_authority_file(_AUTHORITY_DIR, name)
    if pin is None or raw is None:
        raise _deny()
    root = pin.decode('ascii').strip()
    envelope = json.loads(raw)
    if (
        _HEX.fullmatch(root) is None
        or type(envelope) is not dict
        or set(envelope) != {'payload', 'signature'}
        or canonical_statement(envelope) != raw.strip()
    ):
        raise _deny()
    payload, signature = envelope['payload'], envelope['signature']
    if (
        type(payload) is not dict
        or set(payload) != {'schema', 'state', 'binding', 'public_key', 'issued_at', 'expires_at'}
        or payload['schema'] != _SCHEMA
        or payload['state'] != 'active'
        or canonical_statement({'binding': payload['binding']}) != canonical_statement({'binding': selector})
        or type(signature) is not str
        or _SIGNATURE.fullmatch(signature) is None
        or type(payload['public_key']) is not str
        or _HEX.fullmatch(payload['public_key']) is None
        or payload['public_key'] == root
    ):
        raise _deny()
    issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
    if not (
        measurement.measured_at <= issued <= now < expires <= measurement.expires_at
        and timedelta(0) < expires - issued <= timedelta(minutes=5)
        and verify_statement(
            canonical_statement(payload),
            issued_at=issued,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(root)),
            now=now,
        )
    ):
        raise _deny()
    return _ResultKeyReceipt(
        sha256(raw.strip()).hexdigest(), bytes.fromhex(root), bytes.fromhex(payload['public_key']), issued, expires
    )


def verify_independently_bound_result(
    wire: bytes,
    *,
    binding: RemoteResultBinding,
    measurement: RuntimeMeasurementEvidence,
    targets: tuple[RemoteFactsTarget, ...],
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> RemoteResultReview:
    """Verify against exact independently signed public key, never a payload key.

    Caller must resolve the current canonical measurement and job scope under
    locks, and perform one-time consumption. Receipt reread detects observed
    rotation/revocation, not future changes. No private key or runtime I/O.
    """
    try:
        receipt = _read_receipt(binding, measurement, now=now)
        result = verify_remote_result_handoff(
            wire,
            binding=binding,
            targets=targets,
            verification_key=Ed25519PublicKey.from_public_bytes(receipt.result_key),
            not_before=max(not_before, receipt.issued_at),
            not_after=min(not_after, receipt.expires_at),
            now=now,
        )
        if _read_receipt(binding, measurement, now=now) != receipt:
            raise _deny()
        return result
    except Exception:
        raise _deny() from None
