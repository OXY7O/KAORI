"""Fixed private post-start owner reviewer challenge and verified response transport.

No provider credential data, arbitrary signing or execution admission.
"""

from __future__ import annotations

import json
from datetime import timedelta

from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome
from app.bootstrap.combined_technical_poststart_operator import (
    MAX_POST_REQUEST,
    POST_ACTIONS,
    WRITES,
    decode_poststart_request,
    decode_poststart_value,
    poststart_ref,
    poststart_request_wire,
    poststart_value_wire,
    run_combined_poststart_owner,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_replacement import combined_replacement_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_principals import RoleProof, role_statement
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_PACKET = 2 * MAX_POST_REQUEST + 16384


def prove_poststart_owner(p, key, *, raw, nonce, now, read_pins):
    try:
        if key.public_key().public_bytes_raw() != p.reviewer_key:
            return None
        request = decode_poststart_request(raw, p, read_pins=read_pins, now=now, require_fresh=True)
        if request is None:
            return None
        expiry = now + timedelta(seconds=60)
        if request.operation != 'read-result':
            expiry = min(expiry, request.started.attempt.consumed.expires_at)
        statement = role_statement(
            p,
            role='reviewer',
            operation=POST_ACTIONS[request.operation],
            content_ref=poststart_ref(p, raw, request.operation),
            nonce=nonce,
            issued_at=now,
            expires_at=expiry,
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def poststart_owner_packet(raw, proof):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_POST_REQUEST or type(proof) is not RoleProof:
        raise ValueError('Exact post-start owner request required')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_poststart_owner_transport.v1',
            'request': raw.hex(),
            'reviewer': encode_read_proof(proof).hex(),
        }
    )


def _operation(raw):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_POST_REQUEST:
            return None
        value = json.loads(raw)['operation']
        return value if value in POST_ACTIONS else None
    except Exception:
        return None


def _decode_packet(raw, nonce):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        row = json.loads(raw)
        body = bytes.fromhex(row['request'])
        proof = decode_read_proof(bytes.fromhex(row['reviewer']), expected_nonce=nonce)
        return (body, proof) if proof is not None and poststart_owner_packet(body, proof) == raw else None
    except Exception:
        return None


def outcome_wire(operation, outcome, nonce):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_poststart_owner_result.v1',
            'operation': operation,
            'nonce': nonce,
            'status': outcome.status,
            'fingerprint': outcome.fingerprint,
            'value': poststart_value_wire(operation, outcome.value).hex() if outcome.value is not None else None,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def execute_poststart_owner(p, native, *, nonce, raw, read_pins):
    packet = _decode_packet(raw, nonce)
    outcome = VerifiedOwnerOutcome('refused')
    operation = None
    if packet is not None:
        body, proof = packet
        operation = _operation(body)
        if operation is not None:
            outcome = run_combined_poststart_owner(p, native, body, proof, nonce=nonce, read_pins=read_pins)
    return outcome_wire(operation, outcome, nonce)


def _fingerprint(operation, value):
    if operation == 'read-confirmed-start':
        return value.start_fingerprint
    if operation == 'review-replacement':
        return value.fingerprint
    if operation in ('replace', 'read-replacement'):
        return value.marker_fingerprint
    if operation in ('material', 'read-material'):
        return value.receipt.fingerprint
    return value.result_fingerprint


def decode_poststart_outcome(raw, p, body, *, nonce, now, read_pins):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(nonce):
            return None
        row = json.loads(raw)
        op = row['operation']
        status = row['status']
        ref = row['fingerprint']
        data = row['value']
        if op != _operation(body):
            return None
        if status == 'refused':
            if ref is not None or data is not None:
                return None
            value = None
        elif status in ('commit-unknown', 'committed-unverified'):
            if not _digest(ref) or data is not None or op not in WRITES:
                return None
            value = None
        elif status in ('committed', 'current'):
            request = decode_poststart_request(body, p, read_pins=read_pins, now=now)
            if request is None or not _digest(ref) or (status == 'committed') != (op in WRITES):
                return None
            value = decode_poststart_value(bytes.fromhex(data), request, now=now)
            if value is None or _fingerprint(op, value) != ref:
                return None
        else:
            return None
        result = VerifiedOwnerOutcome(status, ref, value)
        return result if outcome_wire(op, result, nonce) == raw else None
    except Exception:
        return None


