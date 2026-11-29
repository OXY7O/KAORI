"""Fixed native Runner settings shared with the pinned local-only QA (#5530)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from app.infrastructure_automation.ephemeral_ssh import _write_private_file
from app.infrastructure_automation.source import AutomationPilotDenied

_SETTINGS: tuple[tuple[str, bool | int], ...] = (
    ('suppress_output_file', True),
    ('suppress_ansible_output', True),
    ('job_timeout', 60),
    ('idle_timeout', 30),
)


def remote_runner_settings() -> dict[str, bool | int]:
    """Return a fresh fixed mapping; no caller-supplied runtime overrides."""
    return dict(_SETTINGS)


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Native Runner settings are unavailable or unqualified')


def write_remote_runner_settings(root: Path) -> Path:
    """Create the nonsecret settings file in a caller-owned private tmpfs.

    Runner 2.4.3 clears API settings when env/settings is absent. The
    caller must own a live, qualified tmpfs workspace; this writer does
    not qualify the mount or grant execution. Never write envvars here.
    """
    try:
        if not root.is_absolute() or root.resolve(strict=True) != root:
            raise _deny()
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise _deny()
        directory = root / 'env'
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)
        path = directory / 'settings'
        content = json.dumps(remote_runner_settings(), sort_keys=True).encode('ascii')
        _write_private_file(path, content)
        with path.open('rb') as stream:
            if stream.read(len(content) + 1) != content:
                raise _deny()
        return path
    except (OSError, ValueError, TypeError, RuntimeError):
        raise _deny() from None


def require_effective_runner_settings(config: object) -> None:
    """Reject a prepared Runner config unless all fixed settings took effect."""
    for key, expected in _SETTINGS:
        actual = getattr(config, key, None)
        if type(actual) is not type(expected) or actual != expected:
            raise _deny()
