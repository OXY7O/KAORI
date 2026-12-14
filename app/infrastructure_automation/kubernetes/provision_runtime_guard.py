"""Non-authorizing preparation and cancellation guards for the isolated worker."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.kubernetes.provision_runner_profile import PROVISION_RUNNER_JOB_SECONDS
from app.infrastructure_automation.remote_runner_inputs import _private, _runner_replacement_environment
from app.infrastructure_automation.source import AutomationPilotDenied


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Kubespray provision runtime is unqualified')


def build_provision_environment(root: Path, ssh: EphemeralSSHFiles) -> tuple[tuple[str, str], ...]:
    """Return a complete replacement environment, never an ambient overlay.

    Caller must separately prove qualified tmpfs, source and pinned identities.
    """
    try:
        if type(ssh) is not EphemeralSSHFiles or ssh.execution_authorized is not False:
            raise _deny()
        ssh_root = ssh.config.parent
        if (
            root.is_relative_to(ssh_root)
            or ssh_root.is_relative_to(root)
            or ssh.config != ssh_root / 'ssh_config'
            or ssh.known_hosts != ssh_root / 'known_hosts'
            or ssh.inventory != ssh_root / 'inventory.ini'
        ):
            raise _deny()
        for directory in (root, ssh_root, root / 'home', root / 'local', root / 'tmp'):
            _private(directory, directory=True)
        config = root / 'ansible.cfg'
        for path in (config, ssh.config, ssh.known_hosts, ssh.inventory):
            _private(path, directory=False)
        return _runner_replacement_environment(root, config, ssh)
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
        raise _deny() from None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def provision_cancel_guard(*, expires_at: datetime, still_current: Callable[[], bool]) -> Callable[[], bool]:
    """Latch cancellation to the signed deadline, current policy and Runner cap.

    The outer watchdog must still terminate the actual child independently.
    Cancellation is not confirmation that any remote side effect has ceased.
    """
    wall = _utc_now()
    started = monotonic()
    if type(expires_at) is not datetime or expires_at.utcoffset() is None or expires_at <= wall:
        raise _deny()
    deadline = started + min(PROVISION_RUNNER_JOB_SECONDS, (expires_at - wall).total_seconds())
    cancelled = False

    def in_window() -> bool:
        return started <= monotonic() < deadline and _utc_now() < expires_at

    def cancel() -> bool:
        nonlocal cancelled
        if not cancelled:
            try:
                cancelled = not (in_window() and still_current() is True and in_window())
            except (OSError, TypeError, ValueError, RuntimeError):
                cancelled = True
        return cancelled

    return cancel
