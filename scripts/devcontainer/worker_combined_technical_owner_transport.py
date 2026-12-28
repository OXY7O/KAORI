"""Private reviewer/DB-only combined admission owner frame. No live deployment invocation."""

from __future__ import annotations

import json
from datetime import timedelta

from app.bootstrap.combined_technical_owner_operator import (
    MAX_REQUEST,
    READ_ACTIONS,
    CombinedAdmissionOutcome,
    attempt_wire,
    decode_admission_request,
    decode_attempt_wire,
    owner_request_ref,
    run_combined_admission_owner,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_principals import RoleProof, role_statement
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_PACKET = 2 * MAX_REQUEST + 16384


def prove_admission_owner(p, key, *, nonce, raw, now, read_pins):
    try:
        if key.public_key().public_bytes_raw() != p.reviewer_key:
            return None
        request = decode_admission_request(raw, p, read_pins=read_pins, now=now, require_fresh=True)
        if request is None:
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation=READ_ACTIONS[request.operation],
            content_ref=owner_request_ref(p, raw, request.operation),
            nonce=nonce,
            issued_at=now,
            expires_at=min(now + timedelta(seconds=60), request.authority.evidence.authority_not_after),
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def admission_owner_packet(raw, proof):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_REQUEST or type(proof) is not RoleProof:
        raise ValueError('Combined owner packet refused')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_admission_owner_transport.v1',
            'request': raw.hex(),
            'reviewer': encode_read_proof(proof).hex(),
        }
    )


def _decode_packet(raw, nonce):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        obj = json.loads(raw)
        body = bytes.fromhex(obj['request'])
        proof = decode_read_proof(bytes.fromhex(obj['reviewer']), expected_nonce=nonce)
        return (body, proof) if proof is not None and admission_owner_packet(body, proof) == raw else None
    except Exception:
        return None


def outcome_wire(outcome, nonce):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_admission_owner_result.v1',
            'nonce': nonce,
            'status': outcome.status,
            'fingerprint': outcome.fingerprint,
            'attempt': attempt_wire(outcome.value).hex() if outcome.value is not None else None,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def execute_admission_owner(p, native, *, nonce, raw, read_pins):
    packet = _decode_packet(raw, nonce)
    outcome = CombinedAdmissionOutcome('refused')
    if packet is not None:
        body, proof = packet
        outcome = run_combined_admission_owner(p, native, body, proof, nonce=nonce, read_pins=read_pins)
    return outcome_wire(outcome, nonce)


def decode_admission_outcome(raw, p, body, *, nonce, now, read_pins):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        obj = json.loads(raw)
        status, ref, attempt = obj['status'], obj['fingerprint'], obj['attempt']
        if status == 'refused':
            if ref is not None or attempt is not None:
                return None
            value = None
        elif status in ('commit-unknown', 'committed-unverified'):
            if not _digest(ref) or attempt is not None:
                return None
            value = None
        elif status in ('committed', 'current'):
            request = decode_admission_request(body, p, read_pins=read_pins, now=now)
            if request is None or not _digest(ref) or (status == 'committed') != (request.operation == 'consume'):
                return None
            value = decode_attempt_wire(bytes.fromhex(attempt), request, now=now)
            if value is None or value.consumption_fingerprint != ref:
                return None
        else:
            return None
        outcome = CombinedAdmissionOutcome(status, ref, value)
        return outcome if outcome_wire(outcome, nonce) == raw else None
    except Exception:
        return None


def read_native_owner_pins(p, image):
    """Both isolated roles independently re-read installed public runtime pins."""
    from app.security.authority_files import read_authority_file
    from scripts.devcontainer.runtime_authority_install import runtime_context
    from scripts.devcontainer.worker_combined_technical_authority import _ROOT_DIR, _ROOTS

    try:
        pins = runtime_context(p.project, p.cluster, p.source_revision, image)
        raw = tuple(read_authority_file(_ROOT_DIR, name) for name in _ROOTS)
        if any(value is None or not _digest(value.decode('ascii').strip()) for value in raw):
            return None
        roots = tuple(bytes.fromhex(value.decode('ascii').strip()) for value in raw)
        if (
            runtime_context(p.project, p.cluster, p.source_revision, image) != pins
            or tuple(read_authority_file(_ROOT_DIR, name) for name in _ROOTS) != raw
        ):
            return None
        return pins, roots
    except Exception:
        return None


def invoke_combined_admission_owner(bound, raw, *, read_pins, clock=None, exchange=None):
    """Exactly one private request; uncertain owner dispatch is reconciliation.

    Caller supplies its independently qualified installed public-pin reader and
    an existing locked deployment binding. No fallback, no retry, no worker.
    """
    import secrets
    import subprocess
    from datetime import UTC, datetime

    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger, ledger_job
    from scripts.devcontainer.worker_authority_principals import parse_appointment, verify_role_proof

    refused = CombinedAdmissionOutcome('refused')
    dispatched = False
    request = None
    observed = None
    try:
        if type(bound) is not BoundLedger:
            return refused
        clock = clock or (lambda: datetime.now(UTC))
        p = parse_appointment(bound.appointment)
        if (p.project, p.cluster, p.source_revision, p.connection_id) != (
            bound.project,
            bound.cluster,
            bound.native_source,
            bound.connection_id,
        ):
            return refused
        request = decode_admission_request(raw, p, read_pins=read_pins, now=clock(), require_fresh=True)
        if request is None:
            return refused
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

        def native_exchange(operation, body, timeout):
            signer = operation == 'combined-owner-prove'
            result = subprocess.run(
                [
                    'docker',
                    *ledger_job(
                        **common,
                        operation=operation,
                        db_version=None if signer else bound.db_version,
                        review_scope=None if signer else bound.review_scope,
                    ),
                ],
                input=body,
                capture_output=True,
                check=False,
                timeout=timeout,
            )
            return result.stdout if result.returncode == 0 and 0 < len(result.stdout) <= MAX_PACKET else None

        dispatch = exchange or native_exchange
        bound.require_current()
        proof = decode_read_proof(dispatch('combined-owner-prove', raw, 20), expected_nonce=nonce)

        def proof_current():
            return (
                proof is not None
                and verify_role_proof(
                    p,
                    proof.statement,
                    proof.signature,
                    role='reviewer',
                    operation=READ_ACTIONS[request.operation],
                    content_ref=owner_request_ref(p, raw, request.operation),
                    nonce=nonce,
                    now=clock(),
                )
                and decode_admission_request(raw, p, read_pins=read_pins, now=clock()) == request
            )

        if not proof_current():
            return refused
        bound.require_current()
        dispatched = True
        result = dispatch('combined-owner-run', admission_owner_packet(raw, proof), 40)
        observed = decode_admission_outcome(result, p, raw, nonce=nonce, now=clock(), read_pins=read_pins)
        bound.require_current()
        if observed is not None and proof_current():
            return observed
        raise ValueError('Unverified owner transport')
    except Exception:
        if not dispatched:
            return refused
        if request is not None and request.operation == 'read':
            return CombinedAdmissionOutcome('read-unverified')
        if observed is not None and observed.status in ('committed', 'committed-unverified'):
            return CombinedAdmissionOutcome('committed-unverified', observed.fingerprint)
        return CombinedAdmissionOutcome('commit-unknown', observed.fingerprint if observed is not None else None)
