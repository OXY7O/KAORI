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
from datetime import datetime
from typing import BinaryIO

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_broker import (
    CombinedMaterialReadProof,
    verify_combined_material_read_proof,
)
from app.infrastructure_automation.remote_combined_technical_controller import CombinedControllerAuthority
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
from scripts.devcontainer.worker_combined_technical_session import collect_combined_worker_result


def _deny() -> ValueError:
    return ValueError('Combined protected worker frame refused')


def _receive(stream: BinaryIO, kind: str, fields: set[str]) -> dict:
    raw = stream.readline(MAX_COMBINED_FRAME + 1)
    if not 0 < len(raw) <= MAX_COMBINED_FRAME or not raw.endswith(b'\n'):
        raise _deny()
    frame = json.loads(raw)
    if (
        type(frame) is not dict
        or set(frame) != fields | {'kind'}
        or frame['kind'] != kind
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


def run_combined_worker_protocol(
    authority: CombinedControllerAuthority,
    *,
    reader: BinaryIO,
    writer: BinaryIO,
    expected_task_id: str,
    expected_connection_id: int,
    project: str,
    broker_public_sha256: str,
    source_path: str,
    clock: Callable[[], datetime],
) -> int:
    """Fixed private protocol; never accepts a command, signer or arbitrary source.

    Material acquisition remains behind fresh, nonce-bound reviewer proof.
    The expected authority is not parsed from a packet. A live caller must
    independently derive it and enforce the exact isolated process/deadline.
    """
    session = None
    try:
        if not _digest(broker_public_sha256):
            raise _deny()
        intake_frame = _receive(reader, 'combined-intake', {'wire'})
        intake = decode_combined_intake(
            _bytes(intake_frame['wire'], maximum=32768),
            authority,
            expected_task_id=expected_task_id,
            expected_connection_id=expected_connection_id,
            now=clock(),
        )
        if intake is None:
            raise _deny()
        expires = intake.attempt.consumed.expires_at

        def current():
            if clock() >= expires:
                raise _deny()

        current()
        session = CombinedWorkerSession(intake.binding, intake.targets, intake.task_id, intake.started_at, expires)
        offer = session.offer()
        _send(
            writer,
            {'kind': 'combined-key-offer', 'public_key': offer.public_key.hex(), 'signature': offer.signature.hex()},
        )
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
        material_frame = _receive(reader, 'combined-material', {'wire'})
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


if __name__ == '__main__':
    # A future exact native appointment/authority reader must be registered
    # before this source-only worker is executable. Never fall back to facts.
    raise SystemExit('Combined technical native worker authority is not registered; preserve target.')
