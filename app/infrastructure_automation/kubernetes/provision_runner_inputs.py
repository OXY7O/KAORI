"""Stage credential-free Kubespray apply inputs in an isolated private workspace."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from app.infrastructure_automation.ephemeral_ssh import (
    EphemeralSSHError,
    EphemeralSSHFiles,
    _worker_tmpfs_root,
    _write_private_file,
)
from app.infrastructure_automation.kubernetes.provision_inventory import _render_provision_inventory
from app.infrastructure_automation.kubernetes.provision_runner_profile import (
    ProvisionRunnerProfile,
    require_effective_provision_settings,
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


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Kubespray staged Runner inputs are unavailable or unqualified')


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
        except OSError:
            raise _deny() from None
        yield StagedProvisionRunnerInputs(inventory, profile, tuple(sorted(target.alias for target in targets)))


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
        _private(staged.inventory, directory=False)
        return environment
    except (OSError, UnicodeError, ValueError, TypeError, RuntimeError):
        raise _deny() from None


def _initialize_staged_provision_runner(
    staged: StagedProvisionRunnerInputs,
    *,
    snapshot: Path,
    ssh: EphemeralSSHFiles,
    on_event: Callable[[dict[str, Any]], bool],
    cancel: Callable[[], bool],
) -> Any:
    """Initialize inert Runner in a caller-owned disposable process.

    The caller must independently admit the signed source, claim, target,
    credentials and worker runtime and replace the process environment. This
    internal configuration primitive must not start Runner or grant execution.
    """
    try:
        expected_env = dict(build_staged_provision_environment(staged, ssh=ssh))
        if (
            os.geteuid() == 0
            or dict(os.environ) != expected_env
            or version('ansible-core') != '2.19.15'
            or version('ansible-runner') != '2.4.3'
            or cancel()
        ):
            raise _deny()
        root = staged.inventory.parent
        env = root / 'env'
        _private(env, directory=True)
        if (
            staged.inventory != root / 'inventory.yaml'
            or staged.profile.config != root / 'ansible.cfg'
            or staged.profile.settings != env / 'settings'
            or staged.profile.execution_authorized is not False
            or {path.name for path in root.iterdir()}
            != {'inventory.yaml', 'ansible.cfg', 'env', 'home', 'local', 'tmp'}
            or {path.name for path in env.iterdir()} != {'settings'}
            or snapshot.resolve(strict=True) != snapshot
            or snapshot.is_relative_to(root)
            or root.is_relative_to(snapshot)
        ):
            raise _deny()
        _private(staged.profile.config, directory=False)
        _private(staged.profile.settings, directory=False)
        playbook = snapshot / 'cluster.yml'
        if playbook.resolve(strict=True) != playbook or not stat.S_ISREG(playbook.lstat().st_mode):
            raise _deny()

        def discard_event(event: dict[str, Any]) -> bool:
            on_event(event)
            return False

        runner = import_module('ansible_runner.interface').init_runner(
            private_data_dir=str(root),
            project_dir=str(snapshot),
            playbook='cluster.yml',
            inventory=str(staged.inventory),
            limit='k8s_cluster',
            ident='native-kubespray-apply',
            quiet=True,
            suppress_env_files=True,
            fact_cache_type='memory',
            event_handler=discard_event,
            cancel_callback=cancel,
        )
        config = runner.config
        require_effective_provision_settings(config)
        if (
            runner.status != 'unstarted'
            or config.cwd != str(snapshot)
            or config.command
            != ['ansible-playbook', '-i', str(staged.inventory), '--limit', 'k8s_cluster', 'cluster.yml']
            or config.fact_cache_type != 'memory'
            or 'ANSIBLE_CACHE_PLUGIN_CONNECTION' in config.env
            or any(config.env.get(key) != value for key, value in expected_env.items())
            or cancel()
        ):
            raise _deny()
        return runner
    except Exception:
        # Runner exceptions can contain environment, filesystem or credential details.
        raise _deny() from None
