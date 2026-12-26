"""Protected qualification launcher: no role key co-mounted with Docker or DB."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from typing import TypedDict

from scripts.devcontainer import worker_authority_observation as obs
from scripts.devcontainer.portable_docker import PARENT, PROJECT, ROOT, source_path
from scripts.devcontainer.portable_worker_custody_setup import (
    RELATIVE,
    _binding,
    _docker,
    _git,
    _job,
    _mount,
    _read_private,
    require,
)

_REG = 'worker-deployment-principals'
_TOOLS = '/run/kaori/evidence-tools'
_MAX = 2 * 1024 * 1024
_MAX_PUBLIC_INPUT = 32 * 1024 * 1024 + 4096


class ProducerJobScope(TypedDict):
    project: str
    cluster: str
    source: str
    image: str
    checkout: str
    connection_id: int
    nonce: str


def producer_job(
    *,
    project: str,
    cluster: str,
    source: str,
    image: str,
    checkout: str,
    connection_id: int,
    nonce: str,
    role: str,
    tools: str | None,
) -> list[str]:
    _binding(project, cluster, source, image)
    require(
        type(connection_id) is int
        and 0 < connection_id <= 999999999
        and re.fullmatch(r'[a-f0-9]{64}', nonce) is not None
        and role in ('observer', 'provenance', 'verify'),
        'Exact qualification job scope required',
    )
    require((role == 'provenance') == (tools is not None), 'Only provenance verifier receives public tools')
    args = _job(project, checkout, network='bridge' if role == 'provenance' else 'none')
    args += ['--interactive', '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m']
    for n in ('intake.json', 'output/public-pins.json'):
        args += [
            '--mount',
            _mount(project, RELATIVE + '/' + n, '/run/kaori/worker-attachment-input/' + n.rsplit('/', 1)[-1]),
        ]
    args += ['--mount', _mount(project, _REG + '/registration', '/run/kaori/worker-deployment-principals')]
    for file in ('automation-worker-release.json', 'automation-worker-image'):
        args += [
            '--mount',
            f'type=bind,source={source_path(checkout, ".devcontainer/" + file)},target=/workspace/kaori/.devcontainer/{file},readonly',
        ]
    if role != 'verify':
        args += [
            '--mount',
            _mount(project, _REG + '/' + role + '/identity.pem', '/run/kaori/principal-role/identity.pem'),
        ]
    if tools is not None:
        require(tools.startswith('/') and ',' not in tools and '\n' not in tools, 'Exact public tools mount required')
        args += ['--mount', f'type=bind,source={tools},target={_TOOLS},readonly']
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_evidence_producer',
        role,
        project,
        str(connection_id),
        nonce,
    ]


def main(project: str, connection_id: int) -> None:
    require(
        PROJECT.fullmatch(project) is not None
        and os.environ.get('KAORI_PORTABLE_PROJECT') == project
        and os.geteuid() == 1000
        and not sys.stdin.isatty(),
        'Bound private qualification operator required',
    )
    state = PARENT / project
    for fd, lock in ((8, PARENT / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        require(os.readlink(f'/proc/self/fd/{fd}') == str(lock), 'Existing lifecycle locks required')
    require(state.resolve(strict=True) == state, 'Canonical portable state required')
    head = _git('rev-parse', 'HEAD')
    require(not _git('status', '--porcelain', '--untracked-files=all'), 'Clean exact source required')
    installed = _read_private(state / 'installed-source', 128).decode('ascii').strip()
    cluster = _read_private(state / 'cluster-id', 128).decode('ascii').strip()
    require(
        _read_private(state / 'native-local-recovery-verified', 128) == f'{installed} {cluster}\n'.encode('ascii'),
        'Existing native receipt required',
    )
    raw = _read_private(state / RELATIVE / 'intake.json', 16384)
    handoff = _read_private(state / RELATIVE / 'output/public-pins.json', 16384)
    registered = _read_private(state / _REG / 'registration/appointment.json', 4096)
    i, h, p = json.loads(raw), json.loads(handoff), json.loads(registered)
    require(
        i['project'] == h['project'] == p['project'] == project
        and i['cluster'] == h['cluster'] == p['cluster'] == cluster
        and p['connection_id'] == connection_id
        and h['intake_sha256'] == hashlib.sha256(raw).hexdigest(),
        'Exact registered project and connection required',
    )
    image = i['image']
    _binding(project, cluster, head, image)
    for base in (installed, i['source'], p['source_revision']):
        require(re.fullmatch(r'[a-f0-9]{40}', base) is not None, 'Exact source required')
        subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', base, head], check=True, timeout=15)

    def workspace_id():
        return _docker(
            'ps',
            '--no-trunc',
            '-q',
            '--filter',
            'label=com.docker.compose.project=' + project,
            '--filter',
            'label=com.docker.compose.service=workspace',
        )

    workspace = workspace_id()
    require(
        re.fullmatch(r'[a-f0-9]{64}', workspace) is not None
        and _docker('inspect', '--type', 'container', '--format', '{{.Image}}', workspace) == image,
        'Existing exact workspace required',
    )
    name = 'kaori-portable-operator-' + project.rsplit('-', 1)[-1]
    mounts = json.loads(_docker('inspect', '--type', 'container', '--format', '{{json .Mounts}}', name))
    selected = [m for m in mounts if m.get('Destination') == _TOOLS]
    require(
        len(selected) == 1 and selected[0].get('Type') == 'bind' and selected[0].get('RW') is False,
        'Exact public tools mount required',
    )
    tools = selected[0]['Source']
    public = sys.stdin.buffer.read(_MAX_PUBLIC_INPUT + 1)
    require(0 < len(public) <= _MAX_PUBLIC_INPUT, 'Bounded public bundles required')
    release = obs.read_worker_release(ROOT)

    def current():
        require(
            _git('rev-parse', 'HEAD') == head
            and not _git('status', '--porcelain', '--untracked-files=all')
            and workspace_id() == workspace
            and obs.read_worker_release(ROOT) == release
            and _read_private(state / RELATIVE / 'intake.json', 16384) == raw
            and _read_private(state / RELATIVE / 'output/public-pins.json', 16384) == handoff
            and _read_private(state / _REG / 'registration/appointment.json', 4096) == registered,
            'Current exact deployment changed',
        )

    def run(role, nonce, body):
        current()
        args = producer_job(
            project=project,
            cluster=cluster,
            source=head,
            image=image,
            checkout=os.environ['KAORI_PORTABLE_SOURCE'],
            connection_id=connection_id,
            nonce=nonce,
            role=role,
            tools=tools if role == 'provenance' else None,
        )
        result = subprocess.run(
            ['docker', *args], input=body, capture_output=True, timeout=240 if role == 'provenance' else 25, check=False
        )
        require(
            result.returncode == 0 and 0 < len(result.stdout) <= _MAX, 'Isolated ' + role + ' qualification refused'
        )
        return result.stdout

    # Independent remote verification can take time. Capture the live local
    # observation only afterwards so both challenge proofs remain fresh.
    registry_nonce, observer_nonce = secrets.token_hex(32), secrets.token_hex(32)
    registry = run('provenance', registry_nonce, public)
    current()
    capture = obs.capture_observer(project, release)
    observation = run(
        'observer', observer_nonce, json.dumps(capture, separators=(',', ':'), sort_keys=True).encode('ascii')
    )
    body = json.dumps(
        {'provenance': registry.hex(), 'observer': observation.hex(), 'registry_nonce': registry_nonce},
        separators=(',', ':'),
    ).encode('ascii')
    result = run('verify', observer_nonce, body)
    require(
        result.strip() == b'INDEPENDENT_PRODUCER_QUALIFICATION=PASS; no runtime or execution authority',
        'Independent role verification refused',
    )
    current()
    print(result.decode('ascii').strip(), flush=True)


if __name__ == '__main__':
    try:
        if len(sys.argv) != 3 or re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is None:
            raise ValueError()
        main(sys.argv[1], int(sys.argv[2]))
    except Exception:
        raise SystemExit('Independent producer qualification refused; preserve target.') from None
