"""Exact public worker challenge, possession response and signed start confirmation.

The challenge decoder derives the context from independently mounted authority
and the local key offer; the frame cannot select its own actor or worker key.
No native runner/material route is registered here.
"""

from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_start_admission import (
    FreshStartedAttempt,
    FreshStartReservation,
    _fresh_start_record,
    _reservation_record,
)
from app.infrastructure_automation.remote_combined_technical_start_proof import (
    CombinedFreshStartChallenge,
    CombinedFreshStartContext,
    CombinedFreshStartProof,
    fresh_start_response_statement,
)
from app.infrastructure_automation.remote_combined_technical_transport import (
    _attempt,
    _bytes,
    _data,
    _fields,
    _launch_observation,
    _obj,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority

_MAX = 65536


@dataclass(frozen=True, slots=True, repr=False)
class FreshWorkerConfirmation:
    started: FreshStartedAttempt
    confirmed_at: datetime
    reviewer_signature: bytes


def _reservation(row):
    r = _fields(row, FreshStartReservation)
    return FreshStartReservation(
        r['nonce'], r['fingerprint'], _timestamp(r['reserved_at']), _timestamp(r['expires_at'])
    )


def _challenge(row):
    c = _fields(row, CombinedFreshStartChallenge)
    return CombinedFreshStartChallenge(
        c['nonce'], _timestamp(c['issued_at']), _timestamp(c['expires_at']), _bytes(c['reviewer_signature'], length=64)
    )


def _proof(row):
    f = _fields(row, CombinedFreshStartProof)
    return CombinedFreshStartProof(_challenge(f['challenge']), _bytes(f['signature'], length=64))


def _started(row):
    s = _fields(row, FreshStartedAttempt)
    return FreshStartedAttempt(
        _attempt(s['attempt']),
        s['task_id'],
        _timestamp(s['started_at']),
        s['start_fingerprint'],
        _timestamp(s['verified_at']),
        s['execution_authorized'],
        s['mutation_authorized'],
    )


def fresh_worker_challenge_wire(context, reservation, challenge):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_worker_challenge.v1',
            'observation': _data(context.observation),
            'receipt': context.receipt_wire.hex(),
            'reservation': _data(reservation),
            'challenge': _data(challenge),
        }
    )


def decode_fresh_worker_challenge(raw, *, mounted, offer, offer_issued_at, now):
    try:
        if type(mounted) is not MountedCombinedAuthority:
            return None
        row = _obj(
            raw,
            {'observation', 'receipt', 'reservation', 'challenge'},
            limit=_MAX,
            schema='kaori.automation.combined_fresh_worker_challenge.v1',
        )
        c = CombinedFreshStartContext(
            mounted.binding,
            mounted.attempt,
            mounted.authority,
            mounted.reservation,
            offer,
            offer_issued_at,
            _launch_observation(row['observation']),
            _bytes(row['receipt'], maximum=16384),
        )
        reservation, challenge = _reservation(row['reservation']), _challenge(row['challenge'])
        record = _reservation_record(c, reservation.nonce, reservation.reserved_at)
        if (
            payload_fingerprint(record) != reservation.fingerprint
            or reservation.expires_at != _timestamp(record['expires_at'])
            or challenge.nonce != reservation.nonce
            or not reservation.reserved_at
            <= challenge.issued_at
            <= now
            < challenge.expires_at
            <= reservation.expires_at
            or fresh_worker_challenge_wire(c, reservation, challenge) != raw
        ):
            return None
        fresh_start_response_statement(c, challenge, now=now)
        return c, reservation, challenge
    except Exception:
        return None


def fresh_worker_response_wire(proof):
    return canonical_statement({'schema': 'kaori.automation.combined_fresh_worker_response.v1', 'proof': _data(proof)})


def decode_fresh_worker_response(raw, *, context, challenge, now):
    try:
        row = _obj(raw, {'proof'}, limit=_MAX, schema='kaori.automation.combined_fresh_worker_response.v1')
        proof = _proof(row['proof'])
        if proof.challenge != challenge or fresh_worker_response_wire(proof) != raw:
            return None
        statement = fresh_start_response_statement(context, challenge, now=now)
        Ed25519PublicKey.from_public_bytes(context.offer.public_key).verify(proof.signature, statement)
        return proof
    except Exception:
        return None


