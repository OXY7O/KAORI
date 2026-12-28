"""Exact fresh owner write packet/response; no cold dispatch or legacy fallback."""

import json
from datetime import UTC, datetime

from app.bootstrap.combined_technical_fresh_start_request import (
    _ROLE_OPERATION,
    MAX_FRESH_REQUEST,
    decode_fresh_owner_request,
    fresh_owner_ref,
    run_bound_fresh_owner,
)
from app.bootstrap.combined_technical_fresh_start_request import (
    prove_fresh_owner as prove_fresh_owner,
)
from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_start_admission import (
    CombinedFreshWorkerStart,
    FreshStartedAttempt,
    FreshStartReservation,
    _fresh_start_record,
    _reservation_record,
)
from app.infrastructure_automation.remote_combined_technical_transport import _attempt, _data, _fields
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer.worker_authority_principals import RoleProof
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_PACKET = 2 * MAX_FRESH_REQUEST + 16384
ACTIONS = {'reserve': _ROLE_OPERATION, 'start': _ROLE_OPERATION, 'confirm': _ROLE_OPERATION}


def fresh_owner_packet(raw, proof):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_FRESH_REQUEST or type(proof) is not RoleProof:
        raise ValueError('Exact fresh owner packet required')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_owner_transport.v1',
            'request': raw.hex(),
            'reviewer': encode_read_proof(proof).hex(),
        }
    )


def _decode_packet(raw, nonce):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        row = json.loads(raw)
        body = bytes.fromhex(row['request'])
        proof = decode_read_proof(bytes.fromhex(row['reviewer']), expected_nonce=nonce)
        return (body, proof) if proof is not None and fresh_owner_packet(body, proof) == raw else None
    except Exception:
        return None


def fresh_owner_outcome_wire(outcome, nonce):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_owner_result.v1',
            'nonce': nonce,
            'status': outcome.status,
            'fingerprint': outcome.fingerprint,
            'value': _data(outcome.value) if outcome.value is not None else None,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def execute_fresh_owner(p, native, *, nonce, raw, read_pins, clock=lambda: datetime.now(UTC)):
    packet = _decode_packet(raw, nonce)
    outcome = VerifiedOwnerOutcome('refused')
    if packet is not None:
        body, proof = packet
        outcome = run_bound_fresh_owner(p, native, body, proof, nonce=nonce, read_pins=read_pins, clock=clock)
    return fresh_owner_outcome_wire(outcome, nonce)


def decode_fresh_owner_outcome(raw, p, body, *, nonce, now, read_pins):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        obj = json.loads(raw)
        status, ref, value = obj['status'], obj['fingerprint'], obj['value']
        if status == 'refused':
            if ref is not None or value is not None:
                return None
        elif status in ('commit-unknown', 'committed-unverified'):
            if not _digest(ref) or value is not None:
                return None
        elif status == 'committed':
            request = decode_fresh_owner_request(body, p, read_pins=read_pins, now=now)
            if request is None or not _digest(ref):
                return None
            c = request.context
            if request.operation == 'reserve':
                row = _fields(value, FreshStartReservation)
                value = FreshStartReservation(
                    row['nonce'], row['fingerprint'], _timestamp(row['reserved_at']), _timestamp(row['expires_at'])
                )
                record = _reservation_record(c, request.nonce, value.reserved_at)
                if (
                    value.nonce != request.nonce
                    or value.fingerprint != ref
                    or payload_fingerprint(record) != ref
                    or value.expires_at != _timestamp(record['expires_at'])
                    or not value.reserved_at <= now < value.expires_at
                ):
                    return None
            elif request.operation == 'confirm':
                from app.infrastructure_automation.remote_combined_technical_controller import CombinedStartedAttempt

                row = _fields(value, CombinedStartedAttempt)
                value = CombinedStartedAttempt(
                    _attempt(row['attempt']),
                    row['task_id'],
                    _timestamp(row['started_at']),
                    row['start_fingerprint'],
                    row['execution_authorized'],
                    row['mutation_authorized'],
                )
                expected = request.confirmation.started
                if (
                    value
                    != CombinedStartedAttempt(
                        expected.attempt, expected.task_id, expected.started_at, expected.start_fingerprint
                    )
                    or value.start_fingerprint != ref
                    or now >= request.reservation.expires_at
                ):
                    return None
            else:
                row = _fields(value, FreshStartedAttempt)
                value = FreshStartedAttempt(
                    _attempt(row['attempt']),
                    row['task_id'],
                    _timestamp(row['started_at']),
                    row['start_fingerprint'],
                    _timestamp(row['verified_at']),
                    row['execution_authorized'],
                    row['mutation_authorized'],
                )
                if (
                    value.attempt != c.attempt
                    or value.task_id != c.reservation.task_id
                    or value.started_at != c.offer_issued_at
                    or value.start_fingerprint != ref
                    or value.execution_authorized is not False
                    or value.mutation_authorized is not False
                    or not value.verified_at <= now < request.proof.challenge.expires_at
                    or payload_fingerprint(
                        _fresh_start_record(
                            CombinedFreshWorkerStart(c, request.proof), request.reservation, value.verified_at
                        )
                    )
                    != ref
                ):
                    return None
        else:
            return None
        outcome = VerifiedOwnerOutcome(status, ref, value)
        return outcome if fresh_owner_outcome_wire(outcome, nonce) == raw else None
    except Exception:
        return None


