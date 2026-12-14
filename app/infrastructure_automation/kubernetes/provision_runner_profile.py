"""Prepare a fixed private Kubespray apply profile without starting Runner."""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.infrastructure_automation.ephemeral_ssh import _write_private_file
from app.infrastructure_automation.source import AutomationPilotDenied

_PATH = re.compile(r'/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+')
PROVISION_RUNNER_JOB_SECONDS = 3600
_SETTINGS: tuple[tuple[str, bool | int], ...] = (
    ('suppress_output_file', True),
    ('suppress_ansible_output', True),
    ('job_timeout', PROVISION_RUNNER_JOB_SECONDS),
    ('idle_timeout', 600),
)


@dataclass(frozen=True, slots=True, repr=False)
class ProvisionRunnerProfile:
    config: Path
    settings: Path
    playbook: Literal['cluster.yml'] = 'cluster.yml'
    limit: Literal['k8s_cluster'] = 'k8s_cluster'
    execution_authorized: Literal[False] = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Kubespray apply Runner profile is unqualified')


def require_effective_provision_settings(config: object) -> None:
    """Require the pinned Runner to report the exact fixed apply bounds."""
    for key, expected in _SETTINGS:
        value = getattr(config, key, None)
        if type(value) is not type(expected) or value != expected:
            raise _deny()


def write_provision_runner_profile(root: Path, snapshot: Path) -> ProvisionRunnerProfile:
    """Write only private Ansible config and Runner settings, never credentials.

    The caller must separately validate the source mount, SSH and execution
    environment and own a disposable private tmpfs. Upstream configuration is
    deliberately ignored; without a qualified SSH environment transport fails.
    The fixed Runner caps do not extend the signed window or replace a watchdog.
    """
    try:
        if (
            not root.is_absolute()
            or root.resolve(strict=True) != root
            or not _PATH.fullmatch(str(snapshot))
            or snapshot.resolve(strict=True) != snapshot
            or root.is_relative_to(snapshot)
            or snapshot.is_relative_to(root)
        ):
            raise _deny()
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise _deny()
        roles = snapshot / 'roles'
        library = snapshot / 'library'
        if any(path.resolve(strict=True) != path or not path.is_dir() for path in (roles, library)):
            raise _deny()
        cfg = root / 'ansible.cfg'
        _write_private_file(
            cfg,
            (
                '[defaults]\n'
                'host_key_checking = True\n'
                'fact_caching = memory\n'
                'transport = ssh\n'
                'retry_files_enabled = False\n'
                f'roles_path = {roles}\n'
                f'library = {library}\n'
                '[inventory]\n'
                'enable_plugins = yaml\n'
                '[ssh_connection]\n'
                'ssh_args = -o ProxyCommand=/bin/false\n'
                'usetty = False\n'
                'pipelining = False\n'
                '[privilege_escalation]\n'
                'become = True\n'
                'become_method = sudo\n'
                'become_user = root\n'
                'become_ask_pass = False\n'
            ).encode('ascii'),
        )
        env = root / 'env'
        env.mkdir(mode=0o700)
        env.chmod(0o700)
        settings = env / 'settings'
        _write_private_file(settings, json.dumps(dict(_SETTINGS), sort_keys=True).encode('ascii'))
        return ProvisionRunnerProfile(cfg, settings)
    except (OSError, ValueError, TypeError, RuntimeError):
        raise _deny() from None