def invoke_combined_poststart_owner(bound, raw, *, read_pins, clock=None, exchange=None, capture_current=None):
    from scripts.devcontainer.worker_combined_technical_owner_transport import invoke_verified_combined_owner

    return invoke_verified_combined_owner(
        bound,
        raw,
        read_pins=read_pins,
        clock=clock,
        exchange=exchange,
        decode_request=decode_poststart_request,
        actions=POST_ACTIONS,
        request_ref=poststart_ref,
        encode_packet=poststart_owner_packet,
        decode_outcome=decode_poststart_outcome,
        prove_operation='combined-post-prove',
        run_operation='combined-post-run',
        write_operation=WRITES,
        outcome_type=VerifiedOwnerOutcome,
        max_packet=MAX_PACKET,
        capture_current=capture_current,
    )


def replacement_approval_input(read_request, owner_nonce, owner_response):
    if (
        _operation(read_request) != 'review-replacement'
        or not _digest(owner_nonce)
        or type(owner_response) is not bytes
    ):
        raise ValueError('Exact independent replacement owner review required')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_replacement_review_input.v1',
            'request': read_request.hex(),
            'owner_nonce': owner_nonce,
            'owner_response': owner_response.hex(),
        }
    )


def approve_replacement_review(p, key, raw, *, now, read_pins):
    """Reviewer signs only a typed exact private DB owner review response.

    Actual owner is independently re-read before the six-revision transaction.
    The caller is the protected deployment supervisor, never a public API.
    """
    try:
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= MAX_PACKET
            or key.public_key().public_bytes_raw() != p.reviewer_key
        ):
            return None
        row = json.loads(raw)
        body = bytes.fromhex(row['request'])
        response = bytes.fromhex(row['owner_response'])
        if replacement_approval_input(body, row['owner_nonce'], response) != raw:
            return None
        request = decode_poststart_request(body, p, read_pins=read_pins, now=now)
        observed = decode_poststart_outcome(response, p, body, nonce=row['owner_nonce'], now=now, read_pins=read_pins)
        if (
            request is None
            or request.operation != 'review-replacement'
            or observed is None
            or observed.status != 'current'
        ):
            return None
        signature = key.sign(
            combined_replacement_statement(request.basis.admission.binding, observed.value, request.started)
        )
        return poststart_request_wire(
            'replace', request.basis, request.started, review=observed.value, reviewer_signature=signature
        )
    except Exception:
        return None


def invoke_replacement_reviewer(bound, read_request, owner_nonce, owner_response, *, read_pins, clock, exchange=None):
    """One exact protected reviewer approval, with verified independent readback."""
    import secrets
    import subprocess

    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger, ledger_job
    from scripts.devcontainer.worker_authority_principals import parse_appointment

    try:
        if type(bound) is not BoundLedger:
            return None
        p = parse_appointment(bound.appointment)
        if (p.project, p.cluster, p.source_revision, p.connection_id) != (
            bound.project,
            bound.cluster,
            bound.native_source,
            bound.connection_id,
        ):
            return None
        request = decode_poststart_request(read_request, p, read_pins=read_pins, now=clock())
        review = decode_poststart_outcome(
            owner_response, p, read_request, nonce=owner_nonce, now=clock(), read_pins=read_pins
        )
        if request is None or request.operation != 'review-replacement' or review is None or review.status != 'current':
            return None
        nonce = secrets.token_hex(32)
        if nonce == owner_nonce:
            return None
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
            if operation != 'combined-post-review' or expected_nonce != nonce:
                return None
            result = subprocess.run(
                [
                    'docker',
                    *ledger_job(
                        **common,
                        operation=operation,
                        db_version=None,
                        review_scope=None,
                        **(
                            {'full_native_preparation': bound.full_native_preparation}
                            if bound.full_native_preparation is not None
                            else {}
                        ),
                    ),
                ],
                input=body,
                capture_output=True,
                check=False,
                timeout=timeout,
            )
            return result.stdout if result.returncode == 0 and 0 < len(result.stdout) <= MAX_POST_REQUEST else None

        dispatch = exchange or native_exchange
        bound.require_current()
        raw = dispatch(
            'combined-post-review', replacement_approval_input(read_request, owner_nonce, owner_response), 20, nonce
        )
        approved = decode_poststart_request(raw, p, read_pins=read_pins, now=clock())
        bound.require_current()
        if (
            approved is None
            or approved.operation != 'replace'
            or approved.basis != request.basis
            or approved.started != request.started
            or approved.review != review.value
        ):
            return None
        return raw
    except Exception:
        return None
