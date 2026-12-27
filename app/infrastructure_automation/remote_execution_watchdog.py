"""Outer disposable PID namespace watchdog candidate (#5550).

Only an independently isolated per-execution runtime may invoke this private
primitive. PID 1 checks are necessary, not runtime attestation. Never use in
shared Flask/Celery or claim remote SSH cessation from namespace exit.
"""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Never

from app.infrastructure_automation.remote_attempt_authority import (
    MAX_READ_ONLY_ATTEMPT_SECONDS,
    ConsumedAttemptAuthority,
    consumed_attempt_current,
)
from app.infrastructure_automation.remote_runner_execution import _owned_children
from app.infrastructure_automation.source import AutomationPilotDenied

_MAX_SECONDS = 75
_TIMEOUT = 124
_DENIED = 125


def _completion_code(status: int, active: Callable[[], bool]) -> int:
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        return _DENIED
    while active():
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return 0 if active() else _TIMEOUT
        if pid == 0:
            # PID 1 has adopted at least one surviving child. Never report
            # success; exiting the dedicated namespace terminates it.
            return _DENIED
    return _TIMEOUT


def _require_namespace_init() -> None:
    if os.getpid() != 1 or os.geteuid() == 0 or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL or _owned_children():
        raise AutomationPilotDenied('Isolated watchdog boundary unqualified')


def _run_namespace_child(run: Callable[[], int], *, active: Callable[[], bool]) -> Never:
    """Use only from a checked disposable PID init with an external watchdog."""
    if not active():
        os._exit(_TIMEOUT)
    try:
        child = os.fork()
        if child == 0:
            try:
                result = run()
                os._exit(0 if type(result) is int and result == 0 else _DENIED)
            except BaseException:
                os._exit(_DENIED)

        while active():
            pid, status = os.waitpid(child, os.WNOHANG)
            if pid == child:
                os._exit(_completion_code(status, active))
            time.sleep(0.05)
        # Linux kills all remaining processes in this private PID namespace
        # when its init exits, including separate process groups/sessions.
        os._exit(_TIMEOUT)
    except BaseException:
        # No exception details or raw child output cross this boundary.
        os._exit(_DENIED)


def _run_isolated_watchdog(
    run: Callable[[], int],
    *,
    timeout_seconds: int = _MAX_SECONDS,
    _attempt_authority: ConsumedAttemptAuthority | None = None,
) -> Never:
    """Exit the disposable namespace, never return to a long-lived caller.

    The outer runtime must independently enforce private PID namespace,
    per-execution mounts, a deadline and teardown even if this init hangs.
    The callback is internal, not an arbitrary user-supplied operation.
    """
    bound = _MAX_SECONDS
    if _attempt_authority is not None:
        now = datetime.now(UTC)
        if not consumed_attempt_current(_attempt_authority, now=now):
            raise AutomationPilotDenied('Isolated watchdog boundary unqualified')
        bound = min(MAX_READ_ONLY_ATTEMPT_SECONDS, int((_attempt_authority.expires_at - now).total_seconds()))
    if type(timeout_seconds) is not int or not 0 < timeout_seconds <= (
        _MAX_SECONDS if _attempt_authority is None else MAX_READ_ONLY_ATTEMPT_SECONDS
    ):
        raise AutomationPilotDenied('Isolated watchdog boundary unqualified')
    timeout_seconds = min(timeout_seconds, bound)
    if timeout_seconds <= 0:
        raise AutomationPilotDenied('Isolated watchdog boundary unqualified')
    _require_namespace_init()
    deadline = time.monotonic() + timeout_seconds
    _run_namespace_child(run, active=lambda: time.monotonic() < deadline)
