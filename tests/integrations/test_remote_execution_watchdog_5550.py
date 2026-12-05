"""Actual local-only PID namespace watchdog fixtures and admission negatives."""

from __future__ import annotations

import os
import time
import unittest
from unittest.mock import patch

from app.infrastructure_automation import remote_execution_watchdog as service
from app.infrastructure_automation.source import AutomationPilotDenied


class WatchdogBoundaryTests(unittest.TestCase):
    def test_non_init_denied_before_fork(self) -> None:
        with (
            patch.object(service.os, 'getpid', return_value=2),
            patch.object(service.os, 'fork') as fork,
            self.assertRaises(AutomationPilotDenied),
        ):
            service._run_isolated_watchdog(lambda: 0)
        fork.assert_not_called()

    def test_root_denied_before_fork(self) -> None:
        with (
            patch.object(service.os, 'getpid', return_value=1),
            patch.object(service.os, 'geteuid', return_value=0),
            patch.object(service.os, 'fork') as fork,
            self.assertRaises(AutomationPilotDenied),
        ):
            service._run_isolated_watchdog(lambda: 0)
        fork.assert_not_called()


def _native_probe(mode: str) -> None:
    """Run only inside the network-disabled, per-case disposable CI namespace."""

    def workload() -> int:
        if mode == 'success':
            os.write(1, b'fixture-started\n')
            return 0
        read_fd, write_fd = os.pipe()
        if os.fork() == 0:
            os.close(read_fd)
            os.setsid()
            os.write(1, b'fixture-started\n')
            os.write(write_fd, b'1')
            os.close(write_fd)
            time.sleep(120)
            os._exit(1)
        os.close(write_fd)
        started = os.read(read_fd, 1)
        os.close(read_fd)
        if started != b'1':
            return 1
        if mode == 'hang':
            time.sleep(120)
            return 1
        return 0

    if mode not in ('success', 'residual', 'hang'):
        raise SystemExit(1)
    service._run_isolated_watchdog(workload, timeout_seconds=5)
