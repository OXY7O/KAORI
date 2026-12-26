"""Fixed two-phase private result worker protocol and namespace watchdog.

The outer deployment owner must independently verify the exact mounted source,
image, network, job/checkpoint and process identity, and retire the disposable
container on exit/timeout. No route or general-purpose command launcher here.
Private key and raw runner events never cross the pipe.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import BinaryIO, Never

from app.bootstrap.result_key_operator import ResultKeyContext, decode_result_context, valid_result_context
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_execution_watchdog import _run_isolated_watchdog
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, RoleProof
from scripts.devcontainer.worker_result_session import ResultWorkerSession

_MAX = 65536


def _receive(stream: BinaryIO, kind: str, fields: set[str]) -> dict:
    data = stream.readline(_MAX + 1)
    if not 0 < len(data) <= _MAX or not data.endswith(b'\n'):
        raise ValueError('Protected worker frame refused')
    packet = json.loads(data)
    if (
        type(packet) is not dict
        or set(packet) != fields | {'kind'}
        or packet['kind'] != kind
        or canonical_statement(packet) + b'\n' != data
    ):
        raise ValueError('Protected worker frame refused')
    return packet


def _send(stream: BinaryIO, packet: dict) -> None:
    raw = canonical_statement(packet) + b'\n'
    if len(raw) > _MAX:
        raise ValueError('Protected worker frame refused')
    stream.write(raw)
    stream.flush()


def run_result_worker(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    *,
    reader: BinaryIO,
    writer: BinaryIO,
    collect: Callable[[ResultWorkerSession], bytes | None],
    clock: Callable[[], datetime],
) -> int:
    """Internal child callback; use only with the isolated namespace owner.

    The fixed collector is supplied by the deployment worker implementation,
    not selected over the pipe. Receipt readiness is not authority; only the
    verified public receipt and independently confirmed committed start allow
    the worker to reach its collector. No replay or auto retry.
    """
    try:
        if not valid_result_context(p, context, now=clock()) or context.started_at is not None:
            return 125
        session = ResultWorkerSession(context)
        offer = session.offer()
        _send(writer, {'kind': 'result-key-offer', 'public_key': offer.public_key.hex(), 'proof': offer.proof.hex()})
        _receive(reader, 'receipt-ready', set())
        start = session.start_proof(now=clock())
        if start is None:
            return 125
        _send(writer, {'kind': 'worker-start-proof', 'proof': start.hex()})
        packet = _receive(reader, 'start-confirmed', {'context', 'proof'})
        observed = decode_result_context(bytes.fromhex(packet['context']), p, context.scope, now=clock())
        proof_packet = packet['proof']
        if (
            observed is None
            or type(proof_packet) is not dict
            or set(proof_packet) != {'statement', 'signature', 'nonce'}
        ):
            return 125
        proof = RoleProof(
            bytes.fromhex(proof_packet['statement']), bytes.fromhex(proof_packet['signature']), proof_packet['nonce']
        )
        if not session.accept_start(p, observed, proof, now=clock()):
            return 125
        wire = collect(session)
        if type(wire) is not bytes or not 0 < len(wire) <= 16384 or clock() >= observed.expires_at:
            return 125
        _send(writer, {'kind': 'signed-partial-result', 'wire': wire.hex()})
        return 0
    except Exception:
        return 125


def run_result_worker_namespace(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    *,
    reader: BinaryIO,
    writer: BinaryIO,
    collect: Callable[[ResultWorkerSession], bytes | None],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Never:
    """Dedicated non-root PID 1 only; deadline is the existing signed window."""
    seconds = int((context.expires_at - clock()).total_seconds())
    if not valid_result_context(p, context, now=clock()) or not 0 < seconds <= 60:
        raise ValueError('Protected worker namespace refused')
    _run_isolated_watchdog(
        lambda: run_result_worker(p, context, reader=reader, writer=writer, collect=collect, clock=clock),
        timeout_seconds=seconds,
    )
