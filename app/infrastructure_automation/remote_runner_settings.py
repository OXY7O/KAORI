"""Fixed nonsecret Runner settings shared by preparation and native QA (#5530)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

from app.infrastructure_automation.source import AutomationPilotDenied

_SETTINGS: tuple[tuple[str, bool | int], ...] = (
    ('suppress_output_file', True),
    ('suppress_ansible_output', True),
    ('job_timeout', 60),
    ('idle_timeout', 30),
)


def remote_runner_settings() -> dict[str, bool | int]:
    """Return a fresh copy of the qualified fixed profile, never environment values."""
    return dict(_SETTINGS)


def stage_remote_runner_settings(root: Path) -> None:
    """Write only fixed settings to a fresh private workspace owned by the caller.

    The caller owns the qualified tmpfs context and ordinary-exit cleanup.
    Runner 2.4.3 resets API settings if env/settings is missing even with
    suppress_env_files=True. Do not serialize envvars, tokens or SSH keys.
    No Runner import, launch, provider access or execution authority here.
    """
    try:
        if not root.is_absolute() or root.resolve(strict=True) != root:
            raise ValueError
        info = root.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o700
            or info.st_uid != os.geteuid()
        ):
            raise ValueError
        directory = root / 'env'
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)
        path = directory / 'settings'
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(remote_runner_settings(), stream, sort_keys=True, separators=(',', ':'))
    except (OSError, TypeError, ValueError, RuntimeError):
        raise AutomationPilotDenied('Fixed remote Runner settings are unavailable or unqualified') from None


def remote_runner_settings_effective(config: Any) -> bool:
    """Check the effective native config, not cancellation or cessation proof."""
    return all(
        type(getattr(config, name, None)) is type(value) and getattr(config, name, None) == value
        for name, value in _SETTINGS
    )
