"""Internal pinned native Runner execution primitive (#5545).

Caller must own the isolated process, admitted target, and qualified private
inputs. No public dispatch, provider access or runtime admission here.
"""

from __future__ import annotations

import ctypes
import os
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from typing import Any

from app.infrastructure_automation.remote_preflight_facts import RemoteFactsReview, RemoteFactsStream, RemoteFactsTarget
from app.infrastructure_automation.remote_preflight_source import REMOTE_GROUP, REMOTE_PLAYBOOK
from app.infrastructure_automation.remote_runner_settings import (
    remote_runner_settings,
    require_effective_runner_settings,
)
from app.infrastructure_automation.source import AutomationPilotDenied


@dataclass(frozen=True, slots=True)
class NativeRunnerOutcome:
    status: str
    rc: int


def _run_prepared_native(
    *,
    root: Path,
    project: Path,
    inventory: Path,
    playbook: str,
    limit: str,
    on_event: Callable[[dict[str, Any]], bool],
    cancel: Callable[[], bool],
) -> NativeRunnerOutcome:
    """Run inside the caller's already isolated process; never return raw Runner.

    This private execution primitive is not a transport permit or a remote
    entrypoint. Only the network-disabled local QA invokes it currently.
    """
    try:
        if os.geteuid() == 0 or version('ansible-core') != '2.19.15' or version('ansible-runner') != '2.4.3':
            raise AutomationPilotDenied('Native Runner toolchain is unqualified')

        def discard_event(event: dict[str, Any]) -> bool:
            on_event(event)
            return False

        interface = import_module('ansible_runner.interface')
        runner = interface.init_runner(
            private_data_dir=str(root),
            project_dir=str(project),
            playbook=playbook,
            inventory=str(inventory),
            limit=limit,
            ident='native-preflight',
            quiet=True,
            suppress_env_files=True,
            settings=remote_runner_settings(),
            event_handler=discard_event,
            cancel_callback=cancel,
        )
        # init_runner prepares config; run() starts the actual Ansible process.
        require_effective_runner_settings(runner.config)
        runner.run()
        status, rc = runner.status, runner.rc
        if (
            type(status) is not str
            or status not in ('successful', 'failed', 'canceled', 'timeout')
            or type(rc) is not int
        ):
            raise AutomationPilotDenied('Native Runner terminal result is unqualified')
        return NativeRunnerOutcome(status, rc)
    except Exception:
        # Raw provider facts or Runner exception details must not escape.
        # Denial is not evidence of process cessation.
        raise AutomationPilotDenied('Native Runner execution did not qualify') from None


def _owned_children() -> list[int]:
    # Only the current dedicated process's direct children, never a host-wide
    # process scan or an externally supplied PID.
    if len(list(Path('/proc/self/task').iterdir())) != 1:
        raise AutomationPilotDenied('Native supervisor must be single-threaded')
    return [int(pid) for pid in Path(f'/proc/self/task/{os.getpid()}/children').read_text(encoding='ascii').split()]


def _reap_owned_children() -> bool:
    """Terminate only owned children; Linux subreaper adopts escaped descendants."""
    deadline = time.monotonic() + 5
    forced = False
    while time.monotonic() < deadline:
        try:
            reaped, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return forced
        if reaped:
            continue
        for pid in _owned_children():
            # An unreaped direct child cannot reuse its PID. A pidfd further
            # binds the signal to the exact process, not a numeric PID later.
            try:
                fd = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                forced = True
            except ProcessLookupError:
                pass
            finally:
                os.close(fd)
        time.sleep(0.05)
    raise AutomationPilotDenied('Native child cessation unverified')


def _run_supervised_native(run: Callable[[], NativeRunnerOutcome]) -> NativeRunnerOutcome:
    """Single-use disposable Linux process boundary; never call in Celery or Flask.

    A caller-owned outer isolation/watchdog must still destroy this process
    if Runner hangs or local cleanup cannot be established. This does not
    terminate remote SSH descendants or grant remote execution authority.
    """
    try:
        if os.geteuid() == 0 or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL or _owned_children():
            raise AutomationPilotDenied('Native supervisor requires a private child process')
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        current = ctypes.c_int()
        # Linux PR_GET_CHILD_SUBREAPER / PR_SET_CHILD_SUBREAPER.
        if prctl(37, ctypes.byref(current), 0, 0, 0) != 0 or current.value != 0:
            raise AutomationPilotDenied('Native supervisor state unqualified')
        if prctl(36, 1, 0, 0, 0) != 0:
            raise AutomationPilotDenied('Native supervisor unavailable')
        try:
            outcome = run()
        finally:
            forced = _reap_owned_children()
            if prctl(36, 0, 0, 0, 0) != 0:
                raise AutomationPilotDenied('Native supervisor reset failed')
        if forced and outcome.status == 'successful':
            raise AutomationPilotDenied('Successful native result retained live children')
        return outcome
    except Exception:
        raise AutomationPilotDenied('Native supervised execution did not qualify') from None


def _collect_supervised_native_facts(
    *,
    root: Path,
    project: Path,
    inventory: Path,
    targets: tuple[RemoteFactsTarget, ...],
) -> RemoteFactsReview:
    """Compose native supervision and partial facts; no transport admission.

    Currently only the isolated network-disabled QA may call this function.
    Future callers must independently admit source, target, credential and
    runtime, and replace the environment before invoking this primitive.
    """
    stream = RemoteFactsStream(targets)
    try:
        outcome = _run_supervised_native(
            lambda: _run_prepared_native(
                root=root,
                project=project,
                inventory=inventory,
                playbook=Path(REMOTE_PLAYBOOK).name,
                limit=REMOTE_GROUP,
                on_event=stream.event_handler,
                cancel=stream.cancel_callback,
            )
        )
        return stream.finish(status=outcome.status, rc=outcome.rc)
    except Exception:
        stream.request_cancel()
        raise AutomationPilotDenied('Supervised native facts did not qualify') from None
