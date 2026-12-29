"""Disposable exact native binding benchmark with synthetic Debug scope/state.

No installed workspace, credential, server, provider, runtime or host mutation.
The intentionally non-operational fixture process only sleeps; no Flask server.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4


def require(value):
    if not value:
        raise ValueError('Synthetic exact binding fixture refused')


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True, timeout=45).strip()


def private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)
    path.chmod(0o600)


def host(image):
    import hashlib

    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image))
    require(os.geteuid() == 1000 and docker('image', 'inspect', '--format', '{{.Id}}', image) == image)
    project = 'kaori-dev-fresh-vscode-' + uuid4().hex[:16]
    network_name = project + '_default'
    label = 'kaori.binding.qa=' + project
    cluster = str(uuid4())
    with tempfile.TemporaryDirectory(prefix='kaori-binding-qa-') as directory:
        root = Path(directory)
        source, parent = root / 'source', root / 'state'
        source.mkdir()
        parent.mkdir()
        state = parent / project
        state.mkdir()
        # Approximate index cardinality of the editable application archive;
        # all files are synthetic, deliberately no code or installed material.
        for group in range(53):
            folder = source / f'files-{group:02d}'
            folder.mkdir()
            for item in range(99):
                (folder / f'fixture-{item:02d}.txt').write_text(f'synthetic-{group}-{item}\n')
        scope = {
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'fixture-only',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'fixture-only',
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
        }
        review = source / '.vscode' / 'automation-review.py'
        review.parent.mkdir()
        review.write_text(
            'def publisher_review_scope(): return '
            + repr(scope)
            + "\nif __name__ == '__main__':\n import time; time.sleep(240)\n"
        )

        def git(*args):
            return subprocess.check_output(
                ['git', '-C', str(source), *args], text=True, stderr=subprocess.DEVNULL, timeout=30
            ).strip()

        git('init', '-q')
        git('add', '.')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'synthetic')
        head = git('rev-parse', 'HEAD')
        intake = json.dumps({'project': project, 'cluster': cluster, 'source': head, 'image': image}).encode()
        private(state / 'installed-source', head.encode())
        private(state / 'cluster-id', cluster.encode())
        private(state / 'native-local-recovery-verified', f'{head} {cluster}\n'.encode())
        private(state / 'worker-custody-provision/intake.json', intake)
        private(
            state / 'worker-custody-provision/output/public-pins.json',
            json.dumps(
                {
                    'project': project,
                    'cluster': cluster,
                    'intake_sha256': hashlib.sha256(intake).hexdigest(),
                }
            ).encode(),
        )
        private(
            state / 'worker-deployment-principals/registration/appointment.json',
            json.dumps(
                {
                    'project': project,
                    'cluster': cluster,
                    'connection_id': 2,
                    'source_revision': head,
                }
            ).encode(),
        )
        private(state / 'startup/postgresql-runtime.json', b'{"version":1}')
        private(parent / 'lifecycle.lock', b'fixture')
        private(state / 'lifecycle.lock', b'fixture')
        environment = {
            'APP_ENV': 'development',
            'KAORI_DEV_VSCODE_NATIVE': '1',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW': '1',
            'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW': '1',
            **scope,
        }
        network = workspace = None
        try:
            network = docker(
                'network',
                'create',
                '--internal',
                '--label',
                label,
                '--label',
                'com.docker.compose.project=' + project,
                network_name,
            )
            require(re.fullmatch(r'[a-f0-9]{64}', network))
            workspace = docker(
                'run',
                '-d',
                '--pull',
                'never',
                '--network',
                network,
                '--user',
                '1000:1000',
                '--read-only',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--label',
                label,
                '--label',
                'com.docker.compose.project=' + project,
                '--label',
                'com.docker.compose.service=workspace',
                '--mount',
                f'type=bind,source={source},target=/workspace/kaori,readonly',
                *(arg for key, value in environment.items() for arg in ('-e', key + '=' + value)),
                '--entrypoint',
                'python',
                image,
                '-B',
                '/workspace/kaori/.vscode/automation-review.py',
                '--port=5443',
            )
            require(re.fullmatch(r'[a-f0-9]{64}', workspace))
            archive = Path(__file__).resolve().parents[2]
            require(str(archive).startswith('/tmp/kaori-combined-app-'))
            socket_gid = str(os.stat('/var/run/docker.sock').st_gid)
            command = [
                'docker',
                'run',
                '--rm',
                '--pull',
                'never',
                '--network',
                'none',
                '--user',
                '1000:1000',
                '--group-add',
                socket_gid,
                '--read-only',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--label',
                label,
                '--mount',
                'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
                '--mount',
                f'type=bind,source={archive},target=/workspace/kaori,readonly',
                '--mount',
                f'type=bind,source={root},target={root},readonly',
                '-w',
                '/workspace/kaori',
                '-e',
                'PYTHONDONTWRITEBYTECODE=1',
                '--entrypoint',
                'python',
                image,
                '-B',
                '-m',
                'tests.integrations.combined_native_binding_benchmark_4800',
                'controller',
                str(root),
                project,
            ]
            result = subprocess.run(command, capture_output=True, text=True, timeout=120)
            for line in result.stdout.splitlines():
                if re.fullmatch(
                    r'SYNTHETIC_NATIVE_BINDING_(?:CLI|GET)=PASS; checks:[0-9]+; min_ms:[0-9.]+; median_ms:[0-9.]+; max_ms:[0-9.]+',
                    line,
                ):
                    print(line, flush=True)
            if result.returncode:
                for line in result.stderr.splitlines():
                    if re.fullmatch(r'BINDING_FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                        print(line)
            require(result.returncode == 0)
        finally:
            if workspace:
                row = json.loads(docker('container', 'inspect', workspace))[0]
                require(row['Id'] == workspace and row['Config']['Labels']['kaori.binding.qa'] == project)
                require(docker('rm', '-f', workspace) == workspace)
            if network:
                row = json.loads(docker('network', 'inspect', network))[0]
                require(row['Id'] == network and row['Labels']['kaori.binding.qa'] == project)
                require(docker('network', 'rm', network) == network)
            print('SYNTHETIC_NATIVE_BINDING_CLEANUP=PASS', flush=True)


def controller(root, project):
    import fcntl

    from scripts.devcontainer import portable_docker
    from scripts.devcontainer import portable_worker_custody_setup as setup
    from scripts.devcontainer.worker_authority_ledger_launcher import prepare_ledger_binding

    root = Path(root).resolve(strict=True)
    require(str(root).startswith('/tmp/kaori-binding-qa-') and portable_docker.PROJECT.fullmatch(project))
    portable_docker.PARENT = root / 'state'
    portable_docker.ROOT = setup.ROOT = root / 'source'
    os.environ['KAORI_PORTABLE_PROJECT'] = project
    os.environ['KAORI_PORTABLE_SOURCE'] = str(portable_docker.ROOT)
    for fd, path in (
        (8, portable_docker.PARENT / 'lifecycle.lock'),
        (9, portable_docker.PARENT / project / 'lifecycle.lock'),
    ):
        lock = os.open(path, os.O_RDONLY)
        os.dup2(lock, fd)
        if lock != fd:
            os.close(lock)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for native in (False, True):
        bound = prepare_ledger_binding(project, 2, persistent_scope=True, native_identity=native)
        try:
            times = []
            for _ in range(20):
                began = time.monotonic()
                bound.require_current()
                times.append((time.monotonic() - began) * 1000)
            print(
                f'SYNTHETIC_NATIVE_BINDING_{"GET" if native else "CLI"}=PASS; checks:{len(times)}; min_ms:{min(times):.3f}; median_ms:{statistics.median(times):.3f}; max_ms:{max(times):.3f}',
                flush=True,
            )
        finally:
            require(bound.close())


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'host':
            host(sys.argv[2])
        elif sys.argv[1] == 'controller':
            controller(*sys.argv[2:])
        else:
            raise ValueError()
    except Exception as exc:
        import traceback

        print(
            'BINDING_FIXTURE_REFUSED_AT='
            + ','.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(exc.__traceback__)),
            file=sys.stderr,
        )
        raise SystemExit(1) from None
