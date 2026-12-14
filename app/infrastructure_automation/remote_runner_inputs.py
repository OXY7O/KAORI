"""Unwired, non-authorizing Runner input assembly (#5509)."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles, _worker_tmpfs_root
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_preflight_source import (
    _EXPECTED_BLOBS,
    REMOTE_CANDIDATE_SHA,
    REMOTE_GROUP,
    REMOTE_PLAYBOOK,
    RemoteSourceReview,
    RemoteSourceSnapshot,
    _read_pinned_blob,
)
from app.infrastructure_automation.remote_runner_settings import write_remote_runner_settings
from app.infrastructure_automation.source import AutomationPilotDenied


@dataclass(frozen=True, slots=True, repr=False)
class RemoteRunnerInputs:
    """Candidate paths and replacement environment, not a transport permit."""

    private_data_dir: Path
    project_dir: Path
    inventory: Path
    playbook: str
    limit: str
    replacement_environment: tuple[tuple[str, str], ...]
    execution_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Remote Runner input candidate is unavailable or unqualified')


def _private(path: Path, *, directory: bool) -> None:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise _deny()
    info = path.lstat()
    if (
        info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
        or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
    ):
        raise _deny()


def _check_inputs(
    source: RemoteSourceSnapshot,
    ssh: EphemeralSSHFiles,
    targets: tuple[RemoteFactsTarget, ...],
) -> None:
    if (
        type(source) is not RemoteSourceSnapshot
        or type(ssh) is not EphemeralSSHFiles
        or source.execution_authorized is not False
        or type(source.review) is not RemoteSourceReview
        or source.review.revision != REMOTE_CANDIDATE_SHA
        or source.review.execution_authorized is not False
        or ssh.execution_authorized is not False
    ):
        raise _deny()
    aliases = _qualified_targets(targets)
    _private(source.root, directory=True)
    _private(ssh.config.parent, directory=True)
    if (
        source.root == ssh.config.parent
        or source.root in ssh.config.parents
        or ssh.config.parent in source.root.parents
    ):
        raise _deny()
    for name, pin in _EXPECTED_BLOBS.items():
        path = source.root / name
        _private(path, directory=False)
        for parent in path.parents:
            if parent == source.root:
                break
            _private(parent, directory=True)
        _read_pinned_blob(source.root, name, pin)
    expected_paths = set(_EXPECTED_BLOBS)
    expected_paths.update(
        str(parent) for name in _EXPECTED_BLOBS for parent in Path(name).parents if parent != Path('.')
    )
    actual = {str(path.relative_to(source.root)) for path in source.root.rglob('*')}
    if actual != expected_paths:
        raise _deny()
    root = ssh.config.parent
    if ssh.config != root / 'ssh_config' or ssh.inventory != root / 'inventory.ini':
        raise _deny()
    if ssh.known_hosts != root / 'known_hosts':
        raise _deny()
    expected = {'ssh_config', 'inventory.ini', 'known_hosts'} | {alias + '.key' for alias in aliases}
    if {path.name for path in root.iterdir()} != expected:
        raise _deny()
    for filename in expected:
        _private(root / filename, directory=False)
    inventory = ('\n'.join((f'[{REMOTE_GROUP}]', *sorted(aliases))) + '\n').encode('ascii')
    with ssh.inventory.open('rb') as stream:
        if stream.read(len(inventory) + 1) != inventory:
            raise _deny()


def _runner_replacement_environment(root: Path, config: Path, ssh: EphemeralSSHFiles) -> tuple[tuple[str, str], ...]:
    env = {
        'PATH': '/usr/local/bin:/usr/bin:/bin',
        'HOME': str(root / 'home'),
        'LANG': 'C.UTF-8',
        'TMPDIR': str(root / 'tmp'),
        'ANSIBLE_CONFIG': str(config),
        'ANSIBLE_LOCAL_TEMP': str(root / 'local'),
        'ANSIBLE_HOST_KEY_CHECKING': 'True',
        'ANSIBLE_SSH_ARGS': ssh.ssh_args,
        'ANSIBLE_SSH_COMMON_ARGS': '',
        'ANSIBLE_SSH_EXTRA_ARGS': '',
        # The pinned SSH plugin otherwise adds -tt to some commands,
        # overriding RequestTTY=no and failing restricted logins.
        'ANSIBLE_SSH_USETTY': 'False',
        'ANSIBLE_PIPELINING': 'False',
        'ANSIBLE_RETRY_FILES_ENABLED': 'False',
    }
    return tuple(sorted(env.items()))


@contextmanager
def prepare_remote_runner_inputs(
    source: RemoteSourceSnapshot,
    ssh: EphemeralSSHFiles,
    targets: tuple[RemoteFactsTarget, ...],
) -> Iterator[RemoteRunnerInputs]:
    """Assemble only fixed inputs for a future separately admitted worker.

    Caller must own live trusted source/SSH contexts, exact current endpoint,
    credential and trust selections and runtime admission. This is structural
    validation, not provenance; no subprocess or Runner invocation. A future
    isolated launcher must replace (not merge) the process environment.
    """
    try:
        _check_inputs(source, ssh, targets)
        parent = _worker_tmpfs_root()
        if not ssh.config.parent.is_relative_to(parent):
            raise _deny()
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
        raise _deny() from None
    # Runner artifacts may contain sensitive raw facts; no disk fallback.
    with TemporaryDirectory(prefix='kaori-remote-runner-', dir=parent) as directory:
        root = Path(directory)
        try:
            root.chmod(0o700)
            home = root / 'home'
            local = root / 'local'
            tmp = root / 'tmp'
            for path in (home, local, tmp):
                path.mkdir(mode=0o700)
                path.chmod(0o700)
            write_remote_runner_settings(root)
            inputs = RemoteRunnerInputs(
                root,
                (source.root / REMOTE_PLAYBOOK).parent,
                ssh.inventory,
                Path(REMOTE_PLAYBOOK).name,
                REMOTE_GROUP,
                _runner_replacement_environment(root, source.root / 'ansible/ansible.cfg', ssh),
            )
        except (OSError, ValueError, TypeError, RuntimeError):
            raise _deny() from None
        yield inputs
