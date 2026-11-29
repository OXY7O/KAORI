"""Internal pinned native Runner execution primitive (#5545).

Caller must own the isolated process, admitted target, and qualified private
inputs. No public dispatch, provider access or runtime admission here.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from typing import Any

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
