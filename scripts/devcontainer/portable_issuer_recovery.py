"""Private portable Development issuer recovery; never transition the editor."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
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


def recovery_args(target: job.Target, intake: Path, mode: str, source_dir: Path, *, source: str = '') -> list[str]:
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
    actions = {
        'inspect': 'delegate-issuer-inspection',
        'sign': 'sign-issuer-possession',
        'managed-install': 'install-managed-issuer-identities',
    }
    if mode == 'managed-install':
        job.require(re.fullmatch(r'[a-f0-9]{40}', source) is not None, 'Exact installer source required.')
        args.extend(['-e', 'KAORI_MANAGED_ISSUER_SOURCE_SHA=' + source])
        for receipt in ('installed-source', 'native-local-recovery-verified'):
            args.extend(['--mount', job._state_mount(target.project, receipt, '/run/kaori/managed-issuer-' + receipt)])
    action = actions[mode]
    return [*args, target.image, '-B', '-m', 'scripts.openbao_native_recovery', action, target.cluster]


def managed_intake(target: job.Target, source: str, connection: int, path: Path) -> bytes:
    # An installer-protected signed plan, not a browser-supplied token or file.
    job.require(path.is_absolute() and not path.is_symlink(), 'Installer plan unavailable.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        job.require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 1000
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= 16384,
            'Installer plan unavailable.',
        )
        raw = stream.read(16385)
    envelope = json.loads(raw)
    job.require(
        json.dumps(envelope, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') == raw
        and set(envelope) == {'payload', 'signature'},
        'Invalid signed installer plan.',
    )
    value = envelope['payload']
    job.require(
        (value.get('project'), value.get('source_sha'), value.get('cluster_id'))
        == (target.project, source, target.cluster)
        and value.get('installed_source_sha') == target.source
        and job.resolve_target(target.project) == target
        and value.get('schema') == 'kaori.secrets.managed_issuer_upgrade.v1',
        'Installer scope differs.',
    )
    current = json.loads(workspace_bundle(target, source, connection, 'managed-upgrade'))
    job.require(
        current['scope'] == value['scope']
        and current['deployment_evidence_ref'] == value['deployment_evidence_ref']
        and current['key_sha256'] == value['key_sha256']
        and current['cluster_id'] == target.cluster
        and current['key_version'] == 1,
        'Committed issuer installation scope changed.',
    )
    return raw


def record_managed_upgrade(target: job.Target, source: str, source_dir: Path, raw: bytes) -> None:
    # Only called after the private independent recovery process returns success.
    # The isolated public writer receives the signed plan, never recovery credentials.
    args = [
        *job._job('none'),
        '--interactive',
        '--workdir',
        '/workspace/kaori',
        '--mount',
        f'type=volume,source={job.STATE},volume-nocopy,volume-subpath={target.project},target=/stage',
        '--mount',
        f'type=volume,source={target.project}-issuer-authority,volume-nocopy,volume-subpath=root.pub,target=/run/kaori/issuer-authority/root.pub,readonly',
    ]
    for directory in ('app', 'scripts'):
        args.extend(
            ['--mount', f'type=bind,source={source_dir / directory},target=/workspace/kaori/{directory},readonly']
        )
    subprocess.run(
        [
            'docker',
            *args,
            target.image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_issuer_upgrade_receipt',
            'record',
            '/stage',
            target.project,
            source,
            target.cluster,
        ],
        input=raw,
        cwd=job.ROOT,
        check=True,
        timeout=30,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--connection', required=True, type=int)
    parser.add_argument('--mode', choices=('inspect', 'sign', 'managed-install'), required=True)
    parser.add_argument('--managed-plan', type=Path)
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
        job.require(
            (args.managed_plan is not None) == (args.mode == 'managed-install'),
            'Exact managed installer plan required.',
        )

        def current_bundle():
            if args.mode == 'managed-install':
                return managed_intake(target, source, args.connection, args.managed_plan)
            return workspace_bundle(target, source, args.connection, args.mode)

        bundle = current_bundle()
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
                current_bundle() == bundle,
                'Issuer scope or pending challenge changed.',
            )
            source_dir = Path(temp) / 'source'
            source_dir.mkdir(mode=0o700)
            archive = subprocess.check_output(['git', 'archive', source, 'app', 'scripts'], cwd=job.ROOT, timeout=30)
            job.require(0 < len(archive) < 80 * 1024 * 1024, 'Exact source archive unavailable.')
            subprocess.run(['tar', 'xf', '-', '-C', str(source_dir)], input=archive, check=True, timeout=30)
            command = recovery_args(
                target, intake, args.mode, source_dir, **({'source': source} if args.mode == 'managed-install' else {})
            )
            if args.prepare_only or args.mode == 'managed-install':
                validation = list(command)
                validation[validation.index('--network') + 1] = 'none'
                validation.remove('--interactive')
                validation.remove('--tty')
                validation = validation[:-4] + [
                    '-c',
                    'from scripts.issuer_native_recovery import read_intake; import sys; read_intake(sys.argv[1],sys.argv[2],project=sys.argv[3],source=sys.argv[4])',
                    args.mode,
                    target.cluster,
                    target.project,
                    source,
                ]
                subprocess.run(['docker', *validation], cwd=job.ROOT, check=True, timeout=30)
                print('ISSUER_RECOVERY_PREPARATION=PASS; no recovery or private input.')
            if not args.prepare_only:
                job.require(current_bundle() == bundle, 'Issuer installation scope changed before recovery.')
                subprocess.run(['docker', *command], cwd=job.ROOT, check=True)
                if args.mode == 'managed-install':
                    record_managed_upgrade(target, source, source_dir, bundle)
                else:
                    input('Copy the permitted result privately, then press Enter to close. ')
        return 0
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        print('Issuer recovery stopped; target preserved. Do not retry automatically.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
