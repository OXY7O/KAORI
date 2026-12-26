"""Disposable native Compose projection smoke for #6460.

Use an exact local tool image, published worker digest and public source object.
Only synthetic project volumes and containers are created. No live authority,
credential, provider access, review enablement or execution is performed.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import secrets
import subprocess
import sys
import tempfile

QA = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(QA))
from scripts.devcontainer import portable_docker as transport  # noqa: E402
from scripts.devcontainer.portable_worker_refresh import inspect_running  # noqa: E402


def docker(*args: str) -> str:
    return subprocess.check_output(['docker', *args], text=True, stderr=subprocess.PIPE).strip()


def git(root: pathlib.Path, *args: str) -> str:
    return subprocess.check_output(['git', '-C', str(root), *args], text=True, stderr=subprocess.PIPE).strip()


def main(source: pathlib.Path, tool: str, worker: str) -> None:
    project = 'kaori-dev-fresh-vscode-' + secrets.token_hex(8)
    assert git(source, 'rev-parse', 'HEAD') == transport._REMOTE_REVIEW_REVISION
    assert git(source, 'remote', 'get-url', 'origin') == 'https://github.com/OXY7O/kaori-operations.git'
    assert not git(source, 'status', '--porcelain', '--untracked-files=all')
    with tempfile.TemporaryDirectory(prefix='kaori-real-canonical-attach-') as td:
        temp = pathlib.Path(td)
        temp.chmod(0o755)
        # Rebuild a clean nonsecret checkout from the pinned public Git object,
        # rather than copying the caller's Git config/hooks or working files.
        seed = temp / 'source'
        seed.mkdir()
        git(seed, 'init', '-q')
        git(seed, 'fetch', '--depth=1', source.as_uri(), transport._REMOTE_REVIEW_REVISION)
        git(seed, 'checkout', '-q', '--detach', 'FETCH_HEAD')
        git(seed, 'remote', 'add', 'origin', 'https://github.com/OXY7O/kaori-operations.git')
        transport.PARENT = temp
        state = temp / project
        state.mkdir(mode=0o700)
        assert not transport.worker_review_attachment_available(project)
        fragment = transport.worker_review_attachment_fragment(project)
        names = {key: value['name'] for key, value in fragment['volumes'].items()}
        authority = names['kaori_worker_authority']
        remote_source = names['kaori_remote_review_source']
        made = []
        path = state / 'compose.json'

        def compose(*args: str) -> str:
            return docker('compose', '-p', project, '-f', str(path), *args)

        started = False
        try:
            for name, labels in (
                (
                    authority,
                    {
                        'org.kaori.automation-worker-authority.project': project,
                        'org.kaori.automation-worker-authority.purpose': 'independent-review',
                    },
                ),
                (
                    remote_source,
                    {
                        'org.kaori.remote-review-source.project': project,
                        'org.kaori.remote-review-source.revision': transport._REMOTE_REVIEW_REVISION,
                    },
                ),
            ):
                assert name not in docker('volume', 'ls', '--format', '{{.Name}}').splitlines()
                options = [x for key, value in labels.items() for x in ('--label', key + '=' + value)]
                docker('volume', 'create', *options, name)
                made.append(name)
            docker(
                'run',
                '--rm',
                '--network',
                'none',
                '--read-only',
                '--user',
                '0:0',
                '--mount',
                f'type=bind,src={seed},dst=/seed,readonly',
                '--mount',
                f'type=volume,src={remote_source},dst=/out,volume-nocopy',
                '--entrypoint',
                'sh',
                tool,
                '-ec',
                'cp -a /seed/. /out/; chown -R 1000:1000 /out; chmod 755 /out',
            )
            # A volume and labels are not authority or opt-in.
            assert not transport.worker_review_attachment_available(project)
            marker = state / 'worker-review-attachment.json'
            marker.write_text(
                json.dumps(
                    {
                        'schema': 'kaori.worker_review_attachment.v1',
                        'project': project,
                        'source_sha': transport._REMOTE_REVIEW_REVISION,
                    }
                )
            )
            marker.chmod(0o600)
            assert transport.worker_review_attachment_available(project)
            services = {}
            for service, image in (('workspace', tool), ('automation-worker', worker)):
                services[service] = {
                    'image': image,
                    'pull_policy': 'never',
                    'user': '1000:1000',
                    'read_only': True,
                    'network_mode': 'none',
                    'cap_drop': ['ALL'],
                    'security_opt': ['no-new-privileges:true'],
                    'entrypoint': ['sleep'],
                    'command': ['150'],
                    **fragment['services'][service],
                }
            model = {'name': project, 'services': services, 'volumes': fragment['volumes']}
            path.write_text(json.dumps(model))
            compose('config', '--quiet')
            started = True
            compose('up', '-d', '--no-build')
            for service in services:
                row = json.loads(docker('inspect', compose('ps', '-q', service)))
                observed = inspect_running(row, project=project, service=service)
                assert observed.worker_authority_mounted
                assert observed.remote_source_mounted == (service == 'automation-worker')
                print(service + ': actual attachment PASS', flush=True)
            print(
                compose(
                    'exec',
                    '-T',
                    'automation-worker',
                    'python',
                    '-c',
                    'from app.infrastructure_automation.remote_preflight_source import review_remote_source_candidate;'
                    " import os; p=os.environ['KAORI_LOCAL_REMOTE_REVIEW_SOURCE'];"
                    ' assert os.statvfs(p).f_flag & os.ST_RDONLY; r=review_remote_source_candidate(p);'
                    ' assert not r.execution_authorized;'
                    " assert os.getenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW')=='0'"
                    " and os.getenv('AUTOMATION_EXECUTION_ENABLED')=='false';"
                    " print('NAMED_SOURCE_VOLUME='+r.revision+'; REVIEW_AND_EXECUTION_DISABLED')",
                ),
                flush=True,
            )
            marker.unlink()
            assert not transport.worker_review_attachment_available(project)
            print('CANONICAL_PROJECTION_NATIVE_QA=PASS; no actual authority', flush=True)
        finally:
            if started:
                compose('down', '--timeout', '1')
            for name in made:
                docker('volume', 'rm', name)
            print('FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=pathlib.Path)
    parser.add_argument('--tool-image', required=True)
    parser.add_argument('--worker-ref', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', args.tool_image) or not re.fullmatch(
        r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}', args.worker_ref
    ):
        parser.error('Exact locally cached tool and immutable worker identities required.')
    main(args.source.resolve(strict=True), args.tool_image, args.worker_ref)