def invoke_fresh_owner(bound, raw, *, read_pins, exchange, clock=None, capture_committed=None):
    """Use an existing prepared role exchange only. Capture exact checked committed reply."""
    from scripts.devcontainer.worker_combined_technical_owner_transport import invoke_verified_combined_owner

    if not callable(exchange):
        return VerifiedOwnerOutcome('refused')
    replies = []

    def dispatch(operation, body, timeout, nonce):
        value = exchange(operation, body, timeout, nonce)
        if operation == 'combined-fresh-owner-run':
            replies.append((nonce, value))
        return value

    result = invoke_verified_combined_owner(
        bound,
        raw,
        read_pins=read_pins,
        clock=clock,
        exchange=dispatch,
        decode_request=decode_fresh_owner_request,
        actions=ACTIONS,
        request_ref=fresh_owner_ref,
        encode_packet=fresh_owner_packet,
        decode_outcome=decode_fresh_owner_outcome,
        prove_operation='combined-fresh-owner-prove',
        run_operation='combined-fresh-owner-run',
        write_operation=('reserve', 'start', 'confirm'),
        outcome_type=VerifiedOwnerOutcome,
        max_packet=MAX_PACKET,
    )
    if result.status == 'committed':
        if len(replies) != 1:
            return VerifiedOwnerOutcome('committed-unverified', result.fingerprint)
        if capture_committed is not None:
            capture_committed(*replies[0])
    return result


def fresh_review_frame(operation, request, owner_nonce, owner_reply):
    if (
        operation not in ('challenge', 'confirm')
        or not _digest(owner_nonce)
        or type(request) is not bytes
        or not 0 < len(request) <= MAX_FRESH_REQUEST
        or type(owner_reply) is not bytes
        or not 0 < len(owner_reply) <= MAX_PACKET
    ):
        raise ValueError('Exact fresh reviewer readback required')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_fresh_owner_review.v1',
            'operation': operation,
            'request': request.hex(),
            'owner_nonce': owner_nonce,
            'owner_reply': owner_reply.hex(),
        }
    )


def fresh_review_fields(raw):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 2 * (MAX_FRESH_REQUEST + MAX_PACKET) + 1024:
            return None
        row = json.loads(raw)
        request, reply = bytes.fromhex(row['request']), bytes.fromhex(row['owner_reply'])
        fields = row['operation'], request, row['owner_nonce'], reply
        return fields if fresh_review_frame(*fields) == raw else None
    except Exception:
        return None


def review_fresh_outcome(p, reviewer, raw, *, now, read_pins):
    """Return public challenge or exact signed commit confirmation from validated owner reply."""
    from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
        fresh_worker_challenge_wire,
        fresh_worker_confirmation_wire,
        issue_fresh_worker_confirmation,
    )
    from app.infrastructure_automation.remote_combined_technical_start_proof import issue_fresh_start_challenge

    try:
        fields = fresh_review_fields(raw)
        if fields is None or reviewer.public_key().public_bytes_raw() != p.reviewer_key:
            return None
        operation, body, nonce, reply = fields
        request = decode_fresh_owner_request(body, p, read_pins=read_pins, now=now)
        observed = decode_fresh_owner_outcome(reply, p, body, nonce=nonce, now=now, read_pins=read_pins)
        if request is None or observed is None or observed.status != 'committed':
            return None
        if operation == 'challenge' and request.operation == 'reserve':
            reservation = observed.value
            challenge = issue_fresh_start_challenge(
                request.context, nonce=reservation.nonce, reviewer=reviewer, now=now
            )
            if challenge is None:
                return None
            return fresh_worker_challenge_wire(request.context, reservation, challenge), reservation, challenge
        if operation == 'confirm' and request.operation == 'start':
            confirmation = issue_fresh_worker_confirmation(
                CombinedFreshWorkerStart(request.context, request.proof),
                request.reservation,
                observed.value,
                reviewer=reviewer,
                now=now,
            )
            if confirmation is None:
                return None
            return fresh_worker_confirmation_wire(confirmation), observed.value, confirmation
        return None
    except Exception:
        return None
