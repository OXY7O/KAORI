"""Build the non-authorizing deadline for a dedicated Kubespray watchdog."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from time import monotonic
from typing import Never

from app.infrastructure_automation.kubernetes.provision_runner_profile import PROVISION_RUNNER_JOB_SECONDS
from app.infrastructure_automation.remote_execution_watchdog import _require_namespace_init, _run_namespace_child
from app.infrastructure_automation.source import AutomationPilotDenied


@dataclass(frozen=True, slots=True, repr=False)
class ProvisionWatchdogWindow:
    """Both clocks must remain in bounds; the window is not launch authority."""

    started: float
    deadline: float
    expires_at: datetime

    def live(self, *, wall: datetime, tick: float) -> bool:
        return (
            type(wall) is datetime
            and wall.tzinfo is UTC
            and type(tick) in (float, int)
            and isfinite(tick)
            and self.started <= tick < self.deadline
            and wall < self.expires_at
        )


def provision_watchdog_window(*, expires_at: datetime, wall: datetime, started: float) -> ProvisionWatchdogWindow:
    """Calculate a capped window using the already verified grant's UTC expiry."""
    if (
        type(expires_at) is not datetime
        or expires_at.tzinfo is not UTC
        or type(wall) is not datetime
        or wall.tzinfo is not UTC
        or type(started) not in (float, int)
        or not isfinite(started)
        or started < 0
        or expires_at <= wall
    ):
        raise AutomationPilotDenied('Kubespray watchdog window is unqualified')
    limit = min(PROVISION_RUNNER_JOB_SECONDS, (expires_at - wall).total_seconds())
    deadline = started + limit
    if not isfinite(deadline) or deadline <= started:
        raise AutomationPilotDenied('Kubespray watchdog window is unqualified')
    return ProvisionWatchdogWindow(started=started, deadline=deadline, expires_at=expires_at)


def _run_provision_watchdog(run: Callable[[], int], *, expires_at: datetime) -> Never:
    """Enforce time bounds from the disposable namespace init.

    The caller owns grant validation, per-run isolation, and hard outer
    teardown. The child still rechecks durable claim and revocation.
    Exiting this namespace does not certify remote process cessation.
    """
    _require_namespace_init()
    window = provision_watchdog_window(expires_at=expires_at, wall=datetime.now(UTC), started=monotonic())
    _run_namespace_child(run, active=lambda: window.live(wall=datetime.now(UTC), tick=monotonic()))
