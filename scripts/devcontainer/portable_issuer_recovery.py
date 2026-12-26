"""Private portable Development issuer recovery; never transition the editor."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import portable_ssh_job as job

OPERATOR_CA = '/run/kaori/operator-ca.crt'
INTAKE = '/run/kaori/issuer-recovery-intake.json'


def workspace_bundle(target: job.Target, source: str, connection: int, mode: str) -> bytes:
    workspace = job._docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        f'label=com.docker.compose.project={target.project}',
        '--filter',
        'label=com.docker.compose.service=workspace',
    )
    job.require(
        re.fullmatch(r'[a-f0-9]{64}', workspace) is not None
        and job._docker('inspect', '--format', '{{.Image}}', workspace) == target.image,
        'Expected existing workspace.',
    )
    args = [
        'docker',
        'exec',
        '--user',
        '1000:1000',
        '--workdir',
        '/workspace/kaori',
        '-e',
        'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
        workspace,
    ]
    current = subprocess.check_output([*args, 'git', 'rev-parse', 'HEAD'], cwd=job.ROOT, timeout=10)
    job.require(current.decode('ascii').strip() == source, 'Workspace source changed.')
    data = subprocess.check_output(
        [*args, 'python', '-B', '-m', 'scripts.issuer_native_recovery', mode, '--connection', str(connection)],
        cwd=job.ROOT,
        timeout=30,
    )
    job.require(0 < len(data) <= 16384, 'Qualified public issuer intake unavailable.')
    value = json.loads(data)
    job.require(
        json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') == data,
        'Invalid public intake.',
    )
    return data


def recovery_args(target: job.Target, intake: Path, mode: str, source_dir: Path) -> list[str]:
    volume = target.project + '-issuer-authority'
    job.require(
        job._docker(
            'volume',
            'inspect',
            '--format',
            '{{.Driver}}|{{index .Labels "org.kaori.issuer-authority.project"}}',
            volume,
        )
        == 'local|' + target.project,
        'Existing signed issuer authority volume required.',
    )
    args = [
        *job._job(target.project + '_default'),
        '--interactive',
        '--tty',
        '--workdir',
        '/workspace/kaori',
        '--mount',
        job._state_mount(target.project, 'public-ca.crt', OPERATOR_CA),
        '--mount',
        f'type=bind,source={intake},target={INTAKE},readonly',
        '--mount',
        f'type=volume,source={volume},target=/run/kaori/issuer-authority,volume-nocopy,readonly',
    ]
    for directory in ('app', 'scripts'):
        args.extend(
            ['--mount', f'type=bind,source={source_dir / directory},target=/workspace/kaori/{directory},readonly']
        )
    for key, value in {
        'APP_ENV': 'production',
        'KAORI_LOCAL_RECOVERY_TARGET': target.project,
        'KAORI_LOCAL_ISSUER_RECOVERY': '1',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
        'INTEGRATION_OPENBAO_CA_BUNDLE': OPERATOR_CA,
    }.items():
        args.extend(['-e', key + '=' + value])
    action = 'delegate-issuer-inspection' if mode == 'inspect' else 'sign-issuer-possession'
    return [*args, target.image, '-B', '-m', 'scripts.openbao_native_recovery', action, target.cluster]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--connection', required=True, type=int)
    parser.add_argument('--mode', choices=('inspect', 'sign'), required=True)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    try:
        job.require(
            os.getuid() == os.getgid() == 1000
            and not os.environ.get('DOCKER_HOST')
            and job._docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
            == 'unix:///var/run/docker.sock',
            'Expected local Development operator.',
        )
        source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=job.ROOT).decode('ascii').strip()
        job.require(
            re.fullmatch(r'[a-f0-9]{40}', source) is not None
            and not subprocess.check_output(['git', 'status', '--porcelain'], cwd=job.ROOT),
            'Require clean exact source.',
        )
        target = job.resolve_target(args.project)
        bundle = workspace_bundle(target, source, args.connection, args.mode)
        if not args.prepare_only:
            job.require(
                all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)), 'Private terminal required.'
            )
        runtime = Path('/run/user/1000')
        job.require(
            runtime.resolve(strict=True) == runtime
            and subprocess.check_output(['stat', '-f', '-c', '%T', str(runtime)], text=True).strip() == 'tmpfs',
            'Private RAM directory required.',
        )
        with tempfile.TemporaryDirectory(dir=runtime, prefix='kaori-issuer-recovery-') as temp:
            intake = Path(temp) / 'intake.json'
            intake.write_bytes(bundle)
            intake.chmod(0o444)
            job.require(
                workspace_bundle(target, source, args.connection, args.mode) == bundle,
                'Issuer scope or pending challenge changed.',
            )
            source_dir = Path(temp) / 'source'
            source_dir.mkdir(mode=0o700)
            archive = subprocess.check_output(['git', 'archive', source, 'app', 'scripts'], cwd=job.ROOT, timeout=30)
            job.require(0 < len(archive) < 80 * 1024 * 1024, 'Exact source archive unavailable.')
            subprocess.run(['tar', 'xf', '-', '-C', str(source_dir)], input=archive, check=True, timeout=30)
            command = recovery_args(target, intake, args.mode, source_dir)
            if args.prepare_only:
                command[command.index('--network') + 1] = 'none'
                command.remove('--interactive')
                command.remove('--tty')
                command = command[:-4] + [
                    '-c',
                    'from scripts.issuer_native_recovery import read_intake; import sys; read_intake(sys.argv[1],sys.argv[2])',
                    args.mode,
                    target.cluster,
                ]
                subprocess.run(['docker', *command], cwd=job.ROOT, check=True, timeout=30)
                print('ISSUER_RECOVERY_PREPARATION=PASS; no recovery or private input.')
            else:
                subprocess.run(['docker', *command], cwd=job.ROOT, check=True)
                input('Copy the permitted result privately, then press Enter to close. ')
        return 0
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        print('Issuer recovery stopped; target preserved. Do not retry automatically.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
