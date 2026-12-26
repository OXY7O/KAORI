"""Collect KAORI metadata from a verified portable SSH enrollment; never reimport it."""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import portable_ssh_job as job

DIR = '/run/kaori/ssh-metadata'
OPERATOR_CA = '/run/kaori/operator-ca.crt'
WORKSPACE_CA = '/run/kaori/openbao-ca.crt'
PROVIDER_ID = '1'


def _verified_receipt(target: job.Target) -> tuple[Path, str, str]:
    directory = job._receipt_dir(target)
    job.require(not (directory / 'enrollment.pending').exists(), 'An uncertain enrollment must be reconciled first')
    receipts = tuple(directory.glob('local-ssh-enrollment-*.verified'))
    job.require(len(receipts) == 1, 'Expected exactly one verified SSH enrollment receipt in this review target')
    receipt = receipts[0]
    fd = os.open(receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        job.require(stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 512, 'Unsafe receipt file')
        source, image, cluster, record, digest, mode, version, created = stream.read(513).decode('ascii').split()
    job.require((source, image, cluster, mode, version) == (
        target.source, target.image, target.cluster, 'create', 'version=1'
    ), 'Receipt is not for this verified version 1 enrollment')
    job.require(re.fullmatch(job.CLUSTER_RE, record) is not None and re.fullmatch(r'[a-f0-9]{64}', digest) is not None
                and receipt.name == f'local-ssh-enrollment-{record}-{digest}.verified'
                and re.fullmatch(r'created_at=[0-9T:.Z-]{27}', created) is not None, 'Invalid receipt selector')
    return receipt, record, created.removeprefix('created_at=')


def recovery_args(target: job.Target, receipt: Path, token_path: Path) -> list[str]:
    args = [
        *job._job(target.project + '_default'), '--interactive', '--tty',
        '--workdir', '/workspace/kaori',
        '--mount', job._state_mount(target.project, 'public-ca.crt', OPERATOR_CA),
        '--mount', f'type=bind,source={receipt},target={DIR}/{receipt.name},readonly',
        '--mount', f'type=bind,source={token_path},target={DIR}/token',
    ]
    for directory in ('app', 'scripts'):
        args.extend(['--mount', f'type=bind,source={job.ROOT / directory},target=/workspace/kaori/{directory},readonly'])
    for key, value in {
        'APP_ENV': 'production', 'KAORI_LOCAL_RECOVERY_TARGET': target.project,
        'KAORI_NATIVE_SSH_RECOVERY': '1', 'KAORI_LOCAL_SSH_RECOVERY': '1',
        'KAORI_LOCAL_SSH_METADATA_RECOVERY': '1',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
        'INTEGRATION_OPENBAO_CA_BUNDLE': OPERATOR_CA,
    }.items():
        args.extend(['-e', key + '=' + value])
    return [
        *args, target.image, '-B', '-m', 'scripts.openbao_native_recovery',
        'delegate-ssh-metadata', target.cluster, receipt.name,
    ]


def workspace_args(target: job.Target) -> list[str]:
    workspace = job._docker(
        'ps', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={target.project}',
        '--filter', 'label=com.docker.compose.service=workspace',
    )
    job.require(re.fullmatch(r'[a-f0-9]{64}', workspace) is not None
                and job._docker('inspect', '--format', '{{.Image}}', workspace) == target.image,
                'Expected the unchanged KAORI workspace')
    return [
        'docker', 'exec', '-i', '-u', '1000:1000', '-w', '/workspace/kaori',
        '-e', 'APP_ENV=development', '-e', 'FLASK_SKIP_DOTENV=1',
        '-e', 'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID=' + PROVIDER_ID,
        '-e', 'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT=kaori-automation',
        '-e', 'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
        '-e', 'INTEGRATION_OPENBAO_CA_BUNDLE=' + WORKSPACE_CA,
        workspace, 'python', '-B',
    ]


def check_scope(target: job.Target) -> tuple[Path, str, str]:
    receipt, record, created = _verified_receipt(target)
    code = """
from run import app
import sys
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import resolve_local_inventory_scope
with app.app_context():
    source = resolve_local_inventory_scope(int(sys.argv[1]), 'kaori-automation')
    if source.ownership != 'internal' or source.cluster_id != sys.argv[2]:
        raise SystemExit('Metadata scope differs from the receipt')
print('PORTABLE_SSH_METADATA_SCOPE=PASS')
"""
    current = subprocess.check_output([*workspace_args(target), '-c', code, PROVIDER_ID, target.cluster],
                                      cwd=job.ROOT, text=True, timeout=30)
    job.require('PORTABLE_SSH_METADATA_SCOPE=PASS' in current.splitlines(), 'Scope verification failed')
    print('PORTABLE_SSH_METADATA_SCOPE=PASS', flush=True)
    return receipt, record, created


def collect(target: job.Target, receipt: Path, record: str, created: str) -> None:
    job.require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)), 'Private terminal required')
    runtime = Path('/run/user/1000')
    job.require(runtime.resolve(strict=True) == runtime and subprocess.check_output(
        ['stat', '-f', '-c', '%T', str(runtime)], text=True, timeout=5).strip() == 'tmpfs',
        'A private RAM directory is required')
    with tempfile.TemporaryDirectory(dir=runtime, prefix='kaori-ssh-metadata-') as temp:
        token_path = Path(temp) / 'token'
        with os.fdopen(os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb'):
            pass
        subprocess.run(['docker', *recovery_args(target, receipt, token_path)], cwd=job.ROOT, check=True)
        with os.fdopen(os.open(token_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            job.require(stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and info.st_nlink == 1
                        and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4097,
                        'No verified private metadata token handoff')
            token = stream.read(4098)
        token_path.unlink()
        job.require(re.fullmatch(rb'[!-~]{1,4096}\n', token) is not None, 'Malformed metadata credential')
        subprocess.run([
            *workspace_args(target), '-m', 'flask', '--app', 'run', 'collect-enrolled-openbao-ssh',
            '--instance-id', PROVIDER_ID, '--cluster-id', target.cluster, '--record-id', record, '--created-at', created,
        ], input=token, cwd=job.ROOT, check=True, timeout=100)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--collect', action='store_true')
    args = parser.parse_args()
    try:
        job.require(os.getuid() == os.getgid() == 1000 and not os.environ.get('DOCKER_HOST')
                    and job._docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
                    == 'unix:///var/run/docker.sock', 'Expected the local DEV Docker operator')
        target = job.resolve_target(args.project)
        receipt, record, created = check_scope(target)
        if args.collect:
            collect(target, receipt, record, created)
        return 0
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        print('SSH metadata collection stopped. The enrolled key was not altered.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
