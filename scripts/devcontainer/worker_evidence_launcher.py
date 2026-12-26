"""Protected qualification launcher: no role key co-mounted with Docker or DB."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from datetime import datetime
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
        and role
        in ('observer', 'provenance', 'verify', 'measurement-observer', 'measurement-provenance', 'measurement-verify'),
        'Exact qualification job scope required',
    )
    identity = role.removeprefix('measurement-')
    require((identity == 'provenance') == (tools is not None), 'Only provenance verifier receives public tools')
    args = _job(project, checkout, network='bridge' if identity == 'provenance' else 'none')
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
    if identity != 'verify':
        args += [
            '--mount',
            _mount(project, _REG + '/' + identity + '/identity.pem', '/run/kaori/principal-role/identity.pem'),
        ]
    if role == 'measurement-verify':
        args += [
            '--mount',
            f'type=volume,source={project}-remote-review-source,target=/run/kaori/remote-preflight-source,volume-nocopy,readonly',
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


def main(project: str, connection_id: int, *, measurement: bool = False) -> None:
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
    limit = 2 * _MAX_PUBLIC_INPUT if measurement else _MAX_PUBLIC_INPUT
    public = sys.stdin.buffer.read(limit + 1)
    require(0 < len(public) <= limit, 'Bounded public bundles required')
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
            tools=tools if role.endswith('provenance') else None,
        )
        result = subprocess.run(
            ['docker', *args],
            input=body,
            capture_output=True,
            timeout=240 if role.endswith('provenance') else 25,
            check=False,
        )
        require(
            result.returncode == 0 and 0 < len(result.stdout) <= _MAX, 'Isolated ' + role + ' qualification refused'
        )
        return result.stdout

    if measurement:
        from scripts.devcontainer.worker_authority_ledger_launcher import collect_current_ledger

        # Fail closed before any producer operation, no role or native custody signature.
        sealed = collect_current_ledger(project, connection_id)
        if sealed['state'] != 'current':
            print('CURRENT_MEASUREMENT_INPUTS=NOT_QUALIFIED; current request/ack required', flush=True)
            return
        wire = sealed['wire']
        ledger_nonce = sealed['nonce']
        ledger = json.loads(bytes.fromhex(wire))
        ee_release = obs.selected_ee_release()
        require(
            ledger['intent']['ee_digest'] == ee_release.manifest_digest and ee_release != release,
            'Exact accepted selected EE required',
        )
        bundles = json.loads(public)
        worker_nonce, ee_nonce, observer_nonce = (secrets.token_hex(32) for _ in range(3))
        common = {'wire': wire, 'ledger_nonce': ledger_nonce, 'worker_nonce': worker_nonce, 'ee_nonce': ee_nonce}

        def encoded(value):
            return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii')

        registry = json.loads(run('measurement-provenance', worker_nonce, encoded({**common, **bundles})))
        current()
        remote = json.loads(bytes.fromhex(registry['ee']))['value']
        ee = obs.VerifiedRegistryWorker(
            ee_release,
            remote['evidence_ref'],
            datetime.fromisoformat(remote['verified_at']),
            datetime.fromisoformat(remote['expires_at']),
        )
        scope = {
            'selected_digest': ledger['intent']['ee_digest'],
            'request_fingerprint': ledger['request']['request_fingerprint'],
            'acknowledgement_fingerprint': ledger['acknowledgement']['acknowledgement_fingerprint'],
            'acknowledged_at': datetime.fromisoformat(ledger['acknowledgement']['acknowledged_at']),
            'expires_at': datetime.fromisoformat(ledger['expires_at']),
        }
        capture = obs.capture_paired_observer(project, release, ee, scope=scope)
        pair = run(
            'measurement-observer', observer_nonce, encoded({**common, 'registry': registry, 'capture': capture})
        )
        # Fresh independent ledger read must have identical content, ignoring
        # only the prior challenge nonce. Never substitute a newer request.
        fresh = collect_current_ledger(project, connection_id)
        require(fresh['state'] == 'current', 'Current request/ack no longer qualified')
        renewed = json.loads(bytes.fromhex(fresh['wire']))
        require(
            {k: v for k, v in renewed.items() if k != 'nonce'} == {k: v for k, v in ledger.items() if k != 'nonce'},
            'Current request/ack changed',
        )
        source_volume = project + '-remote-review-source'
        require(
            _docker('volume', 'inspect', '--format', '{{.Name}}', source_volume) == source_volume,
            'Existing exact remote source volume required',
        )
        result = run(
            'measurement-verify', observer_nonce, encoded({**common, 'registry': registry, 'observer': pair.hex()})
        )
        require(
            result.strip() == b'CURRENT_MEASUREMENT_INPUTS=PASS; unsigned only; no runtime or execution authority',
            'Current measurement comparison refused',
        )
        current()
        print(result.decode('ascii').strip(), flush=True)
        return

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
        if (
            len(sys.argv) not in (3, 4)
            or (len(sys.argv) == 4 and sys.argv[3] != 'measurement')
            or re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is None
        ):
            raise ValueError()
        main(sys.argv[1], int(sys.argv[2]), measurement=len(sys.argv) == 4)
    except Exception:
        raise SystemExit('Independent producer qualification refused; preserve target.') from None
