"""Fixed v4 reviewer challenge and DB-only current request transport.

No user acknowledgement is written, no general signing operation is exposed.
The actual deployment reader selects its own protected database and source.
"""

from __future__ import annotations

import json
from datetime import timedelta

from app.bootstrap.combined_technical_request_operator import (
    MAX_PROJECTION,
    decode_projection,
    read_bound_combined_request,
    request_read_ref,
    valid_request_scope,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_principals import RoleProof, role_statement
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

REQUEST_SCHEMA = 'kaori.automation.combined_request_read_scope.v1'
PACKET_SCHEMA = 'kaori.automation.combined_request_read_packet.v1'
RESULT_SCHEMA = 'kaori.automation.combined_request_read_result.v1'
MAX_PACKET = 65536


def request_wire(scope):
    if not valid_request_scope(scope):
        raise ValueError('Exact combined request scope required')
    return canonical_statement({'schema': REQUEST_SCHEMA, 'scope': scope})


def _scope(raw):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 1024:
            return None
        obj = json.loads(raw)
        scope = obj['scope']
        return scope if request_wire(scope) == raw else None
    except Exception:
        return None


def prove_request_read(p, key, *, nonce, raw, now):
    try:
        scope = _scope(raw)
        if scope is None or key.public_key().public_bytes_raw() != p.reviewer_key:
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='read-combined-request',
            content_ref=request_read_ref(p, scope),
            nonce=nonce,
            issued_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def read_request_packet(raw, proof):
    if _scope(raw) is None or type(proof) is not RoleProof:
        raise ValueError('Exact combined request proof required')
    return canonical_statement({'schema': PACKET_SCHEMA, 'request': raw.hex(), 'proof': encode_read_proof(proof).hex()})


def _decode_packet(raw, nonce):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        obj = json.loads(raw)
        body = bytes.fromhex(obj['request'])
        scope = _scope(body)
        proof = decode_read_proof(bytes.fromhex(obj['proof']), expected_nonce=nonce)
        return (
            (scope, proof)
            if scope is not None and proof is not None and read_request_packet(body, proof) == raw
            else None
        )
    except Exception:
        return None


def _result(nonce, wire):
    return canonical_statement(
        {
            'schema': RESULT_SCHEMA,
            'nonce': nonce,
            'state': 'current' if wire is not None else 'not_qualified',
            'wire': wire.hex() if wire is not None else None,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def execute_request_read(p, native, *, nonce, raw):
    packet = _decode_packet(raw, nonce)
    if packet is None:
        return _result(nonce, None)
    scope, proof = packet
    wire = read_bound_combined_request(
        p=p, verified_native=native, scope=scope, nonce=nonce, statement=proof.statement, signature=proof.signature
    )
    return _result(nonce, wire)


def decode_request_result(raw, p, scope, *, nonce, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        obj = json.loads(raw)
        if obj['state'] != 'current' or obj['nonce'] != nonce:
            return None
        wire = bytes.fromhex(obj['wire'])
        if not 0 < len(wire) <= MAX_PROJECTION or _result(nonce, wire) != raw:
            return None
        return decode_projection(wire, p, scope, nonce=nonce, now=now)
    except Exception:
        return None


def collect_current_combined_request(bound, scope, *, clock=None, exchange=None, capture_current=None):
    """One protected reviewer/owner round-trip from an existing exact binding.

    Source-only transport registration. Never opens live work or creates
    an approval. The caller must hold the existing lifecycle locks.
    A transport fault returns None without retry.
    """
    import secrets
    import subprocess
    from datetime import UTC, datetime

    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger, ledger_job
    from scripts.devcontainer.worker_authority_principals import parse_appointment, verify_role_proof

    try:
        if type(bound) is not BoundLedger or not valid_request_scope(scope):
            return None
        clock = clock or (lambda: datetime.now(UTC))
        p = parse_appointment(bound.appointment)
        if (p.project, p.cluster, p.connection_id, p.source_revision) != (
            bound.project,
            bound.cluster,
            bound.connection_id,
            bound.native_source,
        ):
            return None
        nonce = secrets.token_hex(32)
        common = dict(
            project=bound.project,
            cluster=bound.cluster,
            source=bound.source,
            native_source=bound.native_source,
            image=bound.image,
            checkout=bound.checkout,
            connection_id=bound.connection_id,
            nonce=nonce,
        )

        def native_exchange(operation, body, timeout, expected_nonce):
            if expected_nonce != nonce:
                return None
            signer = operation == 'combined-request-prove'
            argv = [
                'docker',
                *ledger_job(
                    **common,
                    operation=operation,
                    db_version=None if signer else bound.db_version,
                    review_scope=None if signer else bound.review_scope,
                    **(
                        {'full_native_preparation': bound.full_native_preparation}
                        if bound.full_native_preparation is not None
                        else {}
                    ),
                    **(
                        {'native_policy_reader_scope': bound.native_policy_reader_scope}
                        if bound.native_policy_reader_scope is not None
                        else {}
                    ),
                ),
            ]
            result = subprocess.run(argv, input=body, capture_output=True, check=False, timeout=timeout)
            return result.stdout if result.returncode == 0 and 0 < len(result.stdout) <= MAX_PACKET else None

        dispatch = exchange or native_exchange
        bound.require_current()
        raw = request_wire(scope)
        proof_raw = dispatch('combined-request-prove', raw, 20, nonce)
        proof = decode_read_proof(proof_raw, expected_nonce=nonce)
        if proof is None or not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation='read-combined-request',
            content_ref=request_read_ref(p, scope),
            nonce=nonce,
            now=clock(),
        ):
            return None
        bound.require_current()
        result = dispatch('combined-request-read', read_request_packet(raw, proof), 40, nonce)
        actual = decode_request_result(result, p, scope, nonce=nonce, now=clock())
        bound.require_current()
        if actual is None or not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation='read-combined-request',
            content_ref=request_read_ref(p, scope),
            nonce=nonce,
            now=clock(),
        ):
            return None
        if capture_current is not None:
            capture_current(nonce, result)
        return actual
    except Exception:
        return None
