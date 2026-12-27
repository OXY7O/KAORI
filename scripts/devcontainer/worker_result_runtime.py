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
from app.infrastructure_automation.remote_attempt_authority import MAX_READ_ONLY_ATTEMPT_SECONDS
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
    if not valid_result_context(p, context, now=clock()) or not 0 < seconds <= (
        MAX_READ_ONLY_ATTEMPT_SECONDS if context.attempt_authority is not None else 60
    ):
        raise ValueError('Protected worker namespace refused')
    _run_isolated_watchdog(
        lambda: run_result_worker(p, context, reader=reader, writer=writer, collect=collect, clock=clock),
        timeout_seconds=seconds,
        **({'_attempt_authority': context.attempt_authority} if context.attempt_authority is not None else {}),
    )


def run_material_result_namespace(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    *,
    reader: BinaryIO,
    writer: BinaryIO,
    expected_broker_public_sha256: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Never:
    """Fixed worker-side material plan/currentness pipe; no generic run command.

    The protected deployment owner supplies independently authenticated
    fresh reviewer evidence for every broker check. Only after verified start
    does the worker receive the exact private plan, never a token/key.
    """
    from app.bootstrap.remote_ssh_material_operator import MaterialUseReceipt, decode_material_plan
    from app.infrastructure_automation.remote_runtime_measurement import _digest, _time

    def collect(session: ResultWorkerSession) -> bytes | None:
        try:
            start = session.started_context()
            if start is None or not _digest(expected_broker_public_sha256):
                return None
            packet = _receive(reader, 'material-plan', {'plan', 'receipt'})
            plan = decode_material_plan(bytes.fromhex(packet['plan']), start, now=clock())
            data = packet['receipt']
            if (
                plan is None
                or type(data) is not dict
                or set(data) != {'fingerprint', 'plan_fingerprint', 'job_public_id', 'expires_at'}
            ):
                return None
            expires = _time(data['expires_at'])
            if expires is None or not _digest(data['fingerprint']) or not _digest(data['plan_fingerprint']):
                return None
            receipt = MaterialUseReceipt(data['fingerprint'], data['plan_fingerprint'], data['job_public_id'], expires)

            def fresh(nonce: str) -> RoleProof | None:
                _send(
                    writer,
                    {'kind': 'material-currentness-request', 'nonce': nonce, 'use_fingerprint': receipt.fingerprint},
                )
                response = _receive(reader, 'material-currentness-proof', {'statement', 'signature', 'nonce'})
                if response['nonce'] != nonce:
                    return None
                return RoleProof(bytes.fromhex(response['statement']), bytes.fromhex(response['signature']), nonce)

            return session.collect_with_material_broker(
                appointment=p,
                plan=plan,
                receipt=receipt,
                expected_broker_public_sha256=expected_broker_public_sha256,
                current_authorization=fresh,
                source_path='/run/kaori/remote-preflight-source',
                clock=clock,
            )
        except Exception:
            return None

    run_result_worker_namespace(p, context, reader=reader, writer=writer, collect=collect, clock=clock)


def read_queued_context(
    p: PrincipalAppointment, reader: BinaryIO, *, task_id: str, launch_nonce: str, now: datetime
) -> ResultKeyContext:
    """Only the exact initially committed queued attempt may enter PID 1."""
    try:
        packet = _receive(reader, 'queued-context', {'scope', 'context'})
        raw = bytes.fromhex(packet['context'])
        if raw.hex() != packet['context']:
            raise ValueError()
        value = decode_result_context(raw, p, packet['scope'], now=now)
        if (
            value is None
            or value.started_at is not None
            or (value.scope['task_id'], value.scope['launch_nonce']) != (task_id, launch_nonce)
        ):
            raise ValueError()
        return value
    except Exception:
        raise ValueError('Protected queued worker context refused') from None


def require_result_worker_identity() -> None:
    """Exact public account mapping for the immutable selected EE; no host NSS."""
    import grp
    import os
    import pwd
    from hashlib import sha256
    from pathlib import Path

    from scripts.devcontainer.worker_result_identity import IDENTITY_DIGESTS

    for name, digest in IDENTITY_DIGESTS.items():
        path = Path('/etc') / name
        if not os.statvfs(path).f_flag & os.ST_RDONLY or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Protected worker account mapping refused')
    account = pwd.getpwuid(1000)
    if (account.pw_name, account.pw_uid, account.pw_gid, account.pw_dir, account.pw_shell) != (
        'kaori-facts',
        1000,
        1000,
        '/tmp',
        '/usr/sbin/nologin',
    ) or grp.getgrgid(1000).gr_name != 'kaori-facts':
        raise ValueError('Protected worker account mapping refused')


def main() -> Never:
    """Fixed protected PID-1 entrypoint; no alternate collector or command."""
    import os
    import re
    import sys
    from uuid import UUID

    from app.infrastructure_automation.ephemeral_ssh import _worker_tmpfs_root
    from app.infrastructure_automation.remote_execution_watchdog import _require_namespace_init
    from scripts.devcontainer.portable_docker import PROJECT
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_ledger_transport import _context

    if len(sys.argv) != 6 or os.geteuid() != 1000 or os.getegid() != 1000:
        raise ValueError('Protected result worker entry refused')
    _require_namespace_init()
    _worker_tmpfs_root()  # refuse before intake if private material tmpfs is absent
    require_result_worker_identity()
    project, connection, task_id, nonce, broker_pin = sys.argv[1:]
    if (
        PROJECT.fullmatch(project) is None
        or re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None
        or str(UUID(task_id)) != task_id
        or any(re.fullmatch(r'[a-f0-9]{64}', value) is None for value in (nonce, broker_pin))
        or any(
            not os.statvfs(path).f_flag & os.ST_RDONLY
            for path in (
                '/workspace/kaori/app',
                '/workspace/kaori/scripts',
                '/run/kaori/automation-worker-authority',
                '/run/kaori/issuer-authority',
                '/run/kaori/remote-preflight-source',
                '/run/kaori/ssh-material-broker/identity.pem',
            )
        )
    ):
        raise ValueError('Protected result worker entry refused')
    intake = json.loads(_read_public('intake.json'))
    p, _ = _context(project, intake['cluster'], intake['source'], intake['image'], int(connection))
    context = read_queued_context(p, sys.stdin.buffer, task_id=task_id, launch_nonce=nonce, now=datetime.now(UTC))
    run_material_result_namespace(
        p, context, reader=sys.stdin.buffer, writer=sys.stdout.buffer, expected_broker_public_sha256=broker_pin
    )


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected result worker entry refused; preserve target.') from None
