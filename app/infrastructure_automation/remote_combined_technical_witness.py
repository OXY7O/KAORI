"""Independent purpose-bound combined witnesses; no native key selection or I/O."""

from __future__ import annotations

import json
import re
from datetime import datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_clock_witness import TechnicalClockWitness, _windows
from app.infrastructure_automation.remote_technical_context import TechnicalReviewContext
from app.infrastructure_automation.remote_technical_independent_witness import (
    WITNESS_PURPOSES,
    TechnicalWitnessAssessment,
    TechnicalWitnessInput,
    _dns,
    _native_ref,
    _network,
    _privilege,
)
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalReview
from app.infrastructure_automation.source import AutomationPilotDenied

_HEX = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined technical witness is unavailable or unqualified')


def verify_combined_technical_independent_witness(
    witness: TechnicalWitnessInput,
    *,
    purpose: str,
    context: TechnicalReviewContext,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    review: RemoteTechnicalReview,
    result_fingerprint: str,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> TechnicalWitnessAssessment:
    try:
        qualify_attempt_window(not_before, not_after, now)
        if (
            type(witness) is not TechnicalWitnessInput
            or purpose not in WITNESS_PURPOSES
            or not isinstance(witness.observer_key, Ed25519PublicKey)
            or type(witness.wire) is not bytes
            or not 0 < len(witness.wire) <= 32768
            or type(context) is not TechnicalReviewContext
            or type(binding) is not CombinedTechnicalResultBinding
            or type(review) is not RemoteTechnicalReview
        ):
            raise _deny()
        _native_ref(witness.authority_ref)
        _native_ref(result_fingerprint)
        context_ref = context.fingerprint(targets)
        if binding.target_review_fingerprint != context_ref:
            raise _deny()
        envelope = json.loads(witness.wire)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != witness.wire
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
                'context_fingerprint',
                'authority_ref',
                'issued_at',
                'expires_at',
                'observations',
            }
            or payload['schema'] != 'kaori.automation.combined_technical_independent_witness.v1'
            or payload['purpose'] != purpose
            or canonical_statement({'binding': payload['binding']})
            != canonical_statement({'binding': binding.statement()})
            or payload['result_fingerprint'] != result_fingerprint
            or payload['context_fingerprint'] != context_ref
            or payload['authority_ref'] != witness.authority_ref
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
            or type(payload['observations']) is not list
            or not 1 <= len(payload['observations']) <= 24
        ):
            raise _deny()
        issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
        if not not_before <= issued <= now < expires <= not_after or not verify_statement(
            canonical_statement(payload),
            issued_at=issued,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=witness.observer_key,
            now=now,
        ):
            raise _deny()
        rows = payload['observations']
        if purpose == 'dns_resolution':
            status = _dns(rows, context)
        elif purpose == 'network_path_policy':
            status = _network(rows, context)
        else:
            status = _privilege(rows, review)
        return TechnicalWitnessAssessment(sha256(witness.wire).hexdigest(), status)
    except Exception:
        raise _deny() from None


def verify_combined_technical_clock_witness(
    wire: bytes,
    *,
    binding: CombinedTechnicalResultBinding,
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
            type(binding) is not CombinedTechnicalResultBinding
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
            or payload['schema'] != 'kaori.automation.combined_technical_clock_reference.v1'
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
