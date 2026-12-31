"""Private exact combined native Runner inputs and supervised collection.

Only the admitted worker's exact material tuple may enter the transient
v4 inventory. The old facts group and arbitrary source or inventory cannot
be substituted. No job, transport or live route is registered here.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from app.infrastructure_automation.ephemeral_ssh import (
    EphemeralSSHFiles,
    SSHMaterialTarget,
    _prepare,
    _validate_targets,
    _worker_tmpfs_root,
)
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_material import (
    CombinedMaterialPlan,
    qualify_combined_material_plan,
)
from app.infrastructure_automation.remote_combined_technical_replacement import CombinedCredentialReplacementEvidence
from app.infrastructure_automation.remote_combined_technical_source import (
    _EXPECTED_BLOBS,
    TECHNICAL_CANDIDATE_SHA,
    TECHNICAL_GROUP,
    TECHNICAL_PLAYBOOK,
    CombinedTechnicalSourceReview,
    CombinedTechnicalSourceSnapshot,
    combined_technical_source_fingerprint,
)
from app.infrastructure_automation.remote_combined_technical_stream import (
    CombinedTechnicalReview,
    RemoteCombinedTechnicalStream,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_preflight_source import _read_pinned_blob
from app.infrastructure_automation.remote_runner_execution import _run_prepared_native, _run_supervised_native
from app.infrastructure_automation.remote_runner_inputs import _private, _runner_replacement_environment
from app.infrastructure_automation.remote_runner_settings import write_remote_runner_settings
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.infrastructure_automation.source import AutomationPilotDenied


@dataclass(frozen=True, slots=True, repr=False)
class CombinedEphemeralSSHFiles:
    config: Path
    known_hosts: Path
    inventory: Path
    parameter_fingerprint: str
    execution_authorized: bool = False

    @property
    def ssh_args(self) -> str:
        return EphemeralSSHFiles(self.config, self.known_hosts, self.inventory).ssh_args


@dataclass(frozen=True, slots=True, repr=False)
class CombinedRunnerInputs:
    private_data_dir: Path
    project_dir: Path
    inventory: Path
    playbook: str
    limit: str
    parameter_fingerprint: str
    replacement_environment: tuple[tuple[str, str], ...]
    execution_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined native Runner input is unavailable or unqualified')


@contextmanager
def prepare_combined_ephemeral_ssh(
    material: tuple[SSHMaterialTarget, ...],
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    plan: CombinedMaterialPlan,
    proof: CombinedCredentialReplacementEvidence,
    now,
) -> Iterator[CombinedEphemeralSSHFiles]:
    """Private v4 fixed-group tmpfs assembly after authenticated material delivery."""
    try:
        if not qualify_combined_material_plan(plan, binding=binding, targets=targets, proof=proof, now=now):
            raise _deny()
        _validate_targets(material)
        observed = {(m.alias, m.address, m.port, m.host_key, m.host_key_digest) for m in material}
        expected = {(h.alias, h.address, h.port, h.public_key, h.host_key_digest) for h in plan.hosts}
        if observed != expected:
            raise _deny()
        parent = _worker_tmpfs_root()
        with TemporaryDirectory(prefix='kaori-combined-ssh-', dir=parent) as directory:
            root = Path(directory)
            root.chmod(0o700)
            ssh = _prepare(root, material, _combined_candidate=True)
            yield CombinedEphemeralSSHFiles(
                ssh.config, ssh.known_hosts, ssh.inventory, binding.statement()['parameter_fingerprint']
            )
    except Exception:
        raise _deny() from None


@contextmanager
def prepare_combined_runner_inputs(
    source: CombinedTechnicalSourceSnapshot,
    ssh: CombinedEphemeralSSHFiles,
    targets: tuple[RemoteFactsTarget, ...],
    *,
    binding: CombinedTechnicalResultBinding,
) -> Iterator[CombinedRunnerInputs]:
    try:
        if (
            type(binding) is not CombinedTechnicalResultBinding
            or binding.targets_fingerprint != technical_targets_fingerprint(targets)
            or type(source) is not CombinedTechnicalSourceSnapshot
            or type(source.review) is not CombinedTechnicalSourceReview
            or source.review.revision != TECHNICAL_CANDIDATE_SHA
            or source.review.fingerprint != combined_technical_source_fingerprint()
            or source.review.fingerprint != binding.source_review_fingerprint
            or source.execution_authorized is not False
            or source.review.execution_authorized is not False
            or source.review.mutation_authorized is not False
            or type(ssh) is not CombinedEphemeralSSHFiles
            or ssh.execution_authorized is not False
            or ssh.parameter_fingerprint != binding.statement()['parameter_fingerprint']
        ):
            raise _deny()
        aliases = _qualified_targets(targets)
        private = ssh.config.parent
        _private(source.root, directory=True)
        _private(private, directory=True)
        if source.root == private or source.root in private.parents or private in source.root.parents:
            raise _deny()
        for name, pin in _EXPECTED_BLOBS.items():
            path = source.root / name
            _private(path, directory=False)
            for parent in path.parents:
                if parent == source.root:
                    break
                _private(parent, directory=True)
            _read_pinned_blob(source.root, name, pin)
        paths = set(_EXPECTED_BLOBS)
        paths.update(str(parent) for name in _EXPECTED_BLOBS for parent in Path(name).parents if parent != Path('.'))
        if {str(path.relative_to(source.root)) for path in source.root.rglob('*')} != paths:
            raise _deny()
        if (
            ssh.config != private / 'ssh_config'
            or ssh.known_hosts != private / 'known_hosts'
            or ssh.inventory != private / 'inventory.ini'
        ):
            raise _deny()
        expected = {'ssh_config', 'known_hosts', 'inventory.ini'} | {alias + '.key' for alias in aliases}
        if {path.name for path in private.iterdir()} != expected:
            raise _deny()
        for filename in expected:
            _private(private / filename, directory=False)
        inventory = ('\n'.join((f'[{TECHNICAL_GROUP}]', *sorted(aliases))) + '\n').encode('ascii')
        with ssh.inventory.open('rb') as stream:
            if stream.read(len(inventory) + 1) != inventory:
                raise _deny()
        parent = _worker_tmpfs_root()
        if not private.is_relative_to(parent):
            raise _deny()
        with TemporaryDirectory(prefix='kaori-combined-runner-', dir=parent) as directory:
            root = Path(directory)
            root.chmod(0o700)
            for name in ('home', 'tmp', 'local'):
                path = root / name
                path.mkdir(mode=0o700)
                path.chmod(0o700)
            write_remote_runner_settings(root)
            yield CombinedRunnerInputs(
                root,
                (source.root / TECHNICAL_PLAYBOOK).parent,
                ssh.inventory,
                Path(TECHNICAL_PLAYBOOK).name,
                TECHNICAL_GROUP,
                ssh.parameter_fingerprint,
                _runner_replacement_environment(root, source.root / 'ansible/ansible.cfg', ssh),
            )
    except Exception:
        raise _deny() from None


def collect_supervised_combined_native(
    inputs: CombinedRunnerInputs,
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    current: Callable[[], bool],
    deadline_current: Callable[[], bool],
    clock_boundary: Callable[[str, str], bool] | None = None,
) -> CombinedTechnicalReview:
    """Only the deployment-owned disposable worker supplies current and deadline checks."""
    stream = RemoteCombinedTechnicalStream(targets)
    try:
        if (
            type(inputs) is not CombinedRunnerInputs
            or inputs.execution_authorized is not False
            or inputs.playbook != Path(TECHNICAL_PLAYBOOK).name
            or inputs.limit != TECHNICAL_GROUP
            or inputs.parameter_fingerprint != binding.statement()['parameter_fingerprint']
            or binding.targets_fingerprint != technical_targets_fingerprint(targets)
            or current() is not True
            or deadline_current() is not True
        ):
            raise _deny()

        def run():
            return _run_prepared_native(
                root=inputs.private_data_dir,
                project=inputs.project_dir,
                inventory=inputs.inventory,
                playbook=inputs.playbook,
                limit=inputs.limit,
                on_event=stream.event_handler,
                cancel=lambda: stream.cancel_callback() or deadline_current() is not True,
            )

        if clock_boundary is not None:
            from scripts.devcontainer.combined_clock_boundary import ClockBoundaryRelay, prepare_clock_action

            if not callable(clock_boundary):
                raise _deny()
            fixed = prepare_clock_action(inputs.private_data_dir)
            if any(name in os.environ for name in fixed):
                raise _deny()

            def bracketed():
                # The thread exists only inside the single-process supervisor;
                # it has stopped before the native child reaper runs.
                with ClockBoundaryRelay(
                    inputs.private_data_dir, tuple(target.alias for target in targets), clock_boundary
                ):
                    os.environ.update(fixed)
                    try:
                        return run()
                    finally:
                        for name in fixed:
                            os.environ.pop(name, None)

            result = _run_supervised_native(bracketed)
        else:
            result = _run_supervised_native(run)
        if current() is not True or deadline_current() is not True:
            raise _deny()
        return stream.finish(status=result.status, rc=result.rc)
    except Exception:
        stream.request_cancel()
        raise _deny() from None
