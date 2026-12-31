"""Fixed private combined worker frame protocol, distinct from facts v1.

No registered main or live worker appointment. A protected namespace owner
must supply independently mounted current authority and fixed source binding.
The worker-local key, native credential data and raw Runner events never cross
the pipe. The outer namespace watchdog owns the original 90-second deadline.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from typing import BinaryIO, Never

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_broker import (
    CombinedMaterialReadProof,
    verify_combined_material_read_proof,
)
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedWorkerSession,
    combined_start_statement,
)
from app.infrastructure_automation.remote_combined_technical_transport import (
    MAX_COMBINED_FRAME,
    MAX_COMBINED_RESULT_WIRE,
    _bytes,
    decode_combined_intake,
    decode_combined_material,
    decode_combined_start,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_combined_technical_authority import (
    MountedCombinedAuthority,
    combined_authority_files,
    read_mounted_combined_authority,
)
from scripts.devcontainer.worker_combined_technical_launch import AUTHORITY_MOUNT, SOURCE_MOUNT
from scripts.devcontainer.worker_combined_technical_session import collect_combined_worker_result


def _deny() -> ValueError:
    return ValueError('Combined protected worker frame refused')


def _receive(stream: BinaryIO, kind: str | tuple[str, ...], fields: set[str]) -> dict:
    raw = stream.readline(MAX_COMBINED_FRAME + 1)
    if not 0 < len(raw) <= MAX_COMBINED_FRAME or not raw.endswith(b'\n'):
        raise _deny()
    frame = json.loads(raw)
    if (
        type(frame) is not dict
        or set(frame) != fields | {'kind'}
        or frame['kind'] not in ((kind,) if isinstance(kind, str) else kind)
        or canonical_statement(frame) + b'\n' != raw
    ):
        raise _deny()
    return frame


def _send(stream: BinaryIO, frame: dict) -> None:
    raw = canonical_statement(frame) + b'\n'
    if not 0 < len(raw) <= MAX_COMBINED_FRAME:
        raise _deny()
    stream.write(raw)
    stream.flush()


def worker_ready(mounted, *, split_receipt=False, split_collect=False):
    # Readiness is public evidence only. No local key offer or material
    # request exists before the later exact bounded intake.
    return {
        'kind': 'combined-fresh-collect-worker-ready'
        if split_collect
        else 'combined-fresh-worker-ready'
        if split_receipt
        else 'combined-worker-ready',
        'reservation': asdict(mounted.reservation),
        'consumption_fingerprint': mounted.attempt.consumption_fingerprint,
        'authority_sha256': sha256(
            canonical_statement([sha256(x).hexdigest() for x in combined_authority_files(mounted)])
        ).hexdigest(),
    }


def run_combined_worker_protocol(
    mounted: MountedCombinedAuthority,
    *,
    reader: BinaryIO,
    writer: BinaryIO,
    expected_task_id: str,
    expected_connection_id: int,
    project: str,
    broker_public_sha256: str,
    source_path: str,
    clock: Callable[[], datetime],
    read_current_mount: Callable[[], MountedCombinedAuthority | None],
    prewarmed: bool = False,
    split_receipt: bool = False,
    split_collect: bool = False,
) -> int:
    """Fixed private protocol; never accepts a command, signer or arbitrary source.

    Material acquisition remains behind fresh, nonce-bound reviewer proof.
    The expected authority is not parsed from a packet. A live caller must
    independently derive it and enforce the exact isolated process/deadline.
    """
    session = None
    try:
        if (
            type(split_receipt) is not bool
            or type(split_collect) is not bool
            or (split_collect and not split_receipt)
            or split_receipt
            and not prewarmed
            or type(mounted) is not MountedCombinedAuthority
            or read_current_mount() != mounted
            or mounted.reservation.task_id != expected_task_id
            or mounted.binding.connection_id != expected_connection_id
            or not _digest(broker_public_sha256)
        ):
            raise _deny()
        authority = mounted.authority
        if prewarmed:
            if clock() >= mounted.attempt.consumed.expires_at:
                raise _deny()
            _send(writer, worker_ready(mounted, split_receipt=split_receipt, split_collect=split_collect))
        intake_frame = _receive(reader, 'combined-intake', {'wire'})
        intake = decode_combined_intake(
            _bytes(intake_frame['wire'], maximum=32768),
            authority,
            expected_task_id=expected_task_id,
            expected_connection_id=expected_connection_id,
            now=clock(),
        )
        if (
            intake is None
            or intake.binding != mounted.binding
            or intake.targets != mounted.targets
            or intake.attempt != mounted.attempt
            or intake.task_id != mounted.reservation.task_id
        ):
            raise _deny()
        expires = intake.attempt.consumed.expires_at

        def current():
            if clock() >= expires or read_current_mount() != mounted:
                raise _deny()

        current()
        session = CombinedWorkerSession(intake.binding, intake.targets, intake.task_id, intake.started_at, expires)
        offer = session.offer()
        _send(
            writer,
            {'kind': 'combined-key-offer', 'public_key': offer.public_key.hex(), 'signature': offer.signature.hex()},
        )
        if split_receipt:
            from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
                decode_fresh_worker_challenge,
                decode_fresh_worker_confirmation,
                fresh_worker_acceptance_wire,
                fresh_worker_response_wire,
            )
            from app.infrastructure_automation.remote_combined_technical_start_admission import CombinedFreshWorkerStart

            challenge_frame = _receive(reader, 'combined-fresh-challenge', {'wire'})
            current()
            decoded = decode_fresh_worker_challenge(
                _bytes(challenge_frame['wire'], maximum=65536),
                mounted=mounted,
                offer=offer,
                offer_issued_at=intake.started_at,
                now=clock(),
            )
            if decoded is None:
                raise _deny()
            context, reservation, challenge = decoded
            proof = session.respond_fresh_start(
                context, challenge, expected_authority=authority, expected_attempt=mounted.attempt, now=clock()
            )
            current()
            if proof is None or clock() >= challenge.expires_at:
                raise _deny()
            _send(writer, {'kind': 'combined-fresh-response', 'wire': fresh_worker_response_wire(proof).hex()})
            frame = _receive(reader, 'combined-fresh-confirmed', {'wire'})
            current()
            start = CombinedFreshWorkerStart(context, proof)
            confirmation = decode_fresh_worker_confirmation(
                _bytes(frame['wire'], maximum=65536), start=start, reservation=reservation, now=clock()
            )
            if confirmation is None or not session.accept_fresh_start(
                confirmation,
                reservation=reservation,
                expected_authority=authority,
                expected_attempt=mounted.attempt,
                now=clock(),
            ):
                raise _deny()
            current()
            if clock() >= challenge.expires_at:
                raise _deny()
            acceptance = session.prove_fresh_acceptance(now=clock())
            current()
            if acceptance is None or clock() >= challenge.expires_at:
                raise _deny()
            _send(
                writer,
                {
                    'kind': 'combined-fresh-start-accepted',
                    'start_fingerprint': confirmation.started.start_fingerprint,
                    'wire': fresh_worker_acceptance_wire(acceptance).hex(),
                },
            )
            if not split_collect:
                return 0
            from app.infrastructure_automation.remote_combined_technical_controller import CombinedStartedAttempt

            record = confirmation.started
            started = CombinedStartedAttempt(
                record.attempt, record.task_id, record.started_at, record.start_fingerprint
            )
        else:
            start_frame = _receive(reader, 'combined-start-confirmed', {'wire'})
            current()
            accepted = decode_combined_start(
                _bytes(start_frame['wire'], maximum=65536), intake, authority, local_offer=offer, now=clock()
            )
            if accepted is None:
                raise _deny()
            start, started = accepted
            statement = combined_start_statement(
                intake.binding, intake.task_id, start.authority, intake.started_at, expires
            )
            if not session.accept_start(
                statement, start.reviewer_signature, read_current=lambda: start.authority, now=clock()
            ):
                raise _deny()
            _send(writer, {'kind': 'combined-start-accepted', 'start_fingerprint': started.start_fingerprint})
        material_frame = _receive(reader, ('combined-material', 'combined-material-clock'), {'wire'})
        clock_required = material_frame['kind'] == 'combined-material-clock'
        if clock_required and not split_collect:
            raise _deny()
        current()
        decoded = decode_combined_material(
            _bytes(material_frame['wire'], maximum=65536), intake, started, authority, now=clock()
        )
        if decoded is None:
            raise _deny()
        replacement, plan, receipt = decoded

        def fresh(nonce: str) -> CombinedMaterialReadProof | None:
            try:
                current()
                if not _digest(nonce):
                    return None
                _send(
                    writer,
                    {
                        'kind': 'combined-material-currentness-request',
                        'nonce': nonce,
                        'use_fingerprint': receipt.fingerprint,
                    },
                )
                response = _receive(reader, 'combined-material-currentness-proof', {'nonce', 'statement', 'signature'})
                current()
                if response['nonce'] != nonce:
                    return None
                proof = CombinedMaterialReadProof(
                    _bytes(response['statement']), _bytes(response['signature'], length=64)
                )
                return (
                    proof
                    if verify_combined_material_read_proof(
                        proof,
                        binding=intake.binding,
                        targets=intake.targets,
                        plan=plan,
                        receipt=receipt,
                        replacement=replacement,
                        reviewer_key=authority.reviewer_key,
                        project=project,
                        broker_public_sha256=broker_public_sha256,
                        nonce=nonce,
                        now=clock(),
                    )
                    else None
                )
            except Exception:
                return None

        def read_current_worker():
            # The same committed material marker binds the exact worker start;
            # a fresh signed nonce replaces a caller-supplied currentness flag.
            return start.authority if fresh(secrets.token_hex(32)) is not None else None

        def clock_boundary(alias, phase):
            try:
                current()
                if (
                    not clock_required
                    or alias not in {target.alias for target in intake.targets}
                    or phase not in ('begin', 'end')
                ):
                    raise _deny()
                frame = {
                    'kind': 'combined-clock-boundary',
                    'nonce': secrets.token_hex(32),
                    'use_fingerprint': receipt.fingerprint,
                    'alias': alias,
                    'phase': phase,
                }
                _send(writer, frame)
                response = _receive(reader, 'combined-clock-boundary-accepted', set(frame) - {'kind'})
                current()
                return response == {**frame, 'kind': 'combined-clock-boundary-accepted'}
            except Exception:
                return False

        wire = collect_combined_worker_result(
            session=session,
            binding=intake.binding,
            targets=intake.targets,
            task_id=intake.task_id,
            source_path=source_path,
            plan=plan,
            receipt=receipt,
            replacement=replacement,
            reviewer_key=authority.reviewer_key,
            project=project,
            broker_public_sha256=broker_public_sha256,
            read_current_worker=read_current_worker,
            current_authorization=fresh,
            clock=clock,
            **({'clock_boundary': clock_boundary} if clock_required else {}),
        )
        current()
        if type(wire) is not bytes or not 0 < len(wire) <= MAX_COMBINED_RESULT_WIRE:
            raise _deny()
        _send(writer, {'kind': 'combined-signed-partial-result', 'wire': wire.hex()})
        return 0
    except Exception:
        return 125
    finally:
        if session is not None:
            session.discard()


def run_combined_namespace(
    mounted: MountedCombinedAuthority,
    *,
    reader: BinaryIO,
    writer: BinaryIO,
    project: str,
    broker_public_sha256: str,
    read_current_mount: Callable[[], MountedCombinedAuthority | None],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    split_receipt: bool = False,
    split_collect: bool = False,
) -> Never:
    """Private PID-init watchdog bound to original mounted once-only attempt.

    No facts-v1/75s fallback. The outer protected owner also owns the exact
    disposable namespace and removal deadline; wall-clock or monotonic expiry
    alone never implies remote cessation.
    """
    import time

    from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission
    from app.infrastructure_automation.remote_combined_technical_controller import _record
    from app.infrastructure_automation.remote_execution_watchdog import _require_namespace_init, _run_namespace_child
    from app.platform_operations.jobs.fingerprint import payload_fingerprint

    _require_namespace_init()
    if type(mounted) is not MountedCombinedAuthority or read_current_mount() != mounted:
        raise _deny()
    current = clock()
    verified = verify_combined_attempt_admission(
        binding=mounted.binding,
        targets=mounted.targets,
        evidence=mounted.authority.evidence,
        consumed_at=mounted.attempt.consumed.consumed_at,
    )
    seconds = (verified.expires_at - current).total_seconds()
    if (
        verified != mounted.attempt.consumed
        or not 0 < seconds <= 90
        or current < verified.consumed_at
        or mounted.attempt.job_public_id != mounted.binding.job_public_id
        or mounted.attempt.consumption_fingerprint
        != payload_fingerprint(_record(mounted.binding, verified, mounted.authority))
        or not _digest(broker_public_sha256)
    ):
        raise _deny()
    deadline = time.monotonic() + seconds

    def active():
        return time.monotonic() < deadline and clock() < verified.expires_at

    _run_namespace_child(
        lambda: run_combined_worker_protocol(
            mounted,
            reader=reader,
            writer=writer,
            expected_task_id=mounted.reservation.task_id,
            expected_connection_id=mounted.binding.connection_id,
            project=project,
            broker_public_sha256=broker_public_sha256,
            source_path=SOURCE_MOUNT,
            clock=clock,
            read_current_mount=read_current_mount,
            prewarmed=True,
            split_receipt=split_receipt,
            split_collect=split_collect,
        ),
        active=active,
    )


def main() -> Never:
    """Fixed source-only protected namespace entry; no ordinary app/CLI path.

    Mounts and exact identity must be independently qualified by the owner.
    No arbitrary input file, fallback signer, source or command accepted.
    """
    import os
    import re
    import sys

    from app.infrastructure_automation.ephemeral_ssh import _worker_tmpfs_root
    from app.infrastructure_automation.remote_combined_technical_lifecycle import (
        CombinedLaunchReservation,
        valid_reservation,
    )
    from app.infrastructure_automation.remote_execution_watchdog import _require_namespace_init
    from scripts.devcontainer.portable_docker import PROJECT
    from scripts.devcontainer.runtime_authority_install import runtime_context
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_authority_observation import selected_ee_release
    from scripts.devcontainer.worker_ledger_transport import _context
    from scripts.devcontainer.worker_result_runtime import require_result_worker_identity

    if len(sys.argv) not in (6, 7) or os.geteuid() != 1000 or os.getegid() != 1000:
        raise _deny()
    _require_namespace_init()
    _worker_tmpfs_root()
    require_result_worker_identity()
    split_receipt = len(sys.argv) == 7
    split_collect = split_receipt and sys.argv[6] == 'split-collect-v1'
    if split_receipt and sys.argv[6] not in ('split-receipt-v1', 'split-collect-v1'):
        raise _deny()
    project, connection, task_id, launch_nonce, broker_pin = sys.argv[1:6]
    reservation = CombinedLaunchReservation(task_id, launch_nonce)
    if (
        PROJECT.fullmatch(project) is None
        or re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None
        or not valid_reservation(reservation)
        or not _digest(broker_pin)
        or any(
            not os.statvfs(path).f_flag & os.ST_RDONLY
            for path in (
                '/workspace/kaori/app',
                '/workspace/kaori/scripts',
                '/run/kaori/automation-worker-authority',
                '/run/kaori/issuer-authority',
                '/run/kaori/ssh-material-broker/identity.pem',
                '/run/kaori/runtime-authority-input/intake.json',
                '/run/kaori/runtime-authority-input/public-pins.json',
                SOURCE_MOUNT,
                AUTHORITY_MOUNT,
            )
        )
    ):
        raise _deny()
    original = _read_public('intake.json')
    intake = json.loads(original)
    p, _ = _context(project, intake['cluster'], intake['source'], intake['image'], int(connection))
    pins = runtime_context(project, intake['cluster'], intake['source'], intake['image'])

    def read_mounted():
        try:
            if _read_public('intake.json') != original:
                return None
            current_p, _ = _context(project, intake['cluster'], intake['source'], intake['image'], int(connection))
            current_pins = runtime_context(project, intake['cluster'], intake['source'], intake['image'])
            if current_p != p or current_pins != pins:
                return None
            return read_mounted_combined_authority(p, pins, reservation=reservation, now=datetime.now(UTC))
        except Exception:
            return None

    mounted = read_mounted()
    if mounted is None or mounted.binding.ee_digest != selected_ee_release().manifest_digest:
        raise _deny()
    run_combined_namespace(
        mounted,
        reader=sys.stdin.buffer,
        writer=sys.stdout.buffer,
        project=project,
        broker_public_sha256=broker_pin,
        read_current_mount=read_mounted,
        split_receipt=split_receipt,
        split_collect=split_collect,
    )


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Combined technical native worker entry refused; preserve target.') from None