def _confirmation_statement(start, reservation, confirmation, now):
    c, proof = start.context, start.proof
    started = confirmation.started
    if (
        type(started) is not FreshStartedAttempt
        or not proof.challenge.issued_at
        <= started.verified_at
        <= confirmation.confirmed_at
        <= now
        < proof.challenge.expires_at
        or started.attempt != c.attempt
        or started.task_id != c.reservation.task_id
        or started.started_at != c.offer_issued_at
        or started.execution_authorized is not False
        or started.mutation_authorized is not False
    ):
        raise ValueError('Fresh worker confirmation refused')
    record = _fresh_start_record(start, reservation, started.verified_at)
    if payload_fingerprint(record) != started.start_fingerprint:
        raise ValueError('Fresh worker confirmation refused')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_worker_commit_confirmation.v1',
            'binding': c.binding.statement(),
            'consumption_fingerprint': c.attempt.consumption_fingerprint,
            'task_id': c.reservation.task_id,
            'launch_nonce': c.reservation.nonce,
            'reservation_fingerprint': reservation.fingerprint,
            'challenge_nonce': proof.challenge.nonce,
            'receipt_fingerprint': sha256(c.receipt_wire).hexdigest(),
            'start_fingerprint': started.start_fingerprint,
            'proof_fingerprint': record['fresh_proof_fingerprint'],
            'verified_at': started.verified_at.isoformat(),
            'confirmed_at': confirmation.confirmed_at.isoformat(),
            'expires_at': proof.challenge.expires_at.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def issue_fresh_worker_confirmation(start, reservation, started, *, reviewer, now):
    """Only an appointed reviewer may sign the exact checked commit readback."""
    try:
        if reviewer.public_key().public_bytes_raw() != start.context.authority.reviewer_key:
            return None
        value = FreshWorkerConfirmation(started, now, b'')
        return replace(value, reviewer_signature=reviewer.sign(_confirmation_statement(start, reservation, value, now)))
    except Exception:
        return None


def verify_fresh_worker_confirmation(confirmation, *, start, reservation, now):
    try:
        if type(confirmation) is not FreshWorkerConfirmation:
            return False
        statement = _confirmation_statement(start, reservation, confirmation, now)
        Ed25519PublicKey.from_public_bytes(start.context.authority.reviewer_key).verify(
            confirmation.reviewer_signature, statement
        )
        return True
    except Exception:
        return False


def fresh_worker_confirmation_wire(confirmation):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_worker_confirmed.v1',
            'confirmation': _data(confirmation),
        }
    )


def decode_fresh_worker_confirmation(raw, *, start, reservation, now):
    try:
        row = _obj(raw, {'confirmation'}, limit=_MAX, schema='kaori.automation.combined_fresh_worker_confirmed.v1')
        c = _fields(row['confirmation'], FreshWorkerConfirmation)
        value = FreshWorkerConfirmation(
            _started(c['started']), _timestamp(c['confirmed_at']), _bytes(c['reviewer_signature'], length=64)
        )
        return (
            value
            if fresh_worker_confirmation_wire(value) == raw
            and verify_fresh_worker_confirmation(value, start=start, reservation=reservation, now=now)
            else None
        )
    except Exception:
        return None


@dataclass(frozen=True, slots=True, repr=False)
class FreshWorkerAcceptance:
    accepted_at: datetime
    signature: bytes


def fresh_worker_acceptance_statement(start, reservation, confirmation, *, accepted_at):
    if not verify_fresh_worker_confirmation(confirmation, start=start, reservation=reservation, now=accepted_at):
        raise ValueError('Fresh worker acceptance refused')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_worker_acceptance.v1',
            'binding': start.context.binding.statement(),
            'consumption_fingerprint': start.context.attempt.consumption_fingerprint,
            'launch_nonce': start.context.reservation.nonce,
            'challenge_nonce': reservation.nonce,
            'reservation_fingerprint': reservation.fingerprint,
            'start_fingerprint': confirmation.started.start_fingerprint,
            'confirmation_fingerprint': sha256(fresh_worker_confirmation_wire(confirmation)).hexdigest(),
            'accepted_at': accepted_at.isoformat(),
            'expires_at': start.proof.challenge.expires_at.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def verify_historical_worker_acceptance(acceptance, *, start, reservation, confirmation, now):
    """Verify signed acceptance at its original time; does not establish current authority."""
    try:
        if type(acceptance) is not FreshWorkerAcceptance or acceptance.accepted_at > now:
            return False
        statement = fresh_worker_acceptance_statement(
            start, reservation, confirmation, accepted_at=acceptance.accepted_at
        )
        Ed25519PublicKey.from_public_bytes(start.context.offer.public_key).verify(acceptance.signature, statement)
        return True
    except Exception:
        return False


def fresh_worker_acceptance_wire(acceptance):
    return canonical_statement(
        {'schema': 'kaori.automation.combined_fresh_worker_accepted.v1', 'acceptance': _data(acceptance)}
    )


def decode_fresh_worker_acceptance(raw, *, start, reservation, confirmation, now):
    try:
        row = _obj(raw, {'acceptance'}, limit=_MAX, schema='kaori.automation.combined_fresh_worker_accepted.v1')
        value = _fields(row['acceptance'], FreshWorkerAcceptance)
        accepted = FreshWorkerAcceptance(_timestamp(value['accepted_at']), _bytes(value['signature'], length=64))
        return (
            accepted
            if (
                now < start.proof.challenge.expires_at
                and fresh_worker_acceptance_wire(accepted) == raw
                and verify_historical_worker_acceptance(
                    accepted, start=start, reservation=reservation, confirmation=confirmation, now=now
                )
            )
            else None
        )
    except Exception:
        return None
