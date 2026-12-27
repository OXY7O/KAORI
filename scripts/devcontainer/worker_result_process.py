"""Bounded private pipe for an independently qualified disposable result worker.

Only the deployment host may instantiate this from its exact Docker attach
process. A pipe exit is not local namespace removal; the independent host
observer must verify that separately. No command creation or live launch.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
from datetime import UTC, datetime

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_attempt_authority import MAX_READ_ONLY_ATTEMPT_SECONDS

_MAX = 65536


def _deny() -> ValueError:
    return ValueError('Protected result worker pipe refused')


def _remaining(deadline: datetime) -> float:
    seconds = (deadline - datetime.now(UTC)).total_seconds()
    if not 0 < seconds <= MAX_READ_ONLY_ATTEMPT_SECONDS:
        raise _deny()
    return seconds


class ResultPipe:
    """A single frame at a time, with the original signed deadline."""

    def __init__(self, process: subprocess.Popen[bytes], *, frame_max: int = _MAX):
        if process.stdin is None or process.stdout is None or not _MAX <= frame_max <= 400128:
            raise _deny()
        self._process = process
        self._max = frame_max
        self._read = process.stdout.fileno()
        self._write = process.stdin.fileno()
        self._buffer = bytearray()
        os.set_blocking(self._read, False)
        os.set_blocking(self._write, False)

    def send(self, frame: dict, deadline: datetime) -> None:
        raw = canonical_statement(frame) + b'\n'
        if len(raw) > self._max:
            raise _deny()
        pending = memoryview(raw)
        try:
            while pending:
                if not select.select([], [self._write], [], _remaining(deadline))[1]:
                    raise _deny()
                try:
                    n = os.write(self._write, pending)
                except BlockingIOError:
                    continue
                if n <= 0:
                    raise _deny()
                pending = pending[n:]
            _remaining(deadline)
        except (OSError, TypeError):
            raise _deny() from None

    def receive(self, deadline: datetime) -> dict:
        try:
            while b'\n' not in self._buffer:
                if len(self._buffer) >= self._max or not select.select([self._read], [], [], _remaining(deadline))[0]:
                    raise _deny()
                try:
                    block = os.read(self._read, self._max + 1 - len(self._buffer))
                except BlockingIOError:
                    continue
                if not block:
                    raise _deny()
                self._buffer.extend(block)
            line, _, tail = self._buffer.partition(b'\n')
            self._buffer = bytearray(tail)
            packet = json.loads(line)
            if len(line) + 1 > self._max or type(packet) is not dict or canonical_statement(packet) != line:
                raise _deny()
            _remaining(deadline)
            return packet
        except (OSError, TypeError, UnicodeError, ValueError):
            raise _deny() from None

    def finish(self, deadline: datetime) -> bool:
        """Require no extra stdout and exact successful attach exit, before teardown."""
        try:
            if self._buffer or self._process.stdin is None:
                return False
            self._process.stdin.close()
            while True:
                if not select.select([self._read], [], [], _remaining(deadline))[0]:
                    return False
                try:
                    block = os.read(self._read, _MAX)
                except BlockingIOError:
                    continue
                if block:
                    return False
                break
            return self._process.wait(timeout=_remaining(deadline)) == 0
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
