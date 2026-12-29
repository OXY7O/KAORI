"""Fixed private v4 start-owner reviewer challenge and DB-only operation."""

from __future__ import annotations

import json
from datetime import timedelta

from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome
from app.bootstrap.combined_technical_start_operator import (
    MAX_START_REQUEST,
    START_ACTIONS,
    decode_start_owner_request,
    decode_started_wire,
    run_combined_start_owner,
    start_owner_ref,
    started_wire,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_principals import RoleProof, role_statement
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_PACKET = 2 * MAX_START_REQUEST + 16384


def prove_start_owner(p, key, *, raw, nonce, now, read_pins):
    try:
        if key.public_key().public_bytes_raw() != p.reviewer_key:
            return None
        request = decode_start_owner_request(raw, p, read_pins=read_pins, now=now, require_fresh=True)
        if request is None:
            return None
        expiry = min(now + timedelta(seconds=60), request.attempt.consumed.expires_at)
        if request.operation == 'start':
            expiry = min(expiry, request.start.observation.expires_at)
        statement = role_statement(
            p,
            role='reviewer',
            operation=START_ACTIONS[request.operation],
            content_ref=start_owner_ref(p, raw, request.operation),
            nonce=nonce,
            issued_at=now,
            expires_at=expiry,
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def start_owner_packet(raw, proof):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_START_REQUEST or type(proof) is not RoleProof:
        raise ValueError('Exact combined start owner packet required')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_start_owner_transport.v1',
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
        return (body, proof) if proof is not None and start_owner_packet(body, proof) == raw else None
    except Exception:
        return None


def outcome_wire(outcome, nonce):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_start_owner_result.v1',
            'nonce': nonce,
            'status': outcome.status,
            'fingerprint': outcome.fingerprint,
            'started': started_wire(outcome.value).hex() if outcome.value is not None else None,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def execute_start_owner(p, native, *, nonce, raw, read_pins):
    packet = _decode_packet(raw, nonce)
    outcome = VerifiedOwnerOutcome('refused')
    if packet is not None:
        body, proof = packet
        outcome = run_combined_start_owner(p, native, body, proof, nonce=nonce, read_pins=read_pins)
    return outcome_wire(outcome, nonce)


def decode_start_outcome(raw, p, body, *, nonce, now, read_pins):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        obj = json.loads(raw)
        status, ref, started = obj['status'], obj['fingerprint'], obj['started']
        if status == 'refused':
            if ref is not None or started is not None:
                return None
            value = None
        elif status in ('commit-unknown', 'committed-unverified'):
            if not _digest(ref) or started is not None:
                return None
            value = None
        elif status in ('committed', 'current'):
            request = decode_start_owner_request(body, p, read_pins=read_pins, now=now)
            if request is None or not _digest(ref) or (status == 'committed') != (request.operation == 'start'):
                return None
            value = decode_started_wire(bytes.fromhex(started), request, now=now)
            if value is None or value.start_fingerprint != ref:
                return None
        else:
            return None
        outcome = VerifiedOwnerOutcome(status, ref, value)
        return outcome if outcome_wire(outcome, nonce) == raw else None
    except Exception:
        return None


def invoke_combined_start_owner(bound, raw, *, read_pins, clock=None, exchange=None):
    from scripts.devcontainer.worker_combined_technical_owner_transport import invoke_verified_combined_owner

    return invoke_verified_combined_owner(
        bound,
        raw,
        read_pins=read_pins,
        clock=clock,
        exchange=exchange,
        decode_request=decode_start_owner_request,
        actions=START_ACTIONS,
        request_ref=start_owner_ref,
        encode_packet=start_owner_packet,
        decode_outcome=decode_start_outcome,
        prove_operation='combined-start-prove',
        run_operation='combined-start-run',
        write_operation='start',
        outcome_type=VerifiedOwnerOutcome,
        max_packet=MAX_PACKET,
    )
