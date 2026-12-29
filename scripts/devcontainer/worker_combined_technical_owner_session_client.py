"""Exact prewarmed owner/reviewer role pair adapter for one combined operation.

Source-only; actual container creation and independent inspection remain
supervisor responsibilities. No cold fallback on a failed prepared pipe.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from scripts.devcontainer.worker_combined_technical_owner_session import (
    _OWNER,
    _REVIEW,
    MAX_FRAME,
    session_ready,
    session_request,
    session_response,
)
from scripts.devcontainer.worker_result_process import ResultPipe


def _deny():
    return ValueError('Protected prepared combined owner exchange refused')


class CombinedOwnerPipe(ResultPipe):
    """Only this typed v4 owner pipe may carry its bounded nested result frame.

    Reuse the same nonblocking deadline/readback implementation; leave the
    historical ResultPipe cap unchanged for every other caller.
    """

    def __init__(self, process):
        if process.stdin is None or process.stdout is None:
            raise _deny()
        self._process = process
        self._max = MAX_FRAME
        self._read = process.stdout.fileno()
        self._write = process.stdin.fileno()
        self._buffer = bytearray()
        os.set_blocking(self._read, False)
        os.set_blocking(self._write, False)


class CombinedOwnerRoleClient:
    def __init__(self, process, reservation, request_fingerprint, role, *, split_receipt=False):
        if type(split_receipt) is not bool:
            raise _deny()
        self.split_receipt = split_receipt
        self.pipe = CombinedOwnerPipe(process)
        self.reservation, self.request_fingerprint, self.role = reservation, request_fingerprint, role
        self.ready_state = False
        self.bound = False
        self.dead = False
        self.seen = set()

    def ready(self, deadline):
        if self.ready_state or self.dead:
            raise _deny()
        try:
            if self.pipe.receive(deadline) != json.loads(
                session_ready(self.role, self.reservation, self.request_fingerprint, split_receipt=self.split_receipt)
            ):
                raise _deny()
            self.ready_state = True
        except Exception:
            self.dead = True
            raise

    def bind_projection(self, wire, nonce, deadline):
        if not self.ready_state or self.bound or self.dead or nonce not in self.seen:
            raise _deny()
        try:
            self.pipe.send({'projection': wire.hex(), 'nonce': nonce}, deadline)
            if self.pipe.receive(deadline) != {'bound_projection': sha256(wire).hexdigest()}:
                raise _deny()
            self.bound = True
        except Exception:
            self.dead = True
            raise

    def call(self, operation, nonce, raw, deadline):
        if (
            not self.ready_state
            or self.dead
            or nonce in self.seen
            or len(self.seen) >= 128
            or operation not in (_REVIEW if self.role == 'reviewer' else _OWNER)
            or not self.bound
            and operation not in ('combined-request-prove', 'combined-request-read')
        ):
            raise _deny()
        self.seen.add(nonce)
        try:
            self.pipe.send(json.loads(session_request(operation, nonce, raw)), deadline)
            reply = self.pipe.receive(deadline)
            result = bytes.fromhex(reply['wire'])
            if not result or json.loads(session_response(operation, nonce, raw, result)) != reply:
                raise _deny()
            return result
        except Exception:
            self.dead = True
            raise

    def finish(self, deadline):
        if not self.dead:
            try:
                self.pipe.send({'finish': asdict(self.reservation)}, deadline)
                reply = self.pipe.receive(deadline)
                if reply != {
                    'schema': (
                        'kaori.automation.combined_fresh_owner_session_finished.v1'
                        if self.split_receipt
                        else 'kaori.automation.combined_owner_session_finished.v1'
                    ),
                    'role': self.role,
                    'reservation': asdict(self.reservation),
                }:
                    raise _deny()
            except Exception:
                # Already retired after read-result or refused write.
                pass
        self.dead = True
        return self.pipe.finish(deadline)


class PreparedCombinedOwnerExchange:
    """No fallback. Every domain helper uses these same private role pipes."""

    def __init__(
        self, reviewer, owner, *, binding_current, clock=lambda: datetime.now(UTC), deadline_limit=lambda: None
    ):
        if (
            reviewer.role != 'reviewer'
            or owner.role != 'owner'
            or reviewer.reservation != owner.reservation
            or reviewer.request_fingerprint != owner.request_fingerprint
        ):
            raise _deny()
        self.reviewer, self.owner, self.binding_current, self.clock = reviewer, owner, binding_current, clock
        self.failed = False
        self.deadline_limit = deadline_limit

    def exchange(self, operation, raw, timeout, nonce):
        if self.failed or not self.binding_current():
            raise _deny()
        try:
            if operation not in _REVIEW | _OWNER or type(timeout) is not int or not 0 < timeout <= 60:
                raise _deny()
            role = self.reviewer if operation in _REVIEW else self.owner
            deadline = self.clock() + timedelta(seconds=timeout)
            limit = self.deadline_limit()
            if limit is not None:
                deadline = min(deadline, limit)
            if self.clock() >= deadline:
                raise _deny()
            value = role.call(operation, nonce, raw, deadline)
            if not self.binding_current() or self.clock() >= deadline:
                raise _deny()
            return value
        except Exception:
            self.failed = True
            raise

    def bind_request(self, bound, scope, deadline):
        from scripts.devcontainer.worker_combined_technical_request_transport import collect_current_combined_request

        captures = []
        result = collect_current_combined_request(
            bound,
            scope,
            clock=self.clock,
            exchange=self.exchange,
            capture_current=lambda nonce, wire: captures.append((nonce, wire)),
        )
        if result is None or len(captures) != 1:
            self.failed = True
            return None
        nonce, wire = captures[0]
        try:
            self.reviewer.bind_projection(wire, nonce, deadline)
            self.owner.bind_projection(wire, nonce, deadline)
            if not self.binding_current():
                raise _deny()
        except Exception:
            self.failed = True
            return None
        return result
