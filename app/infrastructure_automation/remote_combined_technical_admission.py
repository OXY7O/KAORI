"""Combined operation admission proof, distinct from facts activation.

A deployment-owned reader must independently resolve current purpose keys,
authority expiry, worker measurement and request intent. These helpers verify
the exact signed bytes; they never issue keys or grant transport authority.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.infrastructure_automation.source import AutomationPilotDenied

_HEX = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_FRESHNESS = timedelta(seconds=60)
_ATTEMPT = timedelta(seconds=90)
_FLAGS = {'execution_authorized': False, 'mutation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class CombinedAttemptEvidence:
    observer_key: bytes
    maker_key: bytes
    checker_key: bytes
    observer_authority_ref: str
    maker_authority_ref: str
    checker_authority_ref: str
    checker_id: int
    authority_not_after: datetime
    measurement_wire: bytes
    intent_wire: bytes
    maker_signature: bytes
    checker_signature: bytes


@dataclass(frozen=True, slots=True, repr=False)
class CombinedConsumedAttempt:
    measurement_fingerprint: str
    intent_fingerprint: str
    authority_fingerprint: str
    consumed_at: datetime
    freshness_expires_at: datetime
    expires_at: datetime
    use_limit: int = 1
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined technical attempt admission is unavailable or unqualified')


def _digest(value: object) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


def _utc(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _decode(wire: bytes, limit: int) -> dict:
    if type(wire) is not bytes or not 0 < len(wire) <= limit:
        raise _deny()
    data = json.loads(wire)
    if type(data) is not dict or canonical_statement(data) != wire:
        raise _deny()
    return data


def combined_attempt_scope(binding: CombinedTechnicalResultBinding, targets: tuple[RemoteFactsTarget, ...]) -> dict:
    """Exclude only derived fingerprints to avoid circular signatures."""
    if type(
        binding
    ) is not CombinedTechnicalResultBinding or binding.targets_fingerprint != technical_targets_fingerprint(targets):
        raise _deny()
    scope = binding.statement()
    for name in ('runtime_evidence_fingerprint', 'attempt_authority_fingerprint', 'parameter_fingerprint'):
        del scope[name]
    return scope


def combined_intent_role_statement(intent: dict, role: str) -> bytes:
    if type(intent) is not dict or role not in ('maker', 'checker'):
        raise _deny()
    return canonical_statement(
        {'schema': 'kaori.automation.combined_technical_attempt_decision.v1', 'role': role, 'intent': intent}
    )


def verify_combined_attempt_admission(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    evidence: CombinedAttemptEvidence,
    consumed_at: datetime,
) -> CombinedConsumedAttempt:
    """Authenticate the exact independently signed intent at the original consume time.

    The durable owner records one consumption under a canonical lock and
    subsequently checks that record and current authority before each transition.
    No replay protection follows from a valid stateless signature alone.
    """
    try:
        scope = combined_attempt_scope(binding, targets)
        if type(evidence) is not CombinedAttemptEvidence:
            raise _deny()
        keys = (evidence.observer_key, evidence.maker_key, evidence.checker_key)
        refs = (evidence.observer_authority_ref, evidence.maker_authority_ref, evidence.checker_authority_ref)
        if (
            any(type(key) is not bytes or len(key) != 32 for key in keys)
            or len(set(keys)) != 3
            or not all(_digest(ref) for ref in refs)
            or len(set(refs)) != 3
            or type(evidence.checker_id) is not int
            or evidence.checker_id <= 0
            or evidence.checker_id == binding.actor_id
            or not _utc(consumed_at)
            or not _utc(evidence.authority_not_after)
            or consumed_at >= evidence.authority_not_after
        ):
            raise _deny()
        envelope = _decode(evidence.measurement_wire, 16384)
        if set(envelope) != {'payload', 'signature'}:
            raise _deny()
        measurement, signature = envelope['payload'], envelope['signature']
        if (
            type(measurement) is not dict
            or set(measurement)
            != {
                'schema',
                'scope',
                'observer_authority_ref',
                'native_measurement_ref',
                'measured_at',
                'freshness_expires_at',
                'runtime_activation_authorized',
                *_FLAGS,
            }
            or measurement['schema'] != 'kaori.automation.combined_technical_measurement.v1'
            or canonical_statement({'scope': measurement['scope']}) != canonical_statement({'scope': scope})
            or measurement['observer_authority_ref'] != evidence.observer_authority_ref
            or not _digest(measurement['native_measurement_ref'])
            or any(measurement[key] is not False for key in (*_FLAGS, 'runtime_activation_authorized'))
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
        ):
            raise _deny()
        measured, fresh = _timestamp(measurement['measured_at']), _timestamp(measurement['freshness_expires_at'])
        if (
            not timedelta(0) < fresh - measured <= _FRESHNESS
            or not measured <= consumed_at < fresh
            or not verify_statement(
                canonical_statement(measurement),
                issued_at=measured,
                expires_at=fresh,
                signature=bytes.fromhex(signature),
                verification_key=Ed25519PublicKey.from_public_bytes(evidence.observer_key),
                now=consumed_at,
            )
        ):
            raise _deny()
        measurement_ref = sha256(evidence.measurement_wire).hexdigest()
        if measurement_ref != binding.runtime_evidence_fingerprint:
            raise _deny()
        intent = _decode(evidence.intent_wire, 16384)
        if (
            set(intent)
            != {
                'schema',
                'scope',
                'measurement_fingerprint',
                'maker_authority_ref',
                'checker_authority_ref',
                'checker_id',
                'freshness_expires_at',
                'not_after',
                'max_seconds',
                'use_limit',
                *_FLAGS,
            }
            or intent['schema'] != 'kaori.automation.combined_technical_attempt_intent.v1'
            or canonical_statement({'scope': intent['scope']}) != canonical_statement({'scope': scope})
            or intent['measurement_fingerprint'] != measurement_ref
            or intent['maker_authority_ref'] != evidence.maker_authority_ref
            or intent['checker_authority_ref'] != evidence.checker_authority_ref
            or type(intent['checker_id']) is not int
            or intent['checker_id'] != evidence.checker_id
            or intent['freshness_expires_at'] != fresh.isoformat()
            or type(intent['max_seconds']) is not int
            or intent['max_seconds'] != 90
            or type(intent['use_limit']) is not int
            or intent['use_limit'] != 1
            or any(intent[key] is not False for key in _FLAGS)
        ):
            raise _deny()
        ceiling = _timestamp(intent['not_after'])
        if not consumed_at < ceiling <= min(fresh + _ATTEMPT, evidence.authority_not_after):
            raise _deny()
        intent_ref = sha256(evidence.intent_wire).hexdigest()
        if intent_ref != binding.attempt_authority_fingerprint:
            raise _deny()
        for role, key, proof in (
            ('maker', evidence.maker_key, evidence.maker_signature),
            ('checker', evidence.checker_key, evidence.checker_signature),
        ):
            if type(proof) is not bytes or len(proof) != 64:
                raise _deny()
            Ed25519PublicKey.from_public_bytes(key).verify(proof, combined_intent_role_statement(intent, role))
        fingerprint = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.combined_technical_consumed_authority.v1',
                    'measurement_fingerprint': measurement_ref,
                    'intent_fingerprint': intent_ref,
                    'keys': [key.hex() for key in keys],
                    'authority_refs': list(refs),
                    'authority_not_after': evidence.authority_not_after.isoformat(),
                    'maker_signature': evidence.maker_signature.hex(),
                    'checker_signature': evidence.checker_signature.hex(),
                    'consumed_at': consumed_at.isoformat(),
                }
            )
        ).hexdigest()
        return CombinedConsumedAttempt(
            measurement_ref, intent_ref, fingerprint, consumed_at, fresh, min(consumed_at + _ATTEMPT, ceiling)
        )
    except Exception:
        raise _deny() from None
