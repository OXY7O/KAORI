"""Portable operator stages previously provisioned public roots and pinned source.

No native root/recovery, private material in writer, signing, source review
enablement, actor appointment, workload refresh, or host access. Both
existing lifecycle locks and explicit deployment scope are required.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from scripts.devcontainer.portable_docker import (
    _REMOTE_REVIEW_REVISION,
    AUTOMATION_WORKER_REFERENCE,
    PARENT,
    PROJECT,
    ROOT,
    require_cached_automation_worker,
    worker_review_attachment_available,
    worker_review_attachment_fragment,
)
from scripts.devcontainer.portable_worker_custody_setup import (
    RELATIVE,
    _binding,
    _docker,
    _exclusive_file,
    _git,
    _job,
    _mount,
    _read_private,
    require,
)

INPUT = '/run/kaori/worker-attachment-input'
AUTHORITY = '/run/kaori/automation-worker-authority'
SOURCE = '/run/kaori/remote-preflight-source'


def native_command(*, project: str, cluster: str, source: str, image: str, checkout: str, action: str) -> list[str]:
    _binding(project, cluster, source, image)
    require(action in ('review', 'measurement', 'install-roots', 'readback'), 'Unqualified attachment operation')
    native = action in ('review', 'measurement')
    args = _job(project, checkout, network=project + '_default' if native else 'none')
    for name in ('intake.json', 'output/public-pins.json'):
        args += ['--mount', _mount(project, RELATIVE + '/' + name, INPUT + '/' + Path(name).name)]
    if native:
        args += [
            '--mount',
            _mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
            '--mount',
            _mount(
                project,
                RELATIVE + '/identities/' + action + '.pem',
                '/run/kaori/worker-authority-custody/' + action + '.pem',
            ),
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        ]
    else:
        if action == 'install-roots':
            args[args.index('--user') + 1] = '0:0'
            args += ['--cap-add', 'DAC_OVERRIDE']
        args += [
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target={AUTHORITY},volume-nocopy'
            + (',readonly' if action == 'readback' else ''),
        ]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_attachment_install',
        action,
        project,
        cluster,
        source,
        image,
    ]


def source_clone_command(*, project: str, worker: str) -> list[str]:
    require(
        PROJECT.fullmatch(project) is not None and AUTOMATION_WORKER_REFERENCE.fullmatch(worker) is not None,
        'Exact source volume and immutable worker image required',
    )
    # No native provider network, app environment, private volume, Git credential
    # helpers, or socket. Fetch only the exact SHA from its canonical public origin.
    return [
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'bridge',
        '--user',
        '1000:1000',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--log-driver',
        'none',
        '--tmpfs',
        '/tmp:rw,nosuid,nodev,size=64m',
        '-e',
        'HOME=/tmp',
        '-e',
        'GIT_TERMINAL_PROMPT=0',
        '-e',
        'GIT_CONFIG_NOSYSTEM=1',
        '--mount',
        f'type=volume,source={project}-remote-review-source,target={SOURCE},volume-nocopy',
        '--entrypoint',
        'sh',
        worker,
        '-ec',
        f'test -z "$(ls -A {SOURCE})"; git -C {SOURCE} init -q; '
        f'git -C {SOURCE} remote add origin https://github.com/OXY7O/kaori-operations.git; '
        f'git -C {SOURCE} fetch --depth=1 origin {_REMOTE_REVIEW_REVISION}; '
        f'git -C {SOURCE} checkout -q --detach FETCH_HEAD; '
        f'test "$(git -C {SOURCE} rev-parse HEAD)" = {_REMOTE_REVIEW_REVISION}; '
        f'test -z "$(git -C {SOURCE} status --porcelain --untracked-files=all)"',
    ]


def source_readback_command(*, project: str, worker: str) -> list[str]:
    require(
        PROJECT.fullmatch(project) is not None and AUTOMATION_WORKER_REFERENCE.fullmatch(worker) is not None,
        'Exact source readback required',
    )
    return [
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--user',
        '1000:1000',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--log-driver',
        'none',
        '--tmpfs',
        '/tmp:rw,nosuid,nodev,size=64m',
        '-e',
        'HOME=/tmp',
        '--mount',
        f'type=volume,source={project}-remote-review-source,target={SOURCE},volume-nocopy,readonly',
        '--entrypoint',
        'python',
        worker,
        '-B',
        '-c',
        'import os; from app.infrastructure_automation.remote_preflight_source import review_remote_source_candidate;'
        f' p="{SOURCE}"; assert os.statvfs(p).f_flag & os.ST_RDONLY; r=review_remote_source_candidate(p);'
        f' assert r.revision=="{_REMOTE_REVIEW_REVISION}" and not r.execution_authorized; print("WORKER_SOURCE_RO_READBACK=PASS")',
    ]


def _run(args: list[str], *, timeout: int = 90) -> str:
    result = subprocess.run(['docker', *args], capture_output=True, text=True, check=False, timeout=timeout)
    require(result.returncode == 0, 'Scoped public attachment operation refused')
    return result.stdout.strip()


def main(project: str) -> None:
    require(
        PROJECT.fullmatch(project) is not None and os.environ.get('KAORI_PORTABLE_PROJECT') == project,
        'Bound portable deployment operator required',
    )
    require(
        all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)) and os.geteuid() == 1000,
        'Private operator terminal required',
    )
    state = PARENT / project
    for descriptor, lock in ((8, PARENT / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        require(os.readlink(f'/proc/self/fd/{descriptor}') == str(lock), 'Existing lifecycle locks required')
    require(state.resolve(strict=True) == state, 'Canonical portable state required')
    head = _git('rev-parse', 'HEAD')
    require(not _git('status', '--porcelain', '--untracked-files=all'), 'Clean exact source required')
    folder = state / RELATIVE
    raw = _read_private(folder / 'intake.json', 16384)
    receipt = _read_private(folder / 'output/public-pins.json', 16384)
    i = json.loads(raw)
    h = json.loads(receipt)
    require(
        i['project'] == project and h['project'] == project and h['intake_sha256'] == hashlib.sha256(raw).hexdigest(),
        'Completed custody handoff differs',
    )
    cluster = _read_private(state / 'cluster-id', 128).decode('ascii').strip()
    source = i['source']
    image = i['image']
    _binding(project, cluster, source, image)
    require(i['cluster'] == cluster and h['cluster'] == cluster, 'Custody native cluster differs')
    subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', source, head], check=True, timeout=15)
    cid = _docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        'label=com.docker.compose.project=' + project,
        '--filter',
        'label=com.docker.compose.service=workspace',
    )
    require(
        re.fullmatch(r'[a-f0-9]{64}', cid) is not None
        and _docker('inspect', '--type', 'container', '--format', '{{.Image}}', cid) == image,
        'Existing exact workspace differs',
    )
    require(
        _docker(
            'network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', project + '_default'
        )
        == project,
        'Provider network differs',
    )
    worker = _git('show', 'HEAD:.devcontainer/automation-worker-image')
    require_cached_automation_worker(worker)
    checkout = os.environ['KAORI_PORTABLE_SOURCE']
    marker = state / 'worker-review-attachment.json'
    require(not os.path.lexists(marker), 'Existing attachment marker; no automatic retry')
    fragment = worker_review_attachment_fragment(project)
    volumes = fragment['volumes']
    names = [value['name'] for value in volumes.values()]
    observed = _docker('volume', 'ls', '--format', '{{.Name}}').splitlines()
    require(not any(name in observed for name in names), 'Existing or partial attachment volumes; preserve target')
    print(
        'Stage only verified public authority roots and exact public source. Both review and execution stay disabled; no service restart.',
        flush=True,
    )
    require(
        input('Type STAGE WORKER ATTACHMENT to confirm the exact Development project: ') == 'STAGE WORKER ATTACHMENT',
        'Operator declined attachment preparation',
    )

    def current() -> None:
        require(
            _git('rev-parse', 'HEAD') == head
            and not _git('status', '--porcelain', '--untracked-files=all')
            and _read_private(folder / 'intake.json', 16384) == raw
            and _read_private(folder / 'output/public-pins.json', 16384) == receipt,
            'Current deployment source or custody handoff changed',
        )

    for purpose in ('review', 'measurement'):
        current()
        out = _run(
            native_command(
                project=project, cluster=cluster, source=source, image=image, checkout=checkout, action=purpose
            )
        )
        require(out == 'WORKER_CUSTODY_METADATA_' + purpose.upper() + '=PASS', 'Native custody metadata not qualified')
        print(out, flush=True)
    current()
    for name, labels in (
        (
            project + '-automation-worker-authority',
            {
                'org.kaori.automation-worker-authority.project': project,
                'org.kaori.automation-worker-authority.purpose': 'independent-review',
            },
        ),
        (
            project + '-remote-review-source',
            {
                'org.kaori.remote-review-source.project': project,
                'org.kaori.remote-review-source.revision': _REMOTE_REVIEW_REVISION,
            },
        ),
    ):
        args = [v for k, val in labels.items() for v in ('--label', k + '=' + val)]
        require(
            name not in _docker('volume', 'ls', '--format', '{{.Name}}').splitlines(), 'Volume appeared before create'
        )
        require(_docker('volume', 'create', *args, name) == name, 'Named volume create not confirmed')
    current()
    require(
        _run(
            native_command(
                project=project, cluster=cluster, source=source, image=image, checkout=checkout, action='install-roots'
            )
        )
        == 'WORKER_PUBLIC_ROOTS_INSTALL=PASS; no runtime authority',
        'Root install not confirmed',
    )
    _run(
        [
            'run',
            '--rm',
            '--network',
            'none',
            '--read-only',
            '--user',
            '0:0',
            '--cap-drop',
            'ALL',
            '--cap-add',
            'CHOWN',
            '--mount',
            f'type=volume,source={project}-remote-review-source,target={SOURCE},volume-nocopy',
            '--entrypoint',
            'sh',
            image,
            '-ec',
            f'test -z "$(ls -A {SOURCE})"; chmod 755 {SOURCE}; chown 1000:1000 {SOURCE}',
        ]
    )
    _run(source_clone_command(project=project, worker=worker), timeout=180)
    require(
        _run(source_readback_command(project=project, worker=worker)) == 'WORKER_SOURCE_RO_READBACK=PASS',
        'Pinned source readback refused',
    )
    require(
        _run(
            native_command(
                project=project, cluster=cluster, source=source, image=image, checkout=checkout, action='readback'
            )
        )
        == 'WORKER_PUBLIC_ROOTS_RO_READBACK=PASS',
        'Public roots readback refused',
    )
    current()
    _exclusive_file(
        marker,
        json.dumps(
            {'schema': 'kaori.worker_review_attachment.v1', 'project': project, 'source_sha': _REMOTE_REVIEW_REVISION},
            sort_keys=True,
            separators=(',', ':'),
        ).encode('ascii'),
    )
    require(worker_review_attachment_available(project), 'Canonical attachment projection not qualified')
    print('WORKER_ATTACHMENT_STAGE=PASS; roots and source verified; no restart or runtime authority.', flush=True)


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 2, 'Exact project required')
        main(sys.argv[1])
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: worker attachment staging incomplete. Preserve target; no automatic retry.') from None
