"""Source-qualified, immutable local candidate for the nft result network gate.

The local build is not a public publisher, trusted release or installed
deployment. Actual gate admission remains separate and must name an exact
qualified image digest; fixture image IDs are never silently selected.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

BASE = 'alpine@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b'
NFT_VERSION = '1.1.6-r1'
_SHA = re.compile(r'[a-f0-9]{40}')
_DIGEST = re.compile(r'sha256:[a-f0-9]{64}')


def _deny() -> ValueError:
    return ValueError('Protected result gate artifact refused')


@dataclass(frozen=True, slots=True)
class GateArtifactPlan:
    source: str

    def validate(self):
        if not _SHA.fullmatch(self.source):
            raise _deny()

    @property
    def tag(self) -> str:
        self.validate()
        return 'kaori-dev-result-network-gate:' + self.source

    @property
    def labels(self) -> dict[str, str]:
        self.validate()
        return {
            'org.opencontainers.image.revision': self.source,
            'org.kaori.result-gate.base': BASE,
            'org.kaori.result-gate.nftables': NFT_VERSION,
            'org.kaori.result-gate.scope': 'development-fixture-only',
        }


@dataclass(frozen=True, slots=True)
class GateArtifact:
    source: str
    image: str
    package_inventory_sha256: str
    deployment_authorized: bool = field(default=False, init=False)


def build_args(plan: GateArtifactPlan) -> list[str]:
    plan.validate()
    args = ['build', '--pull=false', '--tag', plan.tag]
    for key, value in plan.labels.items():
        args += ['--label', key + '=' + value]
    return [*args, '-']


def qualify_gate_image(plan: GateArtifactPlan, base: dict, image: dict) -> bool:
    try:
        plan.validate()
        layers, observed = base['RootFS']['Layers'], image['RootFS']['Layers']
        config = image['Config']
        return (
            base['Id'] == BASE.split('@')[1]
            and _DIGEST.fullmatch(image['Id']) is not None
            and image['Id'] != base['Id']
            and base['Os'] == image['Os'] == 'linux'
            and base['Architecture'] == image['Architecture'] == 'amd64'
            and type(layers) is list
            and len(layers) > 0
            and len(observed) == len(layers) + 1
            and observed[:-1] == layers
            and config['Entrypoint'] == ['/bin/sh']
            and config['Cmd'] == ['-c', 'exec sleep 120']
            and all(config['Labels'].get(k) == v for k, v in plan.labels.items())
            and not any(
                config['Labels'].get(k)
                for k in ('com.docker.compose.project', 'com.docker.compose.service', 'com.docker.compose.version')
            )
        )
    except Exception:
        return False


def _inspect(ref: str) -> dict:
    raw = subprocess.check_output(['docker', 'image', 'inspect', ref], timeout=15)
    if not 0 < len(raw) <= 1024 * 1024:
        raise _deny()
    rows = json.loads(raw)
    if len(rows) != 1:
        raise _deny()
    return rows[0]


def prepare_gate_candidate(plan: GateArtifactPlan, dockerfile: bytes) -> GateArtifact:
    """Build local candidate from pinned base and signed exact APK package only."""
    plan.validate()
    if not 0 < len(dockerfile) <= 8192:
        raise _deny()
    base = _inspect(BASE)
    if base['Id'] != BASE.split('@')[1]:
        raise _deny()
    result = subprocess.run(
        ['docker', *build_args(plan)], input=dockerfile, capture_output=True, check=False, timeout=180
    )
    if result.returncode != 0:
        raise _deny()
    return qualify_existing_gate_candidate(plan)


def qualify_existing_gate_candidate(plan: GateArtifactPlan) -> GateArtifact:
    """Inspect exact already-built local gate and read package evidence; never build."""
    plan.validate()
    base = _inspect(BASE)
    image = _inspect(plan.tag)
    if not qualify_gate_image(plan, base, image):
        raise _deny()
    ident = image['Id']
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
    ]
    version = subprocess.check_output([*args, 'nft', ident, '--version'], timeout=20, text=True)
    package = subprocess.check_output([*args, 'apk', ident, 'list', '--installed', 'nftables'], timeout=20, text=True)
    inventory = subprocess.check_output([*args, 'apk', ident, 'list', '--installed'], timeout=20)
    if not version.startswith('nftables v' + NFT_VERSION.split('-')[0]) or not any(
        line.split()[:2] == ['nftables-' + NFT_VERSION, 'x86_64'] for line in package.splitlines()
    ):
        raise _deny()
    return GateArtifact(plan.source, ident, hashlib.sha256(b'\n'.join(sorted(inventory.splitlines()))).hexdigest())


def prepare_exact_gate_candidate(plan: GateArtifactPlan, checkout: Path) -> GateArtifact:
    plan.validate()

    def git(*args: str) -> bytes:
        return subprocess.check_output(['git', '-C', str(checkout), *args], timeout=15)

    def current():
        return git('rev-parse', 'HEAD').decode().strip() == plan.source and not git(
            'status', '--porcelain', '--untracked-files=all'
        )

    relative = '.devcontainer/Dockerfile.result-network-gate'
    if not current():
        raise _deny()
    raw = git('show', plan.source + ':' + relative)
    if (checkout / relative).read_bytes() != raw:
        raise _deny()
    prepared = prepare_gate_candidate(plan, raw)
    if not current():
        raise _deny()
    return prepared


def read_exact_gate_candidate(plan: GateArtifactPlan, checkout: Path) -> GateArtifact:
    plan.validate()

    def git(*args: str) -> bytes:
        return subprocess.check_output(['git', '-C', str(checkout), *args], timeout=15)

    def current():
        return (
            git('rev-parse', 'HEAD').decode().strip() == plan.source
            and not git('status', '--porcelain', '--untracked-files=all')
            and (checkout / '.devcontainer/Dockerfile.result-network-gate').read_bytes()
            == git('show', plan.source + ':.devcontainer/Dockerfile.result-network-gate')
        )

    if not current():
        raise _deny()
    artifact = qualify_existing_gate_candidate(plan)
    if not current():
        raise _deny()
    return artifact
