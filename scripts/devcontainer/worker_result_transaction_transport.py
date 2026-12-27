"""Fixed private transport between network-disabled reviewer and DB-only owner.

No observer signing entry point: the independent launch/removal observer must
first qualify the actual isolated Docker namespace. Its proof is verified by
the reviewer for failure and by the transaction owner for activation/failure.
No provider or custody key is mounted here.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.result_failure_operator import ResultClosure, closure_ref
from app.bootstrap.result_key_operator import ResultKeyContext
from app.bootstrap.result_transaction_operator import (
    LaunchIdentity,
    OwnerOutcome,
    OwnerRequest,
    authorize_request,
    commit_failure,
    decode_failure_wire,
    decode_request,
    request_ref,
    request_wire,
    run_owner_request,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_attempt_authority import MAX_READ_ONLY_ATTEMPT_SECONDS
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof

MAX_PACKET = 200000
RoleExchange = Callable[[str, str, bytes, datetime], bytes]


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
            outcome = commit_failure(p, context, launch, closure, observer, reviewer, verified_native=native)
            return OwnerOutcome('committed', outcome.fingerprint, b'') if outcome.status == 'committed' else outcome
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


def decode_owner_outcome(raw: bytes, *, expected_nonce: str) -> OwnerOutcome | None:
    """Strict private result frame; absence is not a retryable refusal."""
    from app.infrastructure_automation.remote_runtime_measurement import _digest

    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET or not _digest(expected_nonce):
            return None
        obj = json.loads(raw)
        status, fingerprint, private = obj['status'], obj['fingerprint'], obj['private_wire']
        wire = bytes.fromhex(private) if private is not None else None
        if status in ('committed', 'current'):
            if not _digest(fingerprint) or wire is None:
                return None
        elif status == 'refused':
            if fingerprint is not None or wire is not None:
                return None
        elif status in ('commit-unknown', 'committed-unverified'):
            if (fingerprint is not None and not _digest(fingerprint)) or wire is not None:
                return None
        else:
            return None
        outcome = OwnerOutcome(status, fingerprint, wire)
        return outcome if outcome_wire(outcome, expected_nonce) == raw else None
    except Exception:
        return None


@dataclass(frozen=True, slots=True, repr=False)
class OwnerTransportBinding:
    project: str
    cluster: str
    source: str
    native_source: str
    image: str
    checkout: str
    connection_id: int
    db_version: int
    review_scope: dict[str, str]


def call_owner_transport(
    p: PrincipalAppointment,
    binding: OwnerTransportBinding,
    request: OwnerRequest,
    *,
    current: Callable[[], bool],
    observer: RoleProof | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    exchange: RoleExchange | None = None,
) -> OwnerOutcome:
    """Fixed host-side reviewer -> DB-only transaction exchange.

    The lifecycle owner must hold both locks and supply a protected binding
    recheck. Time is bounded by the original decision/result deadline. Once
    the DB-only process is invoked, loss of output is never retryable.
    """
    import secrets
    import subprocess

    from app.bootstrap.result_transaction_operator import _evidence
    from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job

    attempted = False
    outcome = None
    try:
        now = clock()
        evidence = _evidence(request, p, now)
        if (
            evidence is None
            or (binding.project, binding.cluster, binding.connection_id) != (p.project, p.cluster, p.connection_id)
            or not current()
        ):
            return OwnerOutcome('refused')
        deadline = evidence.expires_at
        raw = request_wire(request)
        nonce = secrets.token_hex(32)
        ref = request_ref(p, request)
        if request.operation == 'activate':
            if (
                observer is None
                or observer.nonce == nonce
                or not verify_role_proof(
                    p,
                    observer.statement,
                    observer.signature,
                    role='observer',
                    operation='observe-result-launch',
                    content_ref=ref,
                    nonce=observer.nonce,
                    now=now,
                )
            ):
                return OwnerOutcome('refused')
        elif observer is not None:
            return OwnerOutcome('refused')

        def remaining():
            value = (deadline - clock()).total_seconds()
            if (
                not 0
                < value
                <= (
                    MAX_READ_ONLY_ATTEMPT_SECONDS
                    if type(evidence) is ResultKeyContext and evidence.attempt_authority is not None
                    else 60
                )
            ):
                raise ValueError('Protected owner deadline refused')
            return value

        def args(operation: str, *, database: bool) -> list[str]:
            return ledger_job(
                project=binding.project,
                cluster=binding.cluster,
                source=binding.source,
                native_source=binding.native_source,
                image=binding.image,
                checkout=binding.checkout,
                connection_id=binding.connection_id,
                nonce=nonce,
                operation=operation,
                db_version=binding.db_version if database else None,
                review_scope=binding.review_scope if database else None,
            )

        def invoke(operation: str, payload: bytes, *, database: bool, timeout: float) -> bytes:
            if exchange is not None:
                return exchange(operation, nonce, payload, deadline)
            response = subprocess.run(
                ['docker', *args(operation, database=database)],
                input=payload,
                capture_output=True,
                check=False,
                timeout=timeout,
            )
            if response.returncode != 0:
                raise ValueError('Protected owner role refused')
            return response.stdout

        proof_raw = invoke('owner-prove', raw, database=False, timeout=remaining())
        reviewer = decode_read_proof(proof_raw, expected_nonce=nonce)
        if (
            reviewer is None
            or not verify_role_proof(
                p,
                reviewer.statement,
                reviewer.signature,
                role='reviewer',
                operation='authorize-result-transaction',
                content_ref=ref,
                nonce=nonce,
                now=clock(),
            )
            or not current()
        ):
            return OwnerOutcome('refused')
        packet = owner_packet(raw, reviewer, observer)
        timeout = remaining()
        attempted = request.operation != 'read-material'
        response_raw = invoke('owner-run', packet, database=True, timeout=timeout)
        outcome = decode_owner_outcome(response_raw, expected_nonce=nonce)
        if outcome is None:
            return OwnerOutcome('commit-unknown' if attempted else 'refused')
        if not current():
            if outcome.status == 'committed':
                return OwnerOutcome('committed-unverified', outcome.fingerprint)
            if outcome.status in ('commit-unknown', 'committed-unverified'):
                return outcome
            return OwnerOutcome('refused')
        if outcome.status == 'current' and attempted or outcome.status == 'committed' and not attempted:
            return OwnerOutcome('commit-unknown' if attempted else 'refused')
        return outcome
    except Exception:
        if outcome is not None and outcome.status == 'committed':
            return OwnerOutcome('committed-unverified', outcome.fingerprint)
        return OwnerOutcome('commit-unknown' if attempted else 'refused')


def call_failure_transport(
    p: PrincipalAppointment,
    binding: OwnerTransportBinding,
    context: ResultKeyContext,
    launch: LaunchIdentity,
    closure: ResultClosure,
    observer: RoleProof,
    *,
    current: Callable[[], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> OwnerOutcome:
    """Commit one observed local failure, never speculate after an unknown write."""
    import secrets
    import subprocess

    from app.bootstrap.result_transaction_operator import failure_wire
    from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job

    attempted = False
    outcome = None
    try:
        now = clock()
        raw = failure_wire(context, launch, closure)
        ref = closure_ref(context, closure)
        nonce = secrets.token_hex(32)
        if (
            decode_failure_wire(raw, p, now=now) != (context, launch, closure)
            or (binding.project, binding.cluster, binding.connection_id) != (p.project, p.cluster, p.connection_id)
            or observer.nonce == nonce
            or not verify_role_proof(
                p,
                observer.statement,
                observer.signature,
                role='observer',
                operation='observe-result-cessation',
                content_ref=ref,
                nonce=observer.nonce,
                now=now,
            )
            or not current()
        ):
            return OwnerOutcome('refused')

        def remaining() -> float:
            seconds = (closure.observed_at + timedelta(seconds=60) - clock()).total_seconds()
            if not 0 < seconds <= 60:
                raise ValueError('Protected failure deadline refused')
            return seconds

        def args(operation: str, *, database: bool) -> list[str]:
            return ledger_job(
                project=binding.project,
                cluster=binding.cluster,
                source=binding.source,
                native_source=binding.native_source,
                image=binding.image,
                checkout=binding.checkout,
                connection_id=binding.connection_id,
                nonce=nonce,
                operation=operation,
                db_version=binding.db_version if database else None,
                review_scope=binding.review_scope if database else None,
            )

        response = subprocess.run(
            ['docker', *args('owner-failure-prove', database=False)],
            input=failure_review_packet(raw, observer),
            capture_output=True,
            check=False,
            timeout=remaining(),
        )
        reviewer = decode_read_proof(response.stdout, expected_nonce=nonce) if response.returncode == 0 else None
        if (
            reviewer is None
            or not verify_role_proof(
                p,
                reviewer.statement,
                reviewer.signature,
                role='reviewer',
                operation='confirm-result-failure',
                content_ref=ref,
                nonce=nonce,
                now=clock(),
            )
            or not current()
        ):
            return OwnerOutcome('refused')
        command = ['docker', *args('owner-failure-run', database=True)]
        packet = owner_packet(raw, reviewer, observer)
        timeout = remaining()
        attempted = True
        response = subprocess.run(command, input=packet, capture_output=True, check=False, timeout=timeout)
        outcome = decode_owner_outcome(response.stdout, expected_nonce=nonce) if response.returncode == 0 else None
        if outcome is None or outcome.status == 'current':
            return OwnerOutcome('commit-unknown')
        if outcome.status == 'committed' and (outcome.private_wire != b'' or not current()):
            return OwnerOutcome('committed-unverified', outcome.fingerprint)
        return outcome
    except Exception:
        if outcome is not None and outcome.status == 'committed':
            return OwnerOutcome('committed-unverified', outcome.fingerprint)
        return OwnerOutcome('commit-unknown' if attempted else 'refused')
