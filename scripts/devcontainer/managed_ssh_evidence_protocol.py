"""Standard-library private producer/controller pipe; no web/CLI token output."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import time
from collections.abc import Callable
from typing import BinaryIO

from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter, canonical_statement
from scripts.devcontainer.managed_ssh_evidence_failure_context import (
    cleanup_stage,
    mark_stage,
    reject_failure_frame,
)

START = 'kaori.local.managed_ssh_producer.start.v1'
REQUEST = 'kaori.local.managed_ssh_producer.request.v1'
RESPONSE = 'kaori.local.managed_ssh_producer.response.v1'
RESULT = 'kaori.local.managed_ssh_producer.result.v1'
_MAX = 131072
_MAX_FRAMES = 128
_FIELDS = {
    'schema',
    'state',
    'deployment_evidence_ref',
    'issuer_evidence_ref',
    'key_sha256',
    'statement_sha256',
    'issuer_signature',
    'source_owner_id',
    'checker_id',
    'issued_at',
    'expires_at',
}


def _deny():
    return ValueError('Managed SSH evidence producer exchange refused; preserve target.')


def _hex(value, length=64):
    return type(value) is str and len(value) == length and re.fullmatch(r'[a-f0-9]+', value) is not None


def _token(value):
    return type(value) is str and 1 <= len(value) <= 4096 and all(33 <= ord(c) <= 126 for c in value)


def frame(reader: BinaryIO):
    raw = reader.readline(_MAX + 1)
    if not raw:
        return None
    if len(raw) > _MAX or not raw.endswith(b'\n'):
        raise _deny()
    try:
        value = json.loads(raw)
        if type(value) is not dict or canonical_statement(value) + b'\n' != raw:
            raise _deny()
        return value
    except Exception:
        raise _deny() from None


def write(writer: BinaryIO, value: dict):
    raw = canonical_statement(value) + b'\n'
    if len(raw) > _MAX:
        raise _deny()
    writer.write(raw)
    writer.flush()


def decode(value, limit):
    if type(value) is not str or len(value) > 2 * limit:
        raise _deny()
    raw = base64.b64decode(value, validate=True)
    if not 0 < len(raw) <= limit or base64.b64encode(raw).decode('ascii') != value:
        raise _deny()
    return raw


def public_payload(raw: bytes) -> bytes:
    """Wire shape only; independent cryptographic and DB finalization follow."""
    try:
        value = json.loads(raw)
        if (
            set(value) != _FIELDS
            or value['schema'] != 'kaori.secrets.typed_credential_evidence.v1'
            or value['state'] != 'active'
            or canonical_statement(value) != raw
            or not all(
                _hex(value[k])
                for k in ('deployment_evidence_ref', 'issuer_evidence_ref', 'key_sha256', 'statement_sha256')
            )
            or not _hex(value['issuer_signature'], 128)
            or type(value['source_owner_id']) is not int
            or type(value['checker_id']) is not int
            or value['source_owner_id'] <= 0
            or value['checker_id'] <= 0
            or value['source_owner_id'] == value['checker_id']
            or not all(type(value[k]) is str and 0 < len(value[k]) <= 40 for k in ('issued_at', 'expires_at'))
        ):
            raise _deny()
        return raw
    except Exception:
        raise _deny() from None


def drive_exchange(
    reader: BinaryIO,
    writer: BinaryIO,
    *,
    expected_ref: str,
    packet: bytes,
    read_current: Callable[[], bool],
    acquire: Callable[[str], str],
    retire: Callable[[str, str], None],
    on_public_result: Callable[[bytes], None] | None = None,
) -> bytes:
    """Only currentness or exactly ordered sign/inspect parent delivery is permitted.

    The host records handles immediately, verifies currentness again after
    login, and retires every known parent even if producer IO or cleanup fails.
    No generic request/command or material may cross this private channel.
    """
    parents = []
    result = None
    exchange_finished = False
    try:
        mark_stage('producer-start')
        if (
            not _hex(expected_ref)
            or type(packet) is not bytes
            or not 0 < len(packet) <= 65536
            or read_current() is not True
        ):
            raise _deny()
        write(
            writer, {'schema': START, 'attempt_ref': expected_ref, 'packet': base64.b64encode(packet).decode('ascii')}
        )
        challenges = set()
        for sequence in range(1, _MAX_FRAMES + 1):
            mark_stage('producer-frame')
            msg = frame(reader)
            reject_failure_frame(msg, expected_job='producer')
            if (
                msg is None
                or msg.get('attempt_ref') != expected_ref
                or type(msg.get('sequence')) is not int
                or msg['sequence'] != sequence
                or read_current() is not True
            ):
                raise _deny()
            if msg.get('schema') == REQUEST:
                op = msg.get('operation')
                challenge = msg.get('challenge')
                if not _hex(challenge, 32) or challenge in challenges:
                    raise _deny()
                challenges.add(challenge)
                keys = {'schema', 'attempt_ref', 'sequence', 'challenge', 'operation'}
                response = {
                    'schema': RESPONSE,
                    'attempt_ref': expected_ref,
                    'sequence': sequence,
                    'challenge': challenge,
                    'operation': op,
                }
                if op == 'current' and set(msg) == keys:
                    pass
                elif op == 'login' and set(msg) == keys | {'purpose'} and len(parents) < 2:
                    role = ('sign', 'inspect')[len(parents)]
                    if msg['purpose'] != role or sequence == 1:
                        raise _deny()
                    mark_stage(role + '-login')
                    token = acquire(role)
                    if not _token(token) or any(t == token for _, t in parents):
                        raise _deny()
                    parents.append((role, token))
                    mark_stage('parent-current')
                    if read_current() is not True:
                        raise _deny()
                    response.update(purpose=role, parent=token)
                else:
                    raise _deny()
                write(writer, response)
            elif msg.get('schema') == RESULT:
                if set(msg) != {'schema', 'attempt_ref', 'sequence', 'payload'} or len(parents) != 2:
                    raise _deny()
                result = public_payload(decode(msg['payload'], 16384))
                mark_stage('producer-frame')
                trailing = frame(reader)
                reject_failure_frame(trailing, expected_job='producer')
                if trailing is not None or read_current() is not True:
                    raise _deny()
                if on_public_result is not None:
                    mark_stage('proof-observe')
                    on_public_result(result)
                break
            else:
                raise _deny()
        if result is None:
            raise _deny()
        exchange_finished = True
    except Exception:
        raise _deny() from None
    finally:
        with cleanup_stage(preserve=not exchange_finished):
            complete = True
            for role, token in reversed(parents):
                try:
                    retire(role, token)
                except Exception:
                    complete = False
            if not complete:
                if exchange_finished:
                    mark_stage('parent-retirement')
                raise _deny()
    return result


def run_private_producer_process(
    command: list[str],
    *,
    expected_ref: str,
    packet: bytes,
    read_current,
    acquire,
    retire,
    stop_owned: Callable[[], None],
    timeout: int = 90,
    on_public_result: Callable[[bytes], None] | None = None,
) -> bytes:
    """Protected host launches one attested command, with bounded IO and cleanup."""
    if type(timeout) is not int or not 1 <= timeout <= 90 or not command:
        raise _deny()
    deadline = time.monotonic() + timeout
    try:
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
        ) as child:
            try:
                result = drive_exchange(
                    _DeadlineReader(child.stdout.fileno(), deadline),
                    _DeadlineWriter(child.stdin.fileno(), deadline),
                    expected_ref=expected_ref,
                    packet=packet,
                    read_current=read_current,
                    acquire=acquire,
                    retire=retire,
                    on_public_result=on_public_result,
                )
                if child.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
                    raise _deny()
                return result
            except Exception:
                if child.poll() is None:
                    child.kill()
                    child.wait()
                raise _deny() from None
    except Exception:
        try:
            stop_owned()
        finally:
            raise _deny() from None
