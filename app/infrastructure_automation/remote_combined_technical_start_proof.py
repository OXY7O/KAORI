"""Public receipt preparation and five-second worker possession proof are separate.

Source-only protocol primitives; no launch, broker, database transition or
installed route is registered here. Transaction owners must independently bind
the expected challenge and consume it exactly once before admitting a start.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStagedAttempt,
)
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    CombinedLifecycleObservation,
    lifecycle_statement,
    verify_lifecycle_observation,
)
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedKeyOffer,
    combined_key_offer_statement,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest


@dataclass(frozen=True, slots=True, repr=False)
class CombinedFreshStartContext:
    binding: CombinedTechnicalResultBinding
    attempt: CombinedStagedAttempt
    authority: CombinedControllerAuthority
    reservation: CombinedLaunchReservation
    offer: CombinedKeyOffer
    offer_issued_at: datetime
    observation: CombinedLifecycleObservation
    receipt_wire: bytes


@dataclass(frozen=True, slots=True, repr=False)
class CombinedFreshStartChallenge:
    nonce: str
    issued_at: datetime
    expires_at: datetime
    reviewer_signature: bytes


@dataclass(frozen=True, slots=True, repr=False)
class CombinedFreshStartProof:
    challenge: CombinedFreshStartChallenge
    signature: bytes


def _utc(value):
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def _deny():
    return ValueError('Combined fresh start proof refused')


def _context(context, now):
    if type(context) is not CombinedFreshStartContext or not _utc(now) or not _utc(context.offer_issued_at):
        raise _deny()
    binding, attempt, authority = context.binding, context.attempt, context.authority
    offer, observation, reservation = context.offer, context.observation, context.reservation
    if (
        type(binding) is not CombinedTechnicalResultBinding
        or type(attempt) is not CombinedStagedAttempt
        or type(authority) is not CombinedControllerAuthority
        or type(offer) is not CombinedKeyOffer
        or attempt.execution_authorized is not False
        or attempt.mutation_authorized is not False
        or attempt.job_public_id != binding.job_public_id
        or authority.replacement_evidence is not None
        or not attempt.consumed.consumed_at <= context.offer_issued_at <= observation.observed_at <= now
        or observation.observed_at >= context.offer_issued_at + timedelta(seconds=5)
        or offer.public_key != observation.offer_key
        or offer.public_key
        in (
            authority.result_root_key,
            authority.reviewer_key,
            authority.evidence.observer_key,
            authority.evidence.maker_key,
            authority.evidence.checker_key,
        )
        or not verify_lifecycle_observation(
            binding, attempt, observation, reservation, authority, phase='created', now=now
        )
        or not _digest(authority.reviewer_authority_ref)
        or not _digest(authority.result_root_authority_ref)
    ):
        raise _deny()
    receipt = verify_combined_technical_key_receipt(
        context.receipt_wire,
        binding=binding,
        root_key=Ed25519PublicKey.from_public_bytes(authority.result_root_key),
        not_before=context.offer_issued_at,
        not_after=attempt.consumed.expires_at,
        now=now,
    )
    if (
        receipt.result_key != offer.public_key
        or receipt.expires_at != attempt.consumed.expires_at
        or receipt.issued_at < observation.observed_at
    ):
        raise _deny()
    Ed25519PublicKey.from_public_bytes(offer.public_key).verify(
        offer.signature,
        combined_key_offer_statement(
            binding, reservation.task_id, offer.public_key, context.offer_issued_at, receipt.expires_at
        ),
    )
    return {
        'binding': binding.statement(),
        'consumption_fingerprint': attempt.consumption_fingerprint,
        'task_id': reservation.task_id,
        'launch_nonce': reservation.nonce,
        'container_id': observation.container_id,
        'worker_image_digest': observation.worker_image_digest,
        'offer_key': offer.public_key.hex(),
        'offer_issued_at': context.offer_issued_at.isoformat(),
        'offer_signature_fingerprint': sha256(offer.signature).hexdigest(),
        'observation_fingerprint': sha256(
            lifecycle_statement(binding, attempt, observation, observer_ref=authority.evidence.observer_authority_ref)
            + observation.signature
        ).hexdigest(),
        'receipt_fingerprint': receipt.fingerprint,
        'reviewer_key': authority.reviewer_key.hex(),
        'reviewer_authority_ref': authority.reviewer_authority_ref,
        'result_root_authority_ref': authority.result_root_authority_ref,
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _challenge_statement(context, challenge, now):
    if (
        type(challenge) is not CombinedFreshStartChallenge
        or not _digest(challenge.nonce)
        or not _utc(challenge.issued_at)
        or not _utc(challenge.expires_at)
        or not challenge.issued_at <= now < challenge.expires_at
        or challenge.issued_at < context.observation.observed_at
        or challenge.expires_at
        != min(
            challenge.issued_at + timedelta(seconds=5),
            context.observation.expires_at,
            context.attempt.consumed.expires_at,
        )
    ):
        raise _deny()
    # A challenge cannot be backdated to before receipt issuance.
    _context(context, challenge.issued_at)
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_start_challenge.v1',
            **_context(context, now),
            'nonce': challenge.nonce,
            'issued_at': challenge.issued_at.isoformat(),
            'expires_at': challenge.expires_at.isoformat(),
        }
    )


def issue_fresh_start_challenge(context, *, nonce, reviewer, now):
    try:
        if (
            not isinstance(reviewer, Ed25519PrivateKey)
            or reviewer.public_key().public_bytes_raw() != context.authority.reviewer_key
        ):
            return None
        challenge = CombinedFreshStartChallenge(
            nonce,
            now,
            min(now + timedelta(seconds=5), context.observation.expires_at, context.attempt.consumed.expires_at),
            b'',
        )
        return replace(challenge, reviewer_signature=reviewer.sign(_challenge_statement(context, challenge, now)))
    except Exception:
        return None


def fresh_start_response_statement(context, challenge, *, now):
    raw = _challenge_statement(context, challenge, now)
    Ed25519PublicKey.from_public_bytes(context.authority.reviewer_key).verify(challenge.reviewer_signature, raw)
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_start_possession.v1',
            'challenge_fingerprint': sha256(raw + challenge.reviewer_signature).hexdigest(),
            'nonce': challenge.nonce,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def verify_fresh_start_proof(context, proof, *, expected_nonce, clock, read_current):
    """Cryptographic/currentness predicate only; not a durable replay ledger."""
    try:
        if type(proof) is not CombinedFreshStartProof or proof.challenge.nonce != expected_nonce:
            return False
        if read_current() != context.attempt:
            return False
        statement = fresh_start_response_statement(context, proof.challenge, now=clock())
        Ed25519PublicKey.from_public_bytes(context.offer.public_key).verify(proof.signature, statement)
        # The second authenticated read must finish inside the same window.
        if read_current() != context.attempt:
            return False
        return fresh_start_response_statement(context, proof.challenge, now=clock()) == statement
    except Exception:
        return False
