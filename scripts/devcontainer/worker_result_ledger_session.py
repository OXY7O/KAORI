"""Prewarmed, one-launch reviewer and DB-only owner roles.

No generic command, reusable signing endpoint, deadline extension or retry.
A fresh, typed activation projection binds the prewarmed process exactly once.
The separate role mounts remain those of the existing protected transports.
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
from collections.abc import Callable
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import BinaryIO, Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.result_key_operator import (
    ResultKeyContext,
    decode_result_context,
    result_read_ref,
    valid_result_scope,
)
from app.bootstrap.result_transaction_operator import LaunchIdentity, _evidence, _valid_launch, decode_request
from app.bootstrap.runtime_decision_operator import (
    DecisionProjection,
    attempt_matches_projection,
    decision_read_ref,
    decode_projection,
    valid_scope,
)
from app.bootstrap.worker_authority_ledger_operator import (
    decode_bound_ledger,
    ledger_read_ref,
    read_bound_ledger_result,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger
from scripts.devcontainer.preflight_refusal_stage import ProjectionOwnerStage
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof
from scripts.devcontainer.worker_result_transaction_transport import (
    decode_packet,
    execute_owner_packet,
    outcome_wire,
    sign_request,
)

Role = Literal['reviewer', 'owner']
_MAX = 400128
_ID = re.compile(r'[a-f0-9]{64}')
_REVIEW = frozenset(
    ('owner-prove', 'result-prove', 'reviewer-key', 'reviewer-current', 'reviewer-start', 'reviewer-material')
)
_OWNER = frozenset(('owner-run', 'result-read'))
_PRE_REVIEW = frozenset(('ledger-prove', 'decision-prove'))
_PRE_OWNER = frozenset(('ledger-read', 'decision-read'))


def _deny() -> ValueError:
    return ValueError('Protected prewarmed result role refused')


def session_request(operation: str, nonce: str, raw: bytes) -> bytes:
    return canonical_statement(
        {'schema': 'kaori.automation.result_role_request.v1', 'operation': operation, 'nonce': nonce, 'wire': raw.hex()}
    )


def session_response(operation: str, nonce: str, raw: bytes, result: bytes) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_role_response.v1',
            'operation': operation,
            'nonce': nonce,
            'request_ref': sha256(raw).hexdigest(),
            'wire': result.hex(),
        }
    )


class ProjectionOwnerRefused(ValueError):
    """Terminal diagnostic only: never a transport result or usable authority."""

    def __init__(self, stage: ProjectionOwnerStage):
        super().__init__('Protected projection owner refused')
        self.stage = stage


def session_refusal(operation: str, nonce: str, raw: bytes, stage: ProjectionOwnerStage) -> bytes:
    if operation != 'decision-read' or type(stage) is not ProjectionOwnerStage:
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_role_refusal.v1',
            'operation': operation,
            'nonce': nonce,
            'request_ref': sha256(raw).hexdigest(),
            'stage': stage.value,
        }
    )


def _frame(raw: bytes) -> dict:
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX:
        raise _deny()
    packet = json.loads(raw)
    if type(packet) is not dict or canonical_statement(packet) != raw:
        raise _deny()
    return packet


class RoleSession:
    """Fail closed permanently on malformed, cross-launch or replayed requests."""

    def __init__(
        self,
        p: PrincipalAppointment,
        launch: LaunchIdentity,
        role: Role,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        if not _valid_launch(launch) or role not in ('reviewer', 'owner'):
            raise _deny()
        self.p, self.launch, self.role, self.clock = p, launch, role, clock
        self.predecessor: RemoteRuntimeLedger | None = None
        self.decision_scope: dict | None = None
        self.last_projection: DecisionProjection | None = None
        self.projection: DecisionProjection | None = None
        self.activation: bytes | None = None
        self.job: str | None = None
        self.expiry: datetime | None = None
        self.seen: set[str] = set()
        self.writes: set[str] = set()
        self.closed = False

    def bind_predecessor(self, raw: bytes, nonce: str) -> None:
        """One exact already-authenticated request/ack snapshot, before activation."""
        try:
            if (
                self.closed
                or self.predecessor is not None
                or self.projection is not None
                or _ID.fullmatch(nonce) is None
            ):
                raise _deny()
            predecessor = decode_bound_ledger(raw, appointment=self.p, nonce=nonce, now=self.clock())
            if predecessor is None:
                raise _deny()
            self.predecessor = predecessor
            self.seen.add(nonce)
        except Exception:
            self.closed = True
            raise _deny() from None

    def _accept_pre(self, raw: bytes) -> tuple[str, str, bytes]:
        predecessor = self.predecessor
        if predecessor is None or self.clock() >= predecessor.expires_at:
            raise _deny()
        item = _frame(raw)
        op, nonce, body = item['operation'], item['nonce'], bytes.fromhex(item['wire'])
        if (
            session_request(op, nonce, body) != raw
            or op not in (_PRE_REVIEW if self.role == 'reviewer' else _PRE_OWNER)
            or _ID.fullmatch(nonce) is None
            or nonce in self.seen
            or len(self.seen) >= 96
        ):
            raise _deny()
        packet = _frame(body)
        read = op.endswith('-read')
        if op.startswith('ledger-'):
            if (
                set(packet) != ({'request_fingerprint', 'proof'} if read else {'request_fingerprint'})
                or packet['request_fingerprint'] != predecessor.request['request_fingerprint']
            ):
                raise _deny()
        else:
            if (
                set(packet) != ({'scope', 'proof'} if read else {'scope'})
                or not valid_scope(packet['scope'])
                or packet['scope']['request_fingerprint'] != predecessor.request['request_fingerprint']
            ):
                raise _deny()
            if self.decision_scope is not None and packet['scope'] != self.decision_scope:
                raise _deny()
            self.decision_scope = dict(packet['scope'])
        self.seen.add(nonce)
        return op, nonce, body

    def bind(self, raw: bytes) -> None:
        try:
            if self.closed or self.projection is not None:
                raise _deny()
            req = decode_request(raw, self.p, now=self.clock())
            if req is None or req.operation != 'activate' or req.launch != self.launch:
                raise _deny()
            projection = _evidence(req, self.p, self.clock())
            if type(projection) is not DecisionProjection:
                raise _deny()
            if self.predecessor is not None and (
                projection.scope != self.decision_scope
                or projection.expires_at > self.predecessor.expires_at
                or (self.role == 'owner' and projection != self.last_projection)
            ):
                raise _deny()
            self.projection, self.activation = projection, raw
        except Exception:
            self.closed = True
            raise _deny() from None

    def _scope(self, scope: dict) -> None:
        projection = self.projection
        if (
            projection is None
            or not valid_result_scope(scope)
            or (scope['task_id'], scope['launch_nonce']) != (self.launch.task_id, self.launch.launch_nonce)
            or any(
                scope[k] != projection.scope[k] for k in ('request_fingerprint', 'worker_identity', 'runtime_identity')
            )
            or (self.job is not None and scope['job_public_id'] != self.job)
        ):
            raise _deny()
        self.job = scope['job_public_id']

    def _context(self, context: ResultKeyContext) -> None:
        self._scope(context.scope)
        projection = self.projection
        if (
            projection is None
            or not attempt_matches_projection(
                projection, context.attempt_authority, expires_at=context.expires_at, now=self.clock()
            )
            or context.measurement.fingerprint != projection.scope['measurement_fingerprint']
            or context.measurement.measured_at != projection.measured_at
            or (self.expiry is not None and context.expires_at != self.expiry)
        ):
            raise _deny()
        self.expiry = context.expires_at

    def accept(self, raw: bytes) -> tuple[str, str, bytes]:
        try:
            projection = self.projection
            if self.closed:
                raise _deny()
            if projection is None:
                return self._accept_pre(raw)
            ceiling = self.expiry or (
                projection.attempt_intent.not_after if 'activate' in self.writes else projection.expires_at
            )
            if self.clock() >= ceiling:
                raise _deny()
            item = _frame(raw)
            operation, nonce, body = item['operation'], item['nonce'], bytes.fromhex(item['wire'])
            if (
                session_request(operation, nonce, body) != raw
                or operation not in (_REVIEW if self.role == 'reviewer' else _OWNER)
                or _ID.fullmatch(nonce) is None
                or nonce in self.seen
                or len(self.seen) >= 96
                or not body
            ):
                raise _deny()
            if operation in ('owner-prove', 'owner-run'):
                packet = decode_packet(body, expected_nonce=nonce) if operation == 'owner-run' else None
                content = packet[0] if packet is not None else body if operation == 'owner-prove' else b''
                req = decode_request(content, self.p, now=self.clock())
                if req is None or req.launch != self.launch:
                    raise _deny()
                if req.operation == 'activate':
                    if self.clock() >= projection.expires_at or self.activation != content or self.writes:
                        raise _deny()
                else:
                    if 'activate' not in self.writes:
                        raise _deny()
                    evidence = _evidence(req, self.p, self.clock())
                    if type(evidence) is not ResultKeyContext:
                        raise _deny()
                    self._context(evidence)
                if req.operation != 'read-material':
                    if req.operation in self.writes:
                        raise _deny()
                    self.writes.add(req.operation)
            elif operation in ('result-prove', 'result-read'):
                if 'activate' not in self.writes:
                    raise _deny()
                packet = _frame(body)
                if set(packet) != ({'scope'} if operation == 'result-prove' else {'scope', 'proof'}):
                    raise _deny()
                self._scope(packet['scope'])
            elif operation == 'reviewer-key':
                from scripts.devcontainer.worker_result_key_transport import decode_delivery_request

                if 'activate' not in self.writes or 'reviewer-key' in self.writes:
                    raise _deny()
                request = decode_delivery_request(body, self.p, now=self.clock())
                if request is None:
                    raise _deny()
                self._context(request.context)
                self.writes.add('reviewer-key')
            else:
                from scripts.devcontainer.worker_result_key_transport import reviewer_context_wire

                if 'activate' not in self.writes:
                    raise _deny()
                packet = _frame(body)
                context = decode_result_context(
                    bytes.fromhex(packet['context']), self.p, packet['scope'], now=self.clock()
                )
                material = bytes.fromhex(packet['material']) if packet['material'] is not None else None
                if context is None or reviewer_context_wire(context, nonce, material=material) != body:
                    raise _deny()
                self._context(context)
                if operation == 'reviewer-start':
                    if 'reviewer-start' in self.writes or nonce != self.launch.launch_nonce:
                        raise _deny()
                    self.writes.add('reviewer-start')
            self.seen.add(nonce)
            return operation, nonce, body
        except Exception:
            self.closed = True
            raise _deny() from None


def reviewer_response(
    session: RoleSession, key: Ed25519PrivateKey, operation: str, nonce: str, raw: bytes, *, now: datetime
) -> bytes:
    from scripts.devcontainer.worker_result_key_transport import _review_context, authorize_delivery

    p = session.p
    if session.role != 'reviewer' or key.public_key().public_bytes_raw() != p.reviewer_key:
        raise _deny()
    if operation in _PRE_REVIEW:
        predecessor = session.predecessor
        if predecessor is None or session.projection is not None or now >= predecessor.expires_at:
            raise _deny()
        action = 'read-ledger' if operation == 'ledger-prove' else 'read-decisions'
        ref = ledger_read_ref(p) if operation == 'ledger-prove' else decision_read_ref(p, json.loads(raw)['scope'])
        statement = role_statement(
            p,
            role='reviewer',
            operation=action,
            content_ref=ref,
            nonce=nonce,
            issued_at=now,
            expires_at=min(predecessor.expires_at, now + timedelta(seconds=60)),
        )
        return encode_read_proof(RoleProof(statement, key.sign(statement), nonce))
    if operation == 'owner-prove':
        proof = sign_request(p, key, operation, nonce, raw, now=now)
        if proof is None:
            raise _deny()
        return encode_read_proof(proof)
    if operation == 'result-prove':
        exp = session.expiry or (
            session.projection.attempt_intent.not_after if session.projection and 'activate' in session.writes else now
        )
        if not now < exp:
            raise _deny()
        statement = role_statement(
            p,
            role='reviewer',
            operation='read-result-key',
            content_ref=result_read_ref(p, json.loads(raw)['scope']),
            nonce=nonce,
            issued_at=now,
            expires_at=min(exp, now + timedelta(seconds=60)),
        )
        return encode_read_proof(RoleProof(statement, key.sign(statement), nonce))
    if operation == 'reviewer-key':
        value = authorize_delivery(p, key, raw, now=now)
        if value is None:
            raise _deny()
        return value
    if operation in ('reviewer-current', 'reviewer-start', 'reviewer-material'):
        return _review_context(p, key, raw, operation, now)
    raise _deny()


def owner_response(
    session: RoleSession,
    native: tuple[str, str, bytes, bytes],
    operation: str,
    nonce: str,
    raw: bytes,
    *,
    source_path: str = '/run/kaori/remote-preflight-source',
) -> bytes:
    from app.bootstrap.result_key_operator import read_bound_result_context

    p = session.p
    if session.role != 'owner':
        raise _deny()
    if operation in _PRE_OWNER:
        from app.bootstrap.runtime_decision_operator import read_bound_decisions

        predecessor = session.predecessor
        if predecessor is None or session.projection is not None or session.clock() >= predecessor.expires_at:
            raise _deny()
        packet = json.loads(raw)
        proof = decode_read_proof(bytes.fromhex(packet['proof']), expected_nonce=nonce)
        if proof is None:
            raise _deny()
        if operation == 'ledger-read':
            value = read_bound_ledger_result(
                project=p.project,
                cluster=p.cluster,
                connection_id=p.connection_id,
                verified_native=native,
                nonce=nonce,
                statement=proof.statement,
                signature=proof.signature,
            )
            if (
                value is None
                or value.state != 'current'
                or value.wire is None
                or decode_bound_ledger(value.wire, appointment=p, nonce=nonce, now=session.clock()) != predecessor
            ):
                raise _deny()
            body = value.wire
            schema = 'kaori.automation.ledger_transport_result.v1'
        else:
            scope = packet['scope']
            failures = []
            body = read_bound_decisions(
                p=p,
                verified_native=native,
                scope=scope,
                nonce=nonce,
                statement=proof.statement,
                signature=proof.signature,
                expected_predecessor=predecessor,
                on_refusal=failures.append,
            )
            projection = decode_projection(body, p, scope, nonce=nonce, now=session.clock()) if body else None
            if projection is None or body is None:
                raise ProjectionOwnerRefused(failures[-1] if failures else ProjectionOwnerStage.FINAL)
            session.last_projection = projection
            schema = 'kaori.automation.runtime_decision_transport_result.v1'
        return canonical_statement({'schema': schema, 'nonce': nonce, 'state': 'current', 'wire': body.hex()})
    if operation == 'owner-run':
        outcome = execute_owner_packet(p, native, operation, nonce, raw, source_path=source_path)
        decoded = decode_packet(raw, expected_nonce=nonce)
        activating = decoded is not None and decoded[0] == session.activation
        if outcome.status in ('commit-unknown', 'committed-unverified') or (
            activating and outcome.status != 'committed'
        ):
            session.closed = True
        if outcome.status == 'committed':
            # Only the actual owner-confirmed fresh commit can bind a downstream
            # attempt; a refused or uncertain activation permanently retires it.
            if activating:
                data = outcome.private_wire or b''
                context = decode_result_context(data, p, json.loads(data)['scope'], now=session.clock())
                if context is None:
                    session.closed = True
                    from app.bootstrap.result_transaction_operator import OwnerOutcome

                    outcome = OwnerOutcome('committed-unverified', outcome.fingerprint)
                else:
                    session._context(context)
        return outcome_wire(outcome, nonce)
    if operation == 'result-read':
        packet = json.loads(raw)
        scope = packet['scope']
        proof = decode_read_proof(bytes.fromhex(packet['proof']), expected_nonce=nonce)
        if proof is None or not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation='read-result-key',
            content_ref=result_read_ref(p, scope),
            nonce=nonce,
            now=session.clock(),
        ):
            raise _deny()
        result = read_bound_result_context(
            p=p,
            verified_native=native,
            scope=scope,
            nonce=nonce,
            statement=proof.statement,
            signature=proof.signature,
            source_path=source_path,
        )
        return canonical_statement(
            {
                'schema': 'kaori.automation.result_key_transport_result.v1',
                'nonce': nonce,
                'state': 'current' if result else 'not_qualified',
                'wire': result.hex() if result else None,
            }
        )
    raise _deny()


def _line(reader: BinaryIO) -> bytes:
    raw = reader.readline(_MAX + 1)
    if not 0 < len(raw) <= _MAX or not raw.endswith(b'\n'):
        raise _deny()
    return raw[:-1]


def _send(writer: BinaryIO, raw: bytes) -> None:
    if not 0 < len(raw) < _MAX:
        raise _deny()
    pending = memoryview(raw + b'\n')
    while pending:
        n = writer.write(pending)
        if type(n) is not int or n <= 0:
            raise _deny()
        pending = pending[n:]
    writer.flush()


def serve_role(
    session: RoleSession,
    reader: BinaryIO,
    writer: BinaryIO,
    *,
    invoke: Callable[[str, str, bytes], bytes],
    current: Callable[[], bool],
) -> None:
    """Private, bounded stream; one bind, at most 96 requests, exact EOF."""
    from dataclasses import asdict

    if not current():
        raise _deny()
    ready = canonical_statement(
        {'schema': 'kaori.automation.result_role_ready.v1', 'role': session.role, 'launch': asdict(session.launch)}
    )
    _send(writer, ready)
    for _ in range(99):
        line = reader.readline(_MAX + 1)
        if line == b'':
            return
        if len(line) > _MAX or not line.endswith(b'\n') or not current():
            raise _deny()
        item = _frame(line[:-1])
        if set(item) == {'predecessor', 'nonce'}:
            raw = bytes.fromhex(item['predecessor'])
            if item['predecessor'] != raw.hex():
                raise _deny()
            session.bind_predecessor(raw, item['nonce'])
            _send(writer, canonical_statement({'predecessor_bound': sha256(raw).hexdigest()}))
            continue
        if set(item) == {'activation'}:
            raw = bytes.fromhex(item['activation'])
            if item['activation'] != raw.hex():
                raise _deny()
            session.bind(raw)
            _send(writer, canonical_statement({'bound': sha256(raw).hexdigest()}))
            continue
        operation, nonce, raw = session.accept(line[:-1])
        try:
            response = invoke(operation, nonce, raw)
        except ProjectionOwnerRefused as exc:
            session.closed = True
            if session.role == 'owner' and operation == 'decision-read':
                _send(writer, session_refusal(operation, nonce, raw, exc.stage))
            raise
        if not current():
            raise _deny()
        _send(writer, session_response(operation, nonce, raw, response))
    raise _deny()


def main() -> None:
    from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context, _role_key, create_locked_ledger_app

    if len(sys.argv) != 11 or os.geteuid() != 1000:
        raise _deny()
    role, project, cluster, native_source, image, connection, task, launch_nonce, container, version = sys.argv[1:]
    if role not in ('reviewer', 'owner') or not re.fullmatch(r'[1-9][0-9]{0,8}', connection):
        raise _deny()
    signal.alarm(180)  # Prewarm lifetime only; typed projection never exceeds original 60s.
    p, native = _context(project, cluster, native_source, image, int(connection))
    session = RoleSession(p, LaunchIdentity(task, launch_nonce, container), role)

    def current() -> bool:
        return _context(project, cluster, native_source, image, int(connection)) == (p, native)

    if role == 'reviewer':
        if version != '-' or _DB.exists():
            raise _deny()
        key = _role_key()
        serve_role(
            session,
            sys.stdin.buffer,
            sys.stdout.buffer,
            invoke=lambda op, nonce, raw: reviewer_response(session, key, op, nonce, raw, now=datetime.now(UTC)),
            current=current,
        )
    else:
        if (
            _KEY.exists()
            or not re.fullmatch(r'[1-9][0-9]{0,8}', version)
            or not os.statvfs('/run/kaori/remote-preflight-source').f_flag & os.ST_RDONLY
        ):
            raise _deny()
        with redirect_stdout(sys.stderr):
            app = create_locked_ledger_app(int(version))

        def invoke(op: str, nonce: str, raw: bytes) -> bytes:
            with redirect_stdout(sys.stderr), app.app_context():
                return owner_response(session, native, op, nonce, raw)

        serve_role(session, sys.stdin.buffer, sys.stdout.buffer, invoke=invoke, current=current)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected prewarmed result role refused; preserve target.') from None
