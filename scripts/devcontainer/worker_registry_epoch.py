"""One bounded epoch for an isolated public-registry verifier.

The existing verifier finishes the expensive public verification before closed
roles are prepared. It issues the *first* short-lived proof only once the
supervisor sends the exact readiness challenge. No proof refresh, provider
access, signer export, runtime admission or host operation is added.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import time
from collections.abc import Callable
from typing import BinaryIO, Protocol, Self

READY = b'REGISTRY_PROVENANCE_READY\n'
ISSUE = b'{"kind":"issue-registry-proofs"}\n'
_MAX_INPUT = 4 * 16 * 1024 * 1024 + 4 * 2 * 1024 * 1024
_MAX_OUTPUT = 2 * 1024 * 1024


def _deny() -> ValueError:
    return ValueError('Deferred registry proof epoch refused; preserve target')


class RegistryReader(Protocol):
    def readline(self, size: int, /) -> bytes: ...

    def read(self, size: int, /) -> bytes: ...


def serve_deferred_registry(reader: RegistryReader, writer: BinaryIO, issue: Callable[[], bytes]) -> None:
    """Serve exactly one challenge after independently verifying both artifacts."""
    writer.write(READY)
    writer.flush()
    if reader.readline(len(ISSUE) + 1) != ISSUE or reader.read(1) != b'':
        raise _deny()
    raw = issue()
    if not 0 < len(raw) <= _MAX_OUTPUT:
        raise _deny()
    writer.write(raw)
    writer.flush()


def _deadline(seconds: float, maximum: float) -> float:
    if not 0 < seconds <= maximum:
        raise _deny()
    return time.monotonic() + seconds


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _deny()
    return remaining


class DeferredRegistry:
    """One isolated verifier process; no second challenge or cold fallback."""

    def __init__(self, process: subprocess.Popen[bytes]):
        if process.stdin is None or process.stdout is None:
            raise _deny()
        self.process = process
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.ready = False
        self.used = False
        self.closed = False
        os.set_blocking(self.stdin.fileno(), False)
        os.set_blocking(self.stdout.fileno(), False)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def _send(self, raw: bytes, deadline: float) -> None:
        pending = memoryview(raw)
        while pending:
            if not select.select([], [self.stdin], [], _remaining(deadline))[1]:
                raise _deny()
            try:
                written = os.write(self.stdin.fileno(), pending)
            except BlockingIOError:
                continue
            if written <= 0:
                raise _deny()
            pending = pending[written:]
        _remaining(deadline)

    def _read(self, size: int, deadline: float) -> bytes:
        while True:
            if not select.select([self.stdout], [], [], _remaining(deadline))[0]:
                raise _deny()
            try:
                return os.read(self.stdout.fileno(), size)
            except BlockingIOError:
                continue

    def prepare(self, body: bytes, *, seconds: float = 240) -> None:
        if self.ready or self.used or self.closed or not 0 < len(body) <= _MAX_INPUT or b'\n' in body:
            raise _deny()
        deadline = _deadline(seconds, 240)
        self._send(body + b'\n', deadline)
        reply = bytearray()
        while len(reply) < len(READY):
            block = self._read(len(READY) - len(reply), deadline)
            if not block:
                raise _deny()
            reply.extend(block)
        if bytes(reply) != READY or self.process.poll() is not None:
            raise _deny()
        self.ready = True

    def issue(self, *, seconds: float = 20) -> bytes:
        if not self.ready or self.used or self.closed or self.process.poll() is not None:
            raise _deny()
        self.used = True
        deadline = _deadline(seconds, 20)
        self._send(ISSUE, deadline)
        self.stdin.close()
        result = bytearray()
        while True:
            chunk = self._read(min(65536, _MAX_OUTPUT + 1 - len(result)), deadline)
            if not chunk:
                break
            result.extend(chunk)
            if len(result) > _MAX_OUTPUT:
                raise _deny()
        if self.process.wait(timeout=_remaining(deadline)) != 0 or not result:
            raise _deny()
        raw = bytes(result)
        parsed = json.loads(raw)
        if (
            type(parsed) is not dict
            or set(parsed) != {'worker', 'ee'}
            or any(type(value) is not str or not value for value in parsed.values())
            or json.dumps(parsed, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') != raw
        ):
            raise _deny()
        return raw

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if not self.stdin.closed:
            self.stdin.close()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            raise _deny() from None
        finally:
            self.stdout.close()
