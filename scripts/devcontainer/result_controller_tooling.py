"""Exact local dependency tooling for the protected result controller.

The existing portable operator has the Docker CLI but not application
dependencies; the verified Development workspace image has the inverse.
Build only the narrow tool image, never start a deployment or admit a role.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

_SHA = re.compile(r'[a-f0-9]{40}')
_DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
_WORKSPACE = re.compile(r'kaori-dev-fresh-vscode-[a-f0-9]{16}-workspace:latest')


def _deny() -> ValueError:
    return ValueError('Protected result controller tooling refused')


@dataclass(frozen=True, slots=True)
class ControllerToolingPlan:
    source: str
    workspace_ref: str
    workspace_id: str
    portable_ref: str
    portable_id: str

    def validate(self) -> None:
        if (
            not _SHA.fullmatch(self.source)
            or not _WORKSPACE.fullmatch(self.workspace_ref)
            or self.portable_ref != 'kaori-dev-portable-operator:' + self.source
            or not _DIGEST.fullmatch(self.workspace_id)
            or not _DIGEST.fullmatch(self.portable_id)
            or self.workspace_id == self.portable_id
        ):
            raise _deny()

    @property
    def tag(self) -> str:
        self.validate()
        return (
            'kaori-dev-result-controller:' + self.source + '-' + self.workspace_id[7:19] + '-' + self.portable_id[7:19]
        )

    @property
    def labels(self) -> dict[str, str]:
        self.validate()
        return {
            'org.opencontainers.image.revision': self.source,
            'org.kaori.result-controller.workspace-id': self.workspace_id,
            'org.kaori.result-controller.portable-id': self.portable_id,
            'org.kaori.result-controller.scope': 'local-tooling-only',
        }


def build_args(plan: ControllerToolingPlan) -> list[str]:
    plan.validate()
    args = [
        'build',
        '--network',
        'none',
        '--pull=false',
        '--build-arg',
        'WORKSPACE_IMAGE=' + plan.workspace_ref,
        '--build-arg',
        'PORTABLE_IMAGE=' + plan.portable_ref,
        '--tag',
        plan.tag,
    ]
    for key, value in plan.labels.items():
        args += ['--label', key + '=' + value]
    return [*args, '-']


def qualify_image(plan: ControllerToolingPlan, base: dict, result: dict) -> bool:
    try:
        plan.validate()
        layers = base['RootFS']['Layers']
        observed = result['RootFS']['Layers']
        config = result['Config']
        return (
            base['Id'] == plan.workspace_id
            and _DIGEST.fullmatch(result['Id']) is not None
            and result['Id'] != plan.workspace_id
            and base['Os'] == result['Os'] == 'linux'
            and base['Architecture'] == result['Architecture'] == 'amd64'
            and type(layers) is list
            and len(layers) > 0
            and len(observed) == len(layers) + 2
            and observed[:-2] == layers
            and config['User'] == 'vscode'
            and [value for value in config['Env'] if value.startswith('HOME=')] == ['HOME=/home/vscode']
            and config['Entrypoint'] == ['python']
            and config['WorkingDir'] == '/workspace/kaori'
            and not any(
                config['Labels'].get(k)
                for k in ('com.docker.compose.project', 'com.docker.compose.service', 'com.docker.compose.version')
            )
            and all(config['Labels'].get(k) == v for k, v in plan.labels.items())
        )
    except Exception:
        return False


def _inspect(reference: str) -> dict:
    output = subprocess.run(['docker', 'image', 'inspect', reference], capture_output=True, check=False, timeout=15)
    if output.returncode != 0 or not 0 < len(output.stdout) <= 1024 * 1024:
        raise _deny()
    rows = json.loads(output.stdout)
    if len(rows) != 1:
        raise _deny()
    return rows[0]


def _cli_digest(image: str, path: str = '/usr/local/bin/docker') -> str:
    args = [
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
        'sha256sum',
        image,
        path,
    ]
    result = subprocess.run(args, capture_output=True, check=False, timeout=20, text=True)
    match = re.fullmatch(r'([a-f0-9]{64})  ' + re.escape(path) + r'\n?', result.stdout)
    if result.returncode != 0 or match is None:
        raise _deny()
    return match.group(1)


def prepare_tooling(plan: ControllerToolingPlan, dockerfile: bytes, checkout: Path) -> str:
    """Qualify only a local dependency image. No protected mounts or daemon socket in smoke."""
    plan.validate()
    base = _inspect(plan.workspace_ref)
    portable = _inspect(plan.portable_ref)
    if base['Id'] != plan.workspace_id or portable['Id'] != plan.portable_id or not 0 < len(dockerfile) <= 8192:
        raise _deny()
    # Exact committed Dockerfile supplied by the deployment caller, not a user command.
    result = subprocess.run(
        ['docker', *build_args(plan)], input=dockerfile, capture_output=True, check=False, timeout=180
    )
    if result.returncode != 0:
        raise _deny()
    return qualify_existing_tooling(plan, checkout)


def qualify_existing_tooling(plan: ControllerToolingPlan, checkout: Path) -> str:
    """Qualify existing immutable local tooling without building or operational mounts."""
    plan.validate()
    base = _inspect(plan.workspace_ref)
    portable = _inspect(plan.portable_ref)
    if base['Id'] != plan.workspace_id or portable['Id'] != plan.portable_id:
        raise _deny()
    observed = _inspect(plan.tag)
    if (
        not qualify_image(plan, base, observed)
        or _inspect(plan.workspace_ref)['Id'] != plan.workspace_id
        or _inspect(plan.portable_ref)['Id'] != plan.portable_id
        or any(
            _cli_digest(plan.portable_id, path) != _cli_digest(observed['Id'], path)
            for path in (
                '/usr/local/bin/docker',
                '/usr/local/bin/kaori-portable-operator',
                '/usr/local/libexec/docker/cli-plugins/docker-compose',
            )
        )
    ):
        raise _deny()
    image = observed['Id']
    args = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--read-only',
        '--user',
        '0:0',
        '--cap-drop',
        'ALL',
        '--cap-add',
        'SETUID',
        '--cap-add',
        'SETGID',
        '--security-opt',
        'no-new-privileges:true',
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'setpriv',
    ]
    for directory in ('app', 'scripts'):
        args += ['--mount', f'type=bind,source={checkout / directory},target=/workspace/kaori/{directory},readonly']
    smoke = subprocess.run(
        [
            *args,
            image,
            '--reuid=1000',
            '--regid=1000',
            '--groups=1000',
            '--no-new-privs',
            'python',
            '-B',
            '-c',
            'import json, os, subprocess; import flask, sqlalchemy, cryptography; '
            'assert os.getuid() == 1000 and os.environ.get("HOME") == "/home/vscode"; '
            'from scripts.devcontainer.worker_result_connected import run_connected_attempt; '
            'from scripts.devcontainer.worker_result_role_client import PrewarmedLedger; '
            'assert subprocess.run(["docker","--version"],capture_output=True,check=False).returncode==0; '
            'probe = subprocess.run(["docker", "compose", "--project-directory", "/workspace/kaori", '
            '"--env-file", "/dev/null", "--project-name", "kaori-result-controller-smoke", "-f", "-", '
            '"config", "--format", "json"], input=json.dumps({"services": {"probe": {"image": "scratch"}}}), '
            'text=True, capture_output=True, check=False); '
            'assert probe.returncode == 0 and json.loads(probe.stdout)["services"]["probe"]["image"] == "scratch"; '
            'print("RESULT_CONTROLLER_DEPENDENCIES=PASS")',
        ],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if smoke.returncode != 0 or smoke.stdout.strip() != b'RESULT_CONTROLLER_DEPENDENCIES=PASS':
        raise _deny()
    return image


def prepare_exact_tooling(plan: ControllerToolingPlan, checkout: Path) -> str:
    """Production-side preparation uses only the clean accepted Git source."""
    plan.validate()

    def git(*args: str) -> bytes:
        return subprocess.check_output(['git', '-C', str(checkout), *args], timeout=15)

    def current() -> bool:
        return git('rev-parse', 'HEAD').decode().strip() == plan.source and not git(
            'status', '--porcelain', '--untracked-files=all'
        )

    if not current():
        raise _deny()
    relative = '.devcontainer/Dockerfile.result-controller'
    raw = git('show', plan.source + ':' + relative)
    if (checkout / relative).read_bytes() != raw:
        raise _deny()
    image = prepare_tooling(plan, raw, checkout)
    if not current():
        raise _deny()
    return image


def read_exact_tooling(plan: ControllerToolingPlan, checkout: Path) -> str:
    plan.validate()

    def git(*args: str) -> bytes:
        return subprocess.check_output(['git', '-C', str(checkout), *args], timeout=15)

    def current():
        return (
            git('rev-parse', 'HEAD').decode().strip() == plan.source
            and not git('status', '--porcelain', '--untracked-files=all')
            and (checkout / '.devcontainer/Dockerfile.result-controller').read_bytes()
            == git('show', plan.source + ':.devcontainer/Dockerfile.result-controller')
        )

    if not current():
        raise _deny()
    image = qualify_existing_tooling(plan, checkout)
    if not current():
        raise _deny()
    return image
