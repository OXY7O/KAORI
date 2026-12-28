"""Exact, explicitly admitted Development remote-facts controller entrypoint.

No authority from the application or from a fixture result. Host-side private
operator confirms the public immutable plan before passing its canonical bytes.
The existing paired activation/result transaction and worker-only material
access remain the sole execution route. No Kubespray Apply.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

HEX = re.compile(r'[a-f0-9]{64}')
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
PROJECT = re.compile(r'kaori-dev-fresh-vscode-[a-f0-9]{16}')
SHA = re.compile(r'[a-f0-9]{40}')


@dataclass(frozen=True, slots=True)
class LiveResultDeployment:
    project: str
    connection_id: int
    source: str
    gate_image: str
    package_inventory_sha256: str
    controller_image: str

    def encode(self):
        if not (
            PROJECT.fullmatch(self.project)
            and type(self.connection_id) is int
            and 0 < self.connection_id <= 999999999
            and SHA.fullmatch(self.source)
            and DIGEST.fullmatch(self.gate_image)
            and DIGEST.fullmatch(self.controller_image)
            and HEX.fullmatch(self.package_inventory_sha256)
            and self.gate_image != self.controller_image
        ):
            raise ValueError('Exact Development deployment candidate required')
        return json.dumps(
            {'schema': 'kaori.automation.live_result_deployment.v1', **asdict(self)},
            sort_keys=True,
            separators=(',', ':'),
            ensure_ascii=True,
        ).encode('ascii')

    @property
    def fingerprint(self):
        return sha256(self.encode()).hexdigest()


def decode(raw: bytes) -> LiveResultDeployment:
    if type(raw) is not bytes or not 0 < len(raw) < 4096:
        raise ValueError
    obj = json.loads(raw)
    if obj.pop('schema') != 'kaori.automation.live_result_deployment.v1':
        raise ValueError
    plan = LiveResultDeployment(**obj)
    if plan.encode() != raw:
        raise ValueError
    return plan


def require(ok: bool):
    if not ok:
        raise ValueError('Protected live result deployment refused')


def read_admitted_plan(project: str, connection_id: int) -> LiveResultDeployment:
    from scripts.devcontainer.portable_docker import ROOT

    path = Path('/run/kaori/evidence-tools/deployment.json')
    require(path.is_file() and not path.is_symlink() and bool(os.statvfs(path).f_flag & os.ST_RDONLY))
    plan = decode(path.read_bytes())
    require((plan.project, plan.connection_id) == (project, connection_id))
    require(os.environ.get('KAORI_RESULT_DEPLOYMENT_CONFIRMATION') == plan.fingerprint)

    def git(*a):
        return subprocess.check_output(['git', '-C', str(ROOT), *a], timeout=15).decode().strip()

    require(git('rev-parse', 'HEAD') == plan.source and not git('status', '--porcelain', '--untracked-files=all'))
    return plan


def qualify_public_issuer_volume(project: str, rows: object) -> bool:
    # No implicit creation, foreign driver, bind-backed options or foreign label.
    if not PROJECT.fullmatch(project) or not isinstance(rows, list) or len(rows) != 1:
        return False
    row = rows[0]
    return (
        isinstance(row, dict)
        and row.get('Name') == project + '-issuer-authority'
        and row.get('Driver') == row.get('Scope') == 'local'
        and row.get('Options') in (None, {})
        and isinstance(row.get('Labels'), dict)
        and row['Labels'].get('org.kaori.issuer-authority.project') == project
    )


def qualify_public_issuer_mount(project: str, mounts: object) -> bool:
    if not PROJECT.fullmatch(project) or not isinstance(mounts, list) or not all(isinstance(m, dict) for m in mounts):
        return False
    selected = [m for m in mounts if m.get('Destination') == '/run/kaori/issuer-authority']
    return (
        len(selected) == 1
        and selected[0].get('Type') == 'volume'
        and selected[0].get('Name') == project + '-issuer-authority'
        and selected[0].get('Driver') == 'local'
        and selected[0].get('RW') is False
    )


def qualify_artifacts(plan: LiveResultDeployment, transport):
    from scripts.devcontainer.result_controller_tooling import ControllerToolingPlan, qualify_image
    from scripts.devcontainer.result_gate_artifact import BASE, GateArtifactPlan, _inspect, qualify_gate_image
    from scripts.devcontainer.worker_result_network import _docker
    from scripts.devcontainer.worker_result_network import _inspect as inspect_container

    gate = _inspect(plan.gate_image)
    require(qualify_gate_image(GateArtifactPlan(plan.source), _inspect(BASE), gate) and gate['Id'] == plan.gate_image)
    inventory = subprocess.check_output(
        [
            'docker',
            'run',
            '--rm',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--entrypoint',
            'apk',
            plan.gate_image,
            'list',
            '--installed',
        ],
        timeout=20,
    )
    require(sha256(b'\n'.join(sorted(inventory.splitlines()))).hexdigest() == plan.package_inventory_sha256)
    workspace_ref = plan.project + '-workspace:latest'
    portable_ref = 'kaori-dev-portable-operator:' + plan.source
    workspace, portable = _inspect(workspace_ref), _inspect(portable_ref)
    controller = _inspect(plan.controller_image)
    require(
        workspace['Id'] == transport.image
        and qualify_image(
            ControllerToolingPlan(plan.source, workspace_ref, workspace['Id'], portable_ref, portable['Id']),
            workspace,
            controller,
        )
    )
    name = 'kaori-portable-operator-' + plan.project.rsplit('-', 1)[1]
    identifier = _docker('container', 'inspect', '--format', '{{.Id}}', name)
    require(HEX.fullmatch(identifier) is not None)
    running = inspect_container(identifier)
    require(
        running['Name'] == '/' + name
        and running['Image'] == plan.controller_image
        and controller['Id'] == plan.controller_image
        and qualify_public_issuer_mount(plan.project, running.get('Mounts'))
    )
    require(
        qualify_public_issuer_volume(
            plan.project, json.loads(_docker('volume', 'inspect', plan.project + '-issuer-authority'))
        )
    )
    # The hardened reader verifies the actual mount is read-only and root-owned.
    # The exact signed deployment receipt is still independently resolved when
    # decoding the committed plan; this check grants no material authority.
    from app.security.authority_files import read_authority_file

    pin = read_authority_file(Path('/run/kaori/issuer-authority'), 'root.pub')
    require(pin is not None and HEX.fullmatch(pin.decode('ascii').strip()) is not None)


def broker_pin(project: str, source: str) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from scripts.devcontainer.portable_docker import PARENT, ROOT
    from scripts.devcontainer.portable_worker_custody_setup import _read_private

    state = PARENT / project / 'ssh-material-broker'
    require(state.resolve(strict=True) == state)
    installed = _read_private(state / 'attempted', 128).decode('ascii').strip()
    require(SHA.fullmatch(installed) is not None)
    subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', installed, source], check=True, timeout=15)
    if (state / 'reconcile-attempted').exists() or (state / 'reconcile-attempted').is_symlink():
        reconciled = _read_private(state / 'reconcile-attempted', 128).decode('ascii').strip()
        require(SHA.fullmatch(reconciled) is not None)
        subprocess.run(
            ['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', reconciled, source], check=True, timeout=15
        )
    pub = serialization.load_pem_public_key(_read_private(state / 'public.pem', 4096))
    require(isinstance(pub, rsa.RSAPublicKey) and pub.key_size == 3072)
    assert isinstance(pub, rsa.RSAPublicKey)
    pin = sha256(
        pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
    require(_read_private(state / 'public-pin', 128) == pin.encode('ascii') + b'\n')
    return pin


def exact_gate_binding(plan: LiveResultDeployment):
    from scripts.devcontainer.worker_result_network import GateBinding, _docker, _inspect

    provider = _docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        'label=com.docker.compose.project=' + plan.project,
        '--filter',
        'label=com.docker.compose.service=secret-store',
    )
    require(HEX.fullmatch(provider) is not None)
    name = plan.project + '_default'
    identifier = _docker('network', 'inspect', '--format', '{{.Id}}', name)
    require(HEX.fullmatch(identifier) is not None)
    network = _inspect(identifier, 'network')
    require(network['Name'] == name)
    row = _inspect(provider)
    attached = row['NetworkSettings']['Networks'][name]
    binding = GateBinding(
        plan.project, network['Id'], provider, attached['IPAddress'], plan.gate_image, secrets.token_hex(32)
    )
    binding.verify_provider()
    return binding


def run(project: str, connection_id: int):
    from scripts.devcontainer.result_controller_attempt import prepare_result_attempt
    from scripts.devcontainer.result_controller_binding import prepare_result_controller_binding
    from scripts.devcontainer.worker_evidence_launcher import main as deliver
    from scripts.devcontainer.worker_result_network import ResultNetworkGate

    plan = read_admitted_plan(project, connection_id)
    with ExitStack() as stack:
        controller = prepare_result_controller_binding(project, connection_id)

        def close_controller():
            require(controller.close())

        stack.callback(close_controller)
        qualify_artifacts(plan, controller.transport)
        pin = broker_pin(project, plan.source)
        invoked = False

        def prepare():
            nonlocal invoked
            require(not invoked and controller.current() and broker_pin(project, plan.source) == pin)
            invoked = True
            gate = stack.enter_context(ResultNetworkGate(exact_gate_binding(plan)))
            return prepare_result_attempt(controller, gate, task_id=str(uuid4()), broker_pin=pin)

        outcome = deliver(
            project, connection_id, measurement=True, deliver=True, decisions=True, prepare_result=prepare
        )
        require(invoked and outcome is not None)
        assert outcome is not None
    # Never display private result wire or retry unknown commits.
    print('REMOTE_PREFLIGHT_OUTCOME=' + outcome.status, flush=True)
    return outcome.status == 'committed'


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 3 and re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is not None)
        raise SystemExit(0 if run(sys.argv[1], int(sys.argv[2])) else 1)
    except (Exception, KeyboardInterrupt):
        raise SystemExit(
            'ABORT: protected live result refused or unverified; preserve target. No automatic retry.'
        ) from None
