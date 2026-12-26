"""Private one-time local deployment principal appointment under existing locks."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys

from scripts.devcontainer.portable_docker import PARENT, PROJECT, ROOT
from scripts.devcontainer.portable_worker_attachment_setup import _run, native_command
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

REGISTRATION = 'worker-deployment-principals'
OUTPUT = '/run/kaori/' + REGISTRATION
INPUT = '/run/kaori/worker-attachment-input'


def principal_job(
    *, project: str, cluster: str, source: str, native_source: str, image: str, connection_id: int, checkout: str
) -> list[str]:
    _binding(project, cluster, source, image)
    _binding(project, cluster, native_source, image)
    require(type(connection_id) is int and 0 < connection_id <= 999999999, 'Exact registered connection required')
    args = _job(project, checkout, network='none')
    for name in ('intake.json', 'output/public-pins.json'):
        args += ['--mount', _mount(project, RELATIVE + '/' + name, INPUT + '/' + name.rsplit('/', 1)[-1])]
    args += [
        '--mount',
        _mount(project, REGISTRATION, OUTPUT, read_only=False),
        '-e',
        'KAORI_PRINCIPAL_CONNECTION=' + str(connection_id),
    ]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_principal_install',
        project,
        cluster,
        source,
        native_source,
        image,
    ]


def main(project: str, connection_id: int) -> None:
    require(
        PROJECT.fullmatch(project) is not None
        and os.environ.get('KAORI_PORTABLE_PROJECT') == project
        and all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr))
        and os.geteuid() == 1000,
        'Bound private deployment operator required',
    )
    require(type(connection_id) is int and 0 < connection_id <= 999999999, 'Exact registered connection required')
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
        'Existing verified native recovery receipt required',
    )
    raw = _read_private(state / RELATIVE / 'intake.json', 16384)
    handoff = _read_private(state / RELATIVE / 'output/public-pins.json', 16384)
    i, h = json.loads(raw), json.loads(handoff)
    require(
        i['project'] == h['project'] == project
        and i['cluster'] == h['cluster'] == cluster
        and h['intake_sha256'] == hashlib.sha256(raw).hexdigest(),
        'Exact native custody handoff required',
    )
    native_source, image = i['source'], i['image']
    _binding(project, cluster, head, image)
    _binding(project, cluster, native_source, image)
    for base in (installed, native_source):
        subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', base, head], check=True, timeout=15)
    workspace = _docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        'label=com.docker.compose.project=' + project,
        '--filter',
        'label=com.docker.compose.service=workspace',
    )
    require(
        re.fullmatch(r'[a-f0-9]{64}', workspace) is not None
        and _docker('inspect', '--type', 'container', '--format', '{{.Image}}', workspace) == image,
        'Exact running workspace required',
    )
    require(
        _docker(
            'network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', project + '_default'
        )
        == project,
        'Existing provider network required',
    )
    require((state / 'worker-review-attachment.json').is_file(), 'Existing public authority attachment required')
    folder = state / REGISTRATION
    require(not os.path.lexists(folder), 'Existing or partial principal appointment; no automatic retry')
    phrase = f'APPOINT WORKER PRINCIPALS {project} {connection_id}'
    print(
        'One-time protected reviewer, observer and registry-verifier identities only; reuse existing native custody. No grant, signing, restart, SSH or execution.',
        flush=True,
    )
    require(input('Type ' + phrase + ' to confirm: ') == phrase, 'Operator declined principal appointment')
    checkout = os.environ['KAORI_PORTABLE_SOURCE']

    def current() -> None:
        require(
            _git('rev-parse', 'HEAD') == head
            and not _git('status', '--porcelain', '--untracked-files=all')
            and _read_private(state / RELATIVE / 'intake.json', 16384) == raw
            and _read_private(state / RELATIVE / 'output/public-pins.json', 16384) == handoff,
            'Source or custody changed',
        )

    for purpose in ('review', 'measurement'):
        current()
        result = _run(
            native_command(
                project=project, cluster=cluster, source=native_source, image=image, checkout=checkout, action=purpose
            )
        )
        require(
            result == 'WORKER_CUSTODY_METADATA_' + purpose.upper() + '=PASS', 'Existing custody metadata unqualified'
        )
    current()
    folder.mkdir(mode=0o700, exist_ok=False)
    result = _run(
        principal_job(
            project=project,
            cluster=cluster,
            source=head,
            native_source=native_source,
            image=image,
            connection_id=connection_id,
            checkout=checkout,
        )
    )
    require(
        re.fullmatch(
            r'WORKER_PRINCIPAL_APPOINTMENT=PASS; fingerprint=[a-f0-9]{64}; no runtime or execution authority', result
        )
        is not None,
        'Appointment result unavailable',
    )
    current()
    require((folder / 'registration' / 'appointment.json').is_file(), 'Protected appointment missing')
    print(result, flush=True)


if __name__ == '__main__':
    try:
        if len(sys.argv) != 3 or re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is None:
            raise ValueError()
        main(sys.argv[1], int(sys.argv[2]))
    except Exception:
        raise SystemExit(
            'Principal appointment refused; preserve target and partial state. No automatic retry.'
        ) from None
