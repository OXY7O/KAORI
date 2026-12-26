"""Execute the fixed Kubespray playbook in an already admitted private worker.

The caller must be the isolated execution adapter with a current Run grant,
runtime admission, source mount, scoped SSH material and outer watchdog.
No route, shared Celery task, or broker dispatch calls this source candidate.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from importlib import import_module
from importlib.metadata import version

from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.kubernetes.provision_admission_readback import _read_canonical_provision_admission
from app.infrastructure_automation.kubernetes.provision_apply_outcome import (
    ProvisionApplyOutcomeStream,
    ProvisionApplyRecap,
)
from app.infrastructure_automation.kubernetes.provision_runner_inputs import (
    StagedProvisionRunnerInputs,
    build_staged_provision_environment,
)
from app.infrastructure_automation.kubernetes.provision_runner_profile import (
    _SETTINGS,
    require_effective_provision_settings,
)
from app.infrastructure_automation.kubernetes.provision_source import ProvisionSourceCandidate
from app.infrastructure_automation.kubernetes.provision_worker_prepare import PreparedProvisionWorker
from app.infrastructure_automation.remote_runner_execution import NativeRunnerOutcome, _run_supervised_native
from app.infrastructure_automation.source import AutomationPilotDenied


def _run_provision_native(
    *,
    prepared: PreparedProvisionWorker,
    staged: StagedProvisionRunnerInputs,
    ssh: EphemeralSSHFiles,
    task_id: str,
    provision_source: ProvisionSourceCandidate,
) -> ProvisionApplyRecap | None:
    """Run cluster.yml, reduce recap only, and never mark the cluster Ready.

    This low-level adapter must run inside the existing dedicated supervised
    child, not a pooled worker process. The outer owner replaces the process
    environment exactly and enforces actual namespace teardown. It also owns
    scoped credential acquisition and the separate independent API readback.
    """
    try:
        if (
            type(prepared) is not PreparedProvisionWorker
            or type(staged) is not StagedProvisionRunnerInputs
            or prepared.execution_authorized is not False
            or prepared.credentials_authorized is not False
            or prepared.evidence.execution_authorized is not False
            or staged.execution_authorized is not False
            or prepared.cancel() is not False
            or os.geteuid() == 0
            or version('ansible-core') != '2.19.15'
            or version('ansible-runner') != '2.4.3'
        ):
            return None
        environment = build_staged_provision_environment(staged, ssh=ssh)
        # Runner must not inherit DB/OpenBao tokens, an SSH agent, or arbitrary
        # Ansible options. The dedicated caller installs the replacement.
        if dict(os.environ) != dict(environment):
            return None
        admission = _read_canonical_provision_admission(
            prepared,
            task_id=task_id,
            provision_source=provision_source,
        )
        if admission is None or datetime.now(UTC) >= admission.expires_at:
            return None
        stream = ProvisionApplyOutcomeStream(staged.ssh_aliases)

        def cancelled() -> bool:
            return prepared.cancel() is not False

        def invoke() -> NativeRunnerOutcome:
            if cancelled() or datetime.now(UTC) >= admission.expires_at:
                raise AutomationPilotDenied('Kubespray Run is no longer current')
            runner = import_module('ansible_runner.interface').init_runner(
                private_data_dir=str(staged.inventory.parent),
                project_dir=str(prepared.snapshot),
                playbook='cluster.yml',
                inventory=str(staged.inventory),
                limit='k8s_cluster',
                ident='kubespray-apply',
                quiet=True,
                suppress_env_files=True,
                settings=dict(_SETTINGS),
                event_handler=stream.event_handler,
                cancel_callback=cancelled,
            )
            require_effective_provision_settings(runner.config)
            if cancelled() or datetime.now(UTC) >= admission.expires_at:
                raise AutomationPilotDenied('Kubespray Run is no longer current')
            runner.run()
            return NativeRunnerOutcome(runner.status, runner.rc)

        outcome = _run_supervised_native(invoke)
        if cancelled():
            return None
        return stream.finish(status=outcome.status, rc=outcome.rc)
    except Exception:
        # Raw Ansible output, credentials and provider exception details never
        # cross the boundary. This is not proof of remote cessation.
        return None
