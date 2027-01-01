"""Read independently qualified existing Development artifacts, without building.

A clean canonical checkout and exact workspace/portable image are required.
The gate and tooling metadata and physical smoke proofs are requalified
before the review offer. Only immutable digest readbacks are needed during
the same protected approval/preparation lease; no daemon is launched with
the candidate's operational privileges.
"""

import runpy
import subprocess
from pathlib import Path

from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan
from scripts.devcontainer.portable_native_setup_display import _scope
from scripts.devcontainer.result_controller_tooling import ControllerToolingPlan
from scripts.devcontainer.result_gate_artifact import GateArtifactPlan
from scripts.devcontainer.result_live_launcher import LiveResultDeployment


def _deny():
    return ValueError('Exact existing full-native Development artifacts unavailable')


def bind_existing_full_artifact_candidate(scope, *, checkout):
    from scripts.devcontainer import result_controller_tooling as tooling
    from scripts.devcontainer import result_gate_artifact as gate

    _scope(scope)
    root = Path(checkout)
    if root.resolve(strict=True) != root:
        raise _deny()
    portable = runpy.run_path(str(root / '.devcontainer/initialize-portable.py'))

    def command(*args):
        return subprocess.check_output(['docker', *args], text=True, timeout=20).strip()

    initial = portable['preflight']()
    context, _, identity, head = initial
    if (
        scope['project'] != 'kaori-dev-fresh-vscode-' + identity[:16]
        or scope['source'] != head
        or command('context', 'show') != context
    ):
        raise _deny()
    workspace_ref = scope['project'] + '-workspace:latest'
    portable_ref = 'kaori-dev-portable-operator:' + head
    gate_plan = GateArtifactPlan(head)
    workspace = tooling._inspect(workspace_ref)
    operator = tooling._inspect(portable_ref)
    if workspace['Id'] != scope['image']:
        raise _deny()
    tool_plan = ControllerToolingPlan(head, workspace_ref, workspace['Id'], portable_ref, operator['Id'])

    def current_workspace():
        if portable['preflight']() != initial or command('context', 'show') != context:
            raise _deny()

        def git(*args):
            return subprocess.check_output(['git', '-C', str(root), *args], text=True, timeout=15).strip()

        if git('rev-parse', 'HEAD') != head or git('status', '--porcelain', '--untracked-files=all'):
            raise _deny()
        container = command(
            'ps',
            '--no-trunc',
            '-q',
            '--filter',
            'label=com.docker.compose.project=' + scope['project'],
            '--filter',
            'label=com.docker.compose.service=workspace',
        )
        if (
            not _hex(container)
            or command('inspect', '--type', 'container', '--format', '{{.Image}}', container) != scope['image']
        ):
            raise _deny()
        if (
            tooling._inspect(workspace_ref)['Id'] != tool_plan.workspace_id
            or tooling._inspect(portable_ref)['Id'] != tool_plan.portable_id
        ):
            raise _deny()

    # A missing candidate stays unavailable. The existing explicit artifact
    # builders may build only in their separately guarded preparation flow;
    # an absence check followed by Docker tag overwrite is not safe here.
    from scripts.devcontainer.portable_native_setup_display import _hex

    current_workspace()
    gate_artifact = gate.read_exact_gate_candidate(gate_plan, root)
    controller = tooling.read_exact_tooling(tool_plan, root)
    selected = CombinedDeploymentPlan(
        LiveResultDeployment(
            scope['project'],
            scope['connection_id'],
            head,
            gate_artifact.image,
            gate_artifact.package_inventory_sha256,
            controller,
        )
    )

    # Digest identity binds the prior physical package and CLI smoke reads.
    # Changes to current workspace, tags, source, or metadata refuse.
    def current():
        current_workspace()
        observed_gate = gate._inspect(gate_plan.tag)
        observed_controller = tooling._inspect(tool_plan.tag)
        if (
            observed_gate['Id'] != selected.artifact.gate_image
            or observed_controller['Id'] != selected.artifact.controller_image
            or not gate.qualify_gate_image(gate_plan, gate._inspect(gate.BASE), observed_gate)
            or not tooling.qualify_image(tool_plan, tooling._inspect(workspace_ref), observed_controller)
        ):
            raise _deny()
        current_workspace()
        return selected

    current()
    return current
