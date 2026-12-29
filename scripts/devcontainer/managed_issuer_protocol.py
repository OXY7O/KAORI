"""Standard-library public-only host/possession job exchange."""

from __future__ import annotations

import base64
import json
import os
import re
import select
import subprocess
import time
from collections.abc import Callable
from typing import BinaryIO


def canonical_statement(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def _valid_signature(value: object, version: object) -> bool:
    if type(version) is not int or not 1 <= version <= 2147483647 or not isinstance(value, str):
        return False
    prefix = f'vault:v{version}:'
    if not value.startswith(prefix) or len(value) > 112:
        return False
    encoded = value[len(prefix) :]
    try:
        raw = base64.b64decode(encoded, validate=True)
        return len(raw) == 64 and base64.b64encode(raw).decode('ascii') == encoded
    except (ValueError, UnicodeError):
        return False


_REQUEST = 'kaori.issuer.possession.request.v1'
_PENDING = 'kaori.issuer.possession.pending.v1'
_RESULT = 'kaori.issuer.possession.result.v1'
_MAX = 32768
_MAX_FRAMES = 12


def _deny() -> ValueError:
    return ValueError('Managed possession job protocol refused; preserve target.')


def _frame(reader: BinaryIO) -> dict | None:
    raw = reader.readline(_MAX + 1)
    if not raw:
        return None
    if len(raw) > _MAX or not raw.endswith(b'\n'):
        raise _deny()
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or canonical_statement(value) + b'\n' != raw:
            raise _deny()
        return value
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise _deny() from None


def _write(writer: BinaryIO, value: dict) -> None:
    raw = canonical_statement(value) + b'\n'
    if len(raw) > _MAX:
        raise _deny()
    writer.write(raw)
    writer.flush()


def _digest(bundle: dict) -> str:
    try:
        digest = bundle['possession']['challenge_sha256']
    except (KeyError, TypeError):
        raise _deny() from None
    if not isinstance(digest, str) or re.fullmatch(r'[a-f0-9]{64}', digest) is None:
        raise _deny()
    return digest


def drive_public_exchange(
    reader: BinaryIO, writer: BinaryIO, *, expected: dict, read_pending: Callable[[], dict | None]
) -> str:
    """Host-side bounded exchange; caller must enforce process timeout and exact isolation."""
    digest = _digest(expected)
    exact = canonical_statement(expected)
    requested = False
    for _ in range(_MAX_FRAMES):
        message = _frame(reader)
        if message is None:
            raise _deny()
        if message.get('schema') == _REQUEST:
            if set(message) != {'schema', 'challenge_sha256'} or message['challenge_sha256'] != digest:
                raise _deny()
            current = read_pending()
            if current is None or canonical_statement(current) != exact:
                raise _deny()
            _write(writer, {'schema': _PENDING, 'bundle': current})
            requested = True
        elif message.get('schema') == _RESULT:
            if (
                not requested
                or set(message) != {'schema', 'challenge_sha256', 'signature'}
                or message['challenge_sha256'] != digest
                or not _valid_signature(message['signature'], expected['key_version'])
            ):
                raise _deny()
            current = read_pending()
            if current is None or canonical_statement(current) != exact or _frame(reader) is not None:
                raise _deny()
            return message['signature']
        else:
            raise _deny()
    raise _deny()


class _DeadlineReader:
    def __init__(self, fd: int, deadline: float):
        self.fd = fd
        self.deadline = deadline
        self.buffer = bytearray()

    def readline(self, limit: int) -> bytes:
        while True:
            newline = self.buffer.find(b'\n')
            if newline >= 0 or len(self.buffer) >= limit:
                count = min(newline + 1, limit) if newline >= 0 else limit
                raw = bytes(self.buffer[:count])
                del self.buffer[:count]
                return raw
            left = self.deadline - time.monotonic()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                raise _deny()
            chunk = os.read(self.fd, min(8192, limit - len(self.buffer)))
            if not chunk:
                raw = bytes(self.buffer)
                self.buffer.clear()
                return raw
            self.buffer.extend(chunk)


class _DeadlineWriter:
    def __init__(self, fd: int, deadline: float):
        self.fd = fd
        self.deadline = deadline
        os.set_blocking(fd, False)

    def write(self, data: bytes) -> int:
        position = 0
        while position < len(data):
            left = self.deadline - time.monotonic()
            if left <= 0 or not select.select([], [self.fd], [], left)[1]:
                raise _deny()
            try:
                count = os.write(self.fd, data[position:])
            except BlockingIOError:
                continue
            if count <= 0:
                raise _deny()
            position += count
        return position

    def flush(self) -> None:
        pass


def run_public_possession_process(
    command: list[str], *, expected: dict, read_pending: Callable[[], dict | None], timeout: int = 90
) -> str:
    """Internal host adapter; the caller supplies only the already attested job command.

    Never forward raw job stderr. Stop this one owned process on timeout/refusal,
    and never retry an uncertain signer result. The caller owns isolated-job cleanup.
    """
    if type(timeout) is not int or not 1 <= timeout <= 120 or not command:
        raise _deny()
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
    ) as child:
        assert child.stdout is not None and child.stdin is not None
        try:
            result = drive_public_exchange(
                _DeadlineReader(child.stdout.fileno(), deadline),
                _DeadlineWriter(child.stdin.fileno(), deadline),
                expected=expected,
                read_pending=read_pending,
            )
            if child.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
                raise _deny()
            return result
        except (OSError, subprocess.TimeoutExpired, ValueError):
            if child.poll() is None:
                child.kill()
                child.wait()
            raise _deny() from None
