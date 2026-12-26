"""Protected runtime-authority attachment supervisor; public pins only."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from scripts.devcontainer.portable_worker_custody_setup import (
    RELATIVE,
    RUNTIME_RELATIVE,
    _binding,
    _git,
    _job,
    _mount,
    _read_private,
)
from scripts.devcontainer.portable_worker_custody_setup import require as _require

BASE = Path('/run/kaori/runtime-authority-input')
DEST = '/run/kaori/automation-worker-authority'
ROOTS = {'admission': 'runtime-admission-root.pub', 'transition': 'transition-root.pub'}


def require(ok: bool) -> None:
    _require(ok, 'Runtime authority attachment context refused')


def runtime_job(
    *, project: str, cluster: str, source: str, image: str, checkout: str, action: str, old_source: str
) -> list[str]:
    _binding(project, cluster, source, image)
    _binding(project, cluster, old_source, image)
    require(action in ('admission', 'transition', 'install-roots', 'readback'))
    native = action in ROOTS
    args = _job(project, checkout, network=project + '_default' if native else 'none')
    for name in ('intake.json', 'output/public-pins.json'):
        args += ['--mount', _mount(project, RUNTIME_RELATIVE + '/' + name, str(BASE / name.rsplit('/', 1)[-1]))]
        if not native:
            args += [
                '--mount',
                _mount(project, RELATIVE + '/' + name, '/run/kaori/worker-attachment-input/' + name.rsplit('/', 1)[-1]),
            ]
    if native:
        args += [
            '--mount',
            _mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
            '--mount',
            _mount(
                project,
                RUNTIME_RELATIVE + '/identities/' + action + '.pem',
                '/run/kaori/worker-authority-custody/' + action + '.pem',
            ),
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        ]
    elif action == 'install-roots':
        args[args.index('--user') + 1] = '0:0'
        args += [
            '--cap-add',
            'DAC_OVERRIDE',
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target={DEST},volume-nocopy',
        ]
    else:
        args += [
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target={DEST},volume-nocopy,readonly',
        ]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.runtime_authority_install',
        action,
        project,
        cluster,
        source,
        image,
        old_source,
    ]


def consumer_root_readback_command(identity: str) -> list[str]:
    require(type(identity) is str and re.fullmatch(r'[a-f0-9]{64}', identity) is not None)
    probe = (
        'import json,sys,os; from pathlib import Path; from app.security.authority_files import read_authority_file; '
        'd=Path("/run/kaori/automation-worker-authority"); v=json.loads(sys.stdin.read()); '
        'assert os.statvfs(d).f_flag & os.ST_RDONLY; '
        'assert len(v)==4 and all(read_authority_file(d,n)==p.encode("ascii")+bytes([10]) for n,p in v.items()); print("PASS")'
    )
    return ['docker', 'exec', '-i', '-u', '1000:1000', identity, 'python', '-B', '-c', probe]


def attach_runtime_authority(
    project: str, cluster: str, source: str, image: str, checkout: str, state: Path, *, readback_only: bool = False
) -> None:
    """Called only from already-confirmed private native provisioning supervisor."""
    from scripts.devcontainer import worker_authority_observation as obs
    from scripts.devcontainer.portable_docker import ROOT

    old_raw = _read_private(state / RELATIVE / 'intake.json', 16384)
    old_out = _read_private(state / RELATIVE / 'output/public-pins.json', 16384)
    new_raw = _read_private(state / RUNTIME_RELATIVE / 'intake.json', 16384)
    new_out = _read_private(state / RUNTIME_RELATIVE / 'output/public-pins.json', 16384)
    old = json.loads(old_raw)
    old_source = old['source']
    new = json.loads(new_raw)
    new_source = new['source']
    _binding(project, cluster, new_source, image)
    require(new['project'] == project and new['cluster'] == cluster and new['image'] == image)
    require(readback_only or new_source == source)
    subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', new_source, source], check=True, timeout=15)
    require(old['project'] == project and old['cluster'] == cluster and old['image'] == image)
    subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', old_source, source], check=True, timeout=15)
    old_pins = json.loads(old_out)['pins']
    new_pins = json.loads(new_out)['pins']
    require(len(set(old_pins.values()) | set(new_pins.values())) == 4)
    release = obs.read_worker_release(ROOT)
    observation = obs.observe_local_worker(project, release)
    require(observation is not None)
    assert observation is not None

    def current():
        require(
            _git('rev-parse', 'HEAD') == source
            and not _git('status', '--porcelain', '--untracked-files=all')
            and _read_private(state / RELATIVE / 'intake.json', 16384) == old_raw
            and _read_private(state / RELATIVE / 'output/public-pins.json', 16384) == old_out
            and _read_private(state / RUNTIME_RELATIVE / 'intake.json', 16384) == new_raw
            and _read_private(state / RUNTIME_RELATIVE / 'output/public-pins.json', 16384) == new_out
        )

    for action in ('readback',) if readback_only else ('admission', 'transition', 'install-roots'):
        current()
        job = runtime_job(
            project=project,
            cluster=cluster,
            source=new_source,
            image=image,
            checkout=checkout,
            action=action,
            old_source=old_source,
        )
        result = subprocess.run(['docker', *job], capture_output=True, timeout=45, check=False)
        require(
            result.returncode == 0
            and result.stdout.strip() == ('RUNTIME_AUTHORITY_' + action.upper() + '=PASS').encode('ascii')
        )
        print(result.stdout.decode('ascii').strip(), flush=True)
    # Verify both existing consumers see exactly the four installed public pins.
    for service in ('workspace', 'automation-worker'):
        current()
        identity = observation.consumers[service]['Id']
        rows = {
            'root.pub': old_pins['review'],
            'runtime-root.pub': old_pins['measurement'],
            'runtime-admission-root.pub': new_pins['admission'],
            'transition-root.pub': new_pins['transition'],
        }
        result = subprocess.run(
            consumer_root_readback_command(identity),
            input=json.dumps(rows).encode('ascii'),
            capture_output=True,
            timeout=45,
            check=False,
        )
        # docker exec stdin required; preserve immutable containers.
        _require(
            result.returncode == 0 and result.stdout.strip() == b'PASS',
            'Exact ' + service + ' runtime public readback refused',
        )
        print(service.upper().replace('-', '_') + '_FOUR_EXACT_PUBLIC_PINS=PASS', flush=True)
    current()
    print(
        'RUNTIME_AUTHORITY_ATTACHMENT=PASS; existing keys and consumers unchanged; no signing or runtime authority',
        flush=True,
    )


def observe_runtime_authority(project: str) -> None:
    from scripts.devcontainer.portable_docker import PARENT, PROJECT, ROOT
    from scripts.devcontainer.portable_worker_custody_setup import _docker

    require(
        PROJECT.fullmatch(project) is not None
        and os.environ.get('KAORI_PORTABLE_PROJECT') == project
        and os.geteuid() == 1000
    )
    state = PARENT / project
    for fd, lock in ((8, PARENT / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        require(os.readlink(f'/proc/self/fd/{fd}') == str(lock))
    require(state.resolve(strict=True) == state)
    source = _git('rev-parse', 'HEAD')
    require(not _git('status', '--porcelain', '--untracked-files=all'))
    installed = _read_private(state / 'installed-source', 128).decode('ascii').strip()
    cluster = _read_private(state / 'cluster-id', 128).decode('ascii').strip()
    require(_read_private(state / 'native-local-recovery-verified', 128) == f'{installed} {cluster}\n'.encode('ascii'))
    subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', installed, source], check=True, timeout=15)
    cid = _docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        'label=com.docker.compose.project=' + project,
        '--filter',
        'label=com.docker.compose.service=workspace',
    )
    require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None)
    image = _docker('inspect', '--type', 'container', '--format', '{{.Image}}', cid)
    _binding(project, cluster, source, image)
    attach_runtime_authority(
        project, cluster, source, image, os.environ['KAORI_PORTABLE_SOURCE'], state, readback_only=True
    )


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 2)
        observe_runtime_authority(sys.argv[1])
    except Exception:
        raise SystemExit('Runtime authority readback refused; preserve target, do not re-provision.') from None
