"""Install only the exact public combined technical source for local Development.

No custody or credential handling, source fallback, host access, actor change,
worker restart, review request, admission, or execution. The canonical
portable lifecycle holds the existing locks and publishes opt-in only after
isolated exact read-only readback. Unmarked volumes are never repaired in place.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

from scripts.devcontainer.portable_docker import (
    AUTOMATION_WORKER_REFERENCE, PARENT, PROJECT,
    _COMBINED_REVIEW_REVISION as REVISION,
    _COMBINED_REVIEW_SOURCE_MOUNT,
    combined_review_source_available, require_cached_automation_worker,
)
from scripts.devcontainer.portable_worker_custody_setup import (
    _docker, _exclusive_file, _git, _job, require,
)

SOURCE = _COMBINED_REVIEW_SOURCE_MOUNT['target']


def _volume(project: str) -> str:
    require(PROJECT.fullmatch(project) is not None, 'Exact combined source project required')
    return project + '-remote-combined-technical-source'


def _image(image: str) -> None:
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None, 'Exact workspace image required')


def clone_command(project: str, worker: str) -> list[str]:
    name = _volume(project)
    require(AUTOMATION_WORKER_REFERENCE.fullmatch(worker) is not None, 'Exact worker image required')
    return [
        'run', '--rm', '--pull', 'never', '--network', 'bridge',
        '--user', '1000:1000', '--read-only', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges:true', '--log-driver', 'none',
        '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m',
        '-e', 'HOME=/tmp', '-e', 'GIT_TERMINAL_PROMPT=0',
        '-e', 'GIT_CONFIG_NOSYSTEM=1',
        '--mount', f'type=volume,source={name},target={SOURCE},volume-nocopy',
        '--entrypoint', 'sh', worker, '-ec',
        f'test -z "$(ls -A {SOURCE})"; git -C {SOURCE} init -q; '
        f'git -C {SOURCE} remote add origin https://github.com/OXY7O/kaori-operations.git; '
        f'git -C {SOURCE} -c credential.helper= -c protocol.file.allow=never '
        f'fetch --depth=1 origin {REVISION}; '
        f'git -C {SOURCE} -c core.hooksPath=/dev/null checkout -q --detach FETCH_HEAD; '
        f'test "$(git -C {SOURCE} rev-parse HEAD)" = {REVISION}; '
        f'test -z "$(git -C {SOURCE} status --porcelain --untracked-files=all)"',
    ]


def readback_command(project: str, checkout: str, image: str) -> list[str]:
    name = _volume(project)
    _image(image)
    return [
        *_job(project, checkout, network='none'),
        '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m',
        '-e', 'HOME=/tmp', '-e', 'GIT_CONFIG_NOSYSTEM=1',
        '--mount', f'type=volume,source={name},target={SOURCE},volume-nocopy,readonly',
        image, '-B', '-c',
        'from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source; '
        'r=read_combined_review_source(); '
        f'assert r is not None and r.revision == "{REVISION}" and not r.execution_authorized and not r.mutation_authorized; '
        'print("COMBINED_SOURCE_RO_READBACK=PASS")',
    ]


def _run(args: list[str], *, timeout: int = 90) -> str:
    result = subprocess.run(['docker', *args], capture_output=True, text=True, check=False, timeout=timeout)
    require(result.returncode == 0, 'Combined public source operation refused')
    return result.stdout.strip()


def install_public_volume(project, checkout, image, worker, current):
    name = _volume(project)
    _image(image)
    clone = clone_command(project, worker)
    readback = readback_command(project, checkout, image)
    current()
    require(name not in _docker('volume', 'ls', '--format', '{{.Name}}').splitlines(),
            'Existing unmarked combined source volume; preserve target')
    require(_docker('volume', 'create', '--label',
                    f'org.kaori.remote-combined-technical-source.project={project}',
                    '--label', f'org.kaori.remote-combined-technical-source.revision={REVISION}', name) == name,
            'Combined source volume creation refused')
    _run(['run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
          '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'CHOWN',
          '--security-opt', 'no-new-privileges:true', '--log-driver', 'none',
          '--mount', f'type=volume,source={name},target={SOURCE},volume-nocopy',
          '--entrypoint', 'sh', image, '-ec',
          f'test -z "$(ls -A {SOURCE})"; chmod 755 {SOURCE}; chown 1000:1000 {SOURCE}'])
    current()
    _run(clone, timeout=180)
    current()
    require(_run(readback) == 'COMBINED_SOURCE_RO_READBACK=PASS', 'Combined source readback refused')
    current()


def main(project: str) -> None:
    require(PROJECT.fullmatch(project) is not None and os.environ.get('KAORI_PORTABLE_PROJECT') == project,
            'Bound portable deployment operator required')
    require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)) and os.geteuid() == 1000,
            'Private deployment terminal required')
    state = PARENT / project
    for descriptor, lock in ((8, PARENT / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        require(os.readlink(f'/proc/self/fd/{descriptor}') == str(lock), 'Existing lifecycle locks required')
    require(state.resolve(strict=True) == state, 'Canonical portable state required')
    head = _git('rev-parse', 'HEAD')
    require(re.fullmatch(r'[a-f0-9]{40}', head) is not None, 'Exact application source required')
    def current():
        require(_git('rev-parse', 'HEAD') == head and not _git('status', '--porcelain', '--untracked-files=all'),
                'Clean exact source required')
        require(_docker('ps', '--no-trunc', '-q', '--filter', 'label=com.docker.compose.project='+project,
                        '--filter', 'label=com.docker.compose.service=workspace') == cid
                and _docker('inspect', '--type', 'container', '--format', '{{.Image}}', cid) == image,
                'Exact workspace changed')
    cid = _docker('ps', '--no-trunc', '-q', '--filter', 'label=com.docker.compose.project='+project,
                  '--filter', 'label=com.docker.compose.service=workspace')
    require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None, 'Exact existing workspace required')
    image = _docker('inspect', '--type', 'container', '--format', '{{.Image}}', cid)
    _image(image)
    current()
    checkout = os.environ['KAORI_PORTABLE_SOURCE']
    worker = _git('show', 'HEAD:.devcontainer/automation-worker-image')
    require_cached_automation_worker(worker)
    print('Install the exact public combined technical source only. No authority or execution change.', flush=True)
    print(f'Application: {head}; Operations: {REVISION}; Development: {project}', flush=True)
    require(input('Type INSTALL COMBINED SOURCE '+REVISION+' to continue: ') == 'INSTALL COMBINED SOURCE '+REVISION,
            'Deployment confirmation declined')
    current()
    marker = state / 'combined-review-source.json'
    if combined_review_source_available(project):
        require(_run(readback_command(project, checkout, image)) == 'COMBINED_SOURCE_RO_READBACK=PASS',
                'Existing combined source readback refused')
    else:
        install_public_volume(project, checkout, image, worker, current)
        _exclusive_file(marker, json.dumps({'schema': 'kaori.combined_review_source.v1',
                           'project': project, 'source_sha': REVISION}, sort_keys=True,
                           separators=(',', ':')).encode('ascii'))
    require(combined_review_source_available(project), 'Combined source opt-in refused')
    current()
    print('COMBINED_SOURCE_INSTALLATION=PASS; public source only; workspace refresh required.', flush=True)


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 2, 'Exact project required')
        main(sys.argv[1])
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: combined source installation incomplete; preserve target. No automatic retry.') from None
