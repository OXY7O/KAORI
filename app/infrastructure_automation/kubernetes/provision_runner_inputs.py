"""Stage credential-free Kubespray apply inputs in an isolated private workspace."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from app.infrastructure_automation.ephemeral_ssh import (
    EphemeralSSHError,
    EphemeralSSHFiles,
    _worker_tmpfs_root,
    _write_private_file,
)
from app.infrastructure_automation.kubernetes.provision_inventory import _render_provision_inventory
from app.infrastructure_automation.kubernetes.provision_runner_profile import (
    ProvisionRunnerProfile,
    write_provision_runner_profile,
)
from app.infrastructure_automation.kubernetes.provision_runtime_guard import build_provision_environment
from app.infrastructure_automation.kubernetes.verification import ExpectedPilotNode
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_preflight_source import REMOTE_GROUP
from app.infrastructure_automation.remote_runner_inputs import _private
from app.infrastructure_automation.source import AutomationPilotDenied


@dataclass(frozen=True, slots=True, repr=False)
class StagedProvisionRunnerInputs:
    inventory: Path
    profile: ProvisionRunnerProfile
    ssh_aliases: tuple[str, ...]
    execution_authorized: Literal[False] = False
    private_input_digests: tuple[str, ...] = ()


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Kubespray staged Runner inputs are unavailable or unqualified')


_MAX_PRIVATE_INPUT_BYTES = 16_384


def _private_input_digests(inventory: Path, profile: ProvisionRunnerProfile) -> tuple[str, ...]:
    root = inventory.parent
    if (
        type(profile) is not ProvisionRunnerProfile
        or profile.execution_authorized is not False
        or profile.playbook != 'cluster.yml'
        or profile.limit != 'k8s_cluster'
        or inventory != root / 'inventory.yaml'
        or profile.config != root / 'ansible.cfg'
        or profile.settings != root / 'env' / 'settings'
    ):
        raise _deny()
    for directory in (root, root / 'env', root / 'home', root / 'local', root / 'tmp'):
        _private(directory, directory=True)
    # Runner may discover control files on its own. Bind the complete input
    # layout, not just the bytes of the three files we explicitly passed.
    if (
        {item.name for item in root.iterdir()} != {'ansible.cfg', 'inventory.yaml', 'env', 'home', 'local', 'tmp'}
        or {item.name for item in (root / 'env').iterdir()} != {'settings'}
        or any(next((root / name).iterdir(), None) is not None for name in ('home', 'local', 'tmp'))
    ):
        raise _deny()
    digests = []
    for path in (inventory, profile.config, profile.settings):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise _deny()
            data = stream.read(_MAX_PRIVATE_INPUT_BYTES + 1)
        if not 0 < len(data) <= _MAX_PRIVATE_INPUT_BYTES:
            raise _deny()
        digests.append(sha256(data).hexdigest())
    return tuple(digests)


@contextmanager
def stage_provision_runner_inputs(
    *,
    snapshot: Path,
    targets: tuple[RemoteFactsTarget, ...],
    nodes: tuple[ExpectedPilotNode, ...],
    pod_cidr: str,
    service_cidr: str,
) -> Iterator[StagedProvisionRunnerInputs]:
    """Stage only the fixed profile and canonical inventory, never transport.

    A future isolated caller must independently recheck the signed Plan and
    source measurement. These files provide neither credential nor execution
    authority and must not outlive the private workspace.
    """
    rendered = _render_provision_inventory(targets=targets, nodes=nodes, pod_cidr=pod_cidr, service_cidr=service_cidr)
    try:
        playbook = snapshot / 'cluster.yml'
        if playbook.resolve(strict=True) != playbook or not stat.S_ISREG(playbook.lstat().st_mode):
            raise _deny()
        private = TemporaryDirectory(prefix='kaori-provision-', dir=_worker_tmpfs_root())
    except (EphemeralSSHError, OSError, ValueError, RuntimeError):
        raise _deny() from None

    with private as directory:
        root = Path(directory)
        try:
            root.chmod(0o700)
            for name in ('home', 'local', 'tmp'):
                work_dir = root / name
                work_dir.mkdir(mode=0o700)
                work_dir.chmod(0o700)
            profile = write_provision_runner_profile(root, snapshot)
            inventory = root / 'inventory.yaml'
            _write_private_file(inventory, rendered)
            digests = _private_input_digests(inventory, profile)
        except OSError:
            raise _deny() from None
        yield StagedProvisionRunnerInputs(
            inventory, profile, tuple(sorted(target.alias for target in targets)), private_input_digests=digests
        )


def build_staged_provision_environment(
    staged: StagedProvisionRunnerInputs, *, ssh: EphemeralSSHFiles
) -> tuple[tuple[str, str], ...]:
    """Bind already-qualified SSH material to the staged aliases, without opening SSH.

    The caller must separately validate and admit the endpoint, credential version,
    trust and runtime. Matching filenames and inventory confer no authority.
    """
    if type(staged) is not StagedProvisionRunnerInputs or staged.execution_authorized is not False:
        raise _deny()
    try:
        root = staged.inventory.parent
        if _private_input_digests(staged.inventory, staged.profile) != staged.private_input_digests:
            raise _deny()
        environment = build_provision_environment(root, ssh)
        aliases = staged.ssh_aliases
        ssh_root = ssh.config.parent
        expected_files = {'ssh_config', 'inventory.ini', 'known_hosts'} | {f'{alias}.key' for alias in aliases}
        if {path.name for path in ssh_root.iterdir()} != expected_files:
            raise _deny()
        for filename in expected_files:
            _private(ssh_root / filename, directory=False)
        expected = ('\n'.join((f'[{REMOTE_GROUP}]', *aliases)) + '\n').encode('ascii')
        with ssh.inventory.open('rb') as stream:
            if stream.read(len(expected) + 1) != expected:
                raise _deny()
        return environment
    except (OSError, UnicodeError, ValueError, TypeError, RuntimeError):
        raise _deny() from None
