"""Fixed private transport between network-disabled reviewer and DB-only owner.

No observer signing entry point: the independent launch/removal observer must
first qualify the actual isolated Docker namespace. Its proof is verified by
the reviewer for failure and by the transaction owner for activation/failure.
No provider or custody key is mounted here.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.result_failure_operator import closure_ref
from app.bootstrap.result_transaction_operator import (
    OwnerOutcome,
    authorize_request,
    commit_failure,
    decode_failure_wire,
    decode_request,
    run_owner_request,
)
from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_PACKET = 200000


def owner_packet(raw: bytes, reviewer: RoleProof, observer: RoleProof | None = None) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_owner_transport.v1',
            'request': raw.hex(),
            'reviewer': encode_read_proof(reviewer).hex(),
            'observer': encode_read_proof(observer).hex() if observer is not None else None,
        }
    )


def _proof(raw: str, expected_nonce: str | None = None) -> RoleProof | None:
    try:
        data = bytes.fromhex(raw)
        nonce = json.loads(data)['nonce']
        return decode_read_proof(data, expected_nonce=nonce if expected_nonce is None else expected_nonce)
    except Exception:
        return None


def decode_packet(raw: bytes, *, expected_nonce: str) -> tuple[bytes, RoleProof, RoleProof | None] | None:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET:
            return None
        obj = json.loads(raw)
        request = bytes.fromhex(obj['request'])
        reviewer = _proof(obj['reviewer'], expected_nonce)
        observer = _proof(obj['observer']) if obj['observer'] is not None else None
        if reviewer is None or (obj['observer'] is not None and observer is None):
            return None
        return (request, reviewer, observer) if owner_packet(request, reviewer, observer) == raw else None
    except Exception:
        return None


def failure_review_packet(raw: bytes, observer: RoleProof) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_failure_review_intake.v1',
            'request': raw.hex(),
            'observer': encode_read_proof(observer).hex(),
        }
    )


def sign_request(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    operation: str,
    nonce: str,
    raw: bytes,
    *,
    now: datetime,
) -> RoleProof | None:
    try:
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= MAX_PACKET
            or key.public_key().public_bytes_raw() != p.reviewer_key
        ):
            return None
        if operation == 'owner-prove':
            request = decode_request(raw, p, now=now)
            return authorize_request(p, key, request, nonce=nonce, now=now) if request is not None else None
        if operation != 'owner-failure-prove':
            return None
        obj = json.loads(raw)
        request = bytes.fromhex(obj['request'])
        observer = _proof(obj['observer'])
        if observer is None or observer.nonce == nonce or failure_review_packet(request, observer) != raw:
            return None
        value = decode_failure_wire(request, p, now=now)
        if value is None:
            return None
        context, _, closure = value
        ref = closure_ref(context, closure)
        if not verify_role_proof(
            p,
            observer.statement,
            observer.signature,
            role='observer',
            operation='observe-result-cessation',
            content_ref=ref,
            nonce=observer.nonce,
            now=now,
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='confirm-result-failure',
            content_ref=ref,
            nonce=nonce,
            issued_at=now,
            expires_at=min(now + timedelta(seconds=60), closure.observed_at + timedelta(seconds=60)),
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def execute_owner_packet(
    p: PrincipalAppointment,
    native: tuple[str, str, bytes, bytes],
    operation: str,
    nonce: str,
    raw: bytes,
    *,
    source_path: str = '/run/kaori/remote-preflight-source',
) -> OwnerOutcome:
    packet = decode_packet(raw, expected_nonce=nonce)
    refused = OwnerOutcome('refused')
    if packet is None:
        return refused
    body, reviewer, observer = packet
    now = datetime.now(UTC)
    if operation == 'owner-run':
        request = decode_request(body, p, now=now)
        if request is None:
            return refused
        return run_owner_request(
            p,
            request,
            reviewer,
            verified_native=native,
            observer=observer,
            source_path=source_path,
        )
    if operation == 'owner-failure-run' and observer is not None:
        value = decode_failure_wire(body, p, now=now)
        if value is not None:
            context, launch, closure = value
            return commit_failure(p, context, launch, closure, observer, reviewer, verified_native=native)
    return refused


def outcome_wire(outcome: OwnerOutcome, nonce: str) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_owner_transport_result.v1',
            'nonce': nonce,
            'status': outcome.status,
            'fingerprint': outcome.fingerprint,
            'private_wire': outcome.private_wire.hex() if outcome.private_wire is not None else None,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )
