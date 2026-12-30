"""Portable one-time operator preparation for independent worker custody.

Executed only by the existing private Deployment lifecycle operator with
both locks, exact source and explicit deployment confirmation. Preparation
creates only distinct protected operator identities and one native custody
enrollment; no application actor appointment, root install, source mount,
worker refresh, review enablement or execution.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from uuid import UUID

from scripts.devcontainer.portable_docker import PARENT, PROJECT, ROOT, VOLUME, private_subpath, source_path
from scripts.devcontainer.technical_custody_public import purposes, qualify_public_intake, readback_schema

BASE = '/run/kaori/worker-custody-provision'
RELATIVE = 'worker-custody-provision'
RUNTIME_RELATIVE = 'runtime-authority-provision'
TECHNICAL_RELATIVE = 'technical-witness-provision'
MANAGED_TECHNICAL_CLAIM = 'managed-technical-custody-claim.json'


def _relative(runtime=False, technical=False):
    purposes(runtime, technical)
    return TECHNICAL_RELATIVE if technical else RUNTIME_RELATIVE if runtime else RELATIVE


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def require_legacy_technical_custody_unclaimed(state: Path) -> None:
    require(
        not os.path.lexists(state / MANAGED_TECHNICAL_CLAIM),
        'Managed technical custody attempt exists; reconcile it independently, do not retry through recovery',
    )


def _mount(project: str, relative: str, target: str, *, read_only: bool = True) -> str:
    return (
        f'type=volume,source={VOLUME},volume-nocopy,volume-subpath={private_subpath(project, relative)},target={target}'
        + (',readonly' if read_only else '')
    )


def _binding(project: str, cluster: str, source: str, image: str) -> None:
    require(
        PROJECT.fullmatch(project) is not None
        and str(UUID(cluster)) == cluster
        and re.fullmatch(r'[a-f0-9]{40}', source) is not None
        and re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None,
        'Exact worker custody deployment binding required',
    )


def _job(project: str, checkout: str, *, network: str) -> list[str]:
    args = [
        'run',
        '--rm',
        '--pull',
        'never',
        # The pinned workspace image inherits Compose identity labels.
        # Protected transient roles must never appear as application services.
        '--label',
        'com.docker.compose.project=',
        '--label',
        'com.docker.compose.service=',
        '--label',
        'com.docker.compose.version=',
        '--network',
        network,
        '--user',
        '1000:1000',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--log-driver',
        'none',
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'python',
    ]
    for directory in ('app', 'scripts'):
        args.extend(
            [
                '--mount',
                f'type=bind,source={source_path(checkout, directory)},target=/workspace/kaori/{directory},readonly',
            ]
        )
    return args


def recovery_command(
    *,
    project: str,
    cluster: str,
    source: str,
    image: str,
    checkout: str,
    runtime: bool = False,
    technical: bool = False,
) -> list[str]:
    _binding(project, cluster, source, image)
    relative = _relative(runtime, technical)
    args = _job(project, checkout, network=project + '_default')
    args += [
        '--interactive',
        '--tty',
        '--mount',
        _mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
        '--mount',
        _mount(project, relative + '/intake.json', BASE + '/intake.json'),
        '--mount',
        _mount(project, relative + '/output', BASE + '/output', read_only=False),
        '-e',
        'APP_ENV=development',
        '-e',
        'KAORI_LOCAL_RECOVERY_TARGET=' + project,
        '-e',
        'KAORI_LOCAL_WORKER_CUSTODY_RECOVERY=1',
        '-e',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
        '-e',
        'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
    ]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.worker_custody_recovery',
        *(['--technical-provision'] if technical else ['--runtime-provision'] if runtime else []),
        project,
        cluster,
        source,
        image,
    ]


def plan_command(
    *,
    project: str,
    cluster: str,
    source: str,
    image: str,
    checkout: str,
    runtime: bool = False,
    technical: bool = False,
) -> list[str]:
    _binding(project, cluster, source, image)
    args = _job(project, checkout, network='none')
    relative = _relative(runtime, technical)
    for purpose in purposes(runtime, technical):
        args += ['--mount', _mount(project, relative + '/' + purpose + '.pub', BASE + '/' + purpose + '.pub')]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.worker_custody_recovery',
        '--technical-plan' if technical else '--runtime-plan' if runtime else '--plan',
        project,
        cluster,
        source,
        image,
    ]


def _read_private(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 1000
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1
            and 0 < info.st_size <= limit,
            'Protected operator state file not qualified',
        )
        data = stream.read(limit + 1)
        require(len(data) == info.st_size, 'Protected operator state changed')
        return data


def _exclusive_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _docker(*args: str) -> str:
    return subprocess.check_output(['docker', *args], text=True, timeout=20).strip()


def _git(*args: str) -> str:
    return subprocess.check_output(['git', '-C', str(ROOT), *args], text=True, timeout=15).strip()


def main(project: str, *, runtime: bool = False, technical: bool = False) -> None:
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
    source = _git('rev-parse', 'HEAD')
    require(not _git('status', '--porcelain', '--untracked-files=all'), 'Clean exact source required')
    installed = _read_private(state / 'installed-source', 128).decode('ascii').strip()
    cluster = _read_private(state / 'cluster-id', 128).decode('ascii').strip()
    require(
        _read_private(state / 'native-local-recovery-verified', 128) == f'{installed} {cluster}\n'.encode('ascii'),
        'Existing verified native recovery receipt required',
    )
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
    require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None, 'Unique workspace required')
    image = _docker('inspect', '--type', 'container', '--format', '{{.Image}}', cid)
    _binding(project, cluster, source, image)
    require(
        _docker(
            'network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', project + '_default'
        )
        == project,
        'Existing provider network binding differs',
    )
    checkout = os.environ['KAORI_PORTABLE_SOURCE']
    plan_args = plan_command(
        project=project,
        cluster=cluster,
        source=source,
        image=image,
        checkout=checkout,
        runtime=runtime,
        technical=technical,
    )
    recovery_args = recovery_command(
        project=project,
        cluster=cluster,
        source=source,
        image=image,
        checkout=checkout,
        runtime=runtime,
        technical=technical,
    )
    folder = state / _relative(runtime, technical)
    pair = purposes(runtime, technical)
    if technical and os.path.lexists(folder):
        from scripts.devcontainer.portable_technical_witness_install import verify_completed_technical

        verify_completed_technical(project, cluster, source, image, checkout, state)
        return
    require(not os.path.lexists(folder), 'Existing or partial worker custody preparation; do not retry automatically')
    if technical:
        require_legacy_technical_custody_unclaimed(state)
        from scripts.devcontainer.portable_technical_witness_install import prior_custody

        prior = prior_custody(project, cluster, source, image, state)
    print(
        'One-time worker custody setup only. No review, grant, source attachment, worker restart or execution.',
        flush=True,
    )
    require(
        input(
            'Type '
            + (
                'PREPARE TECHNICAL WITNESS'
                if technical
                else 'PREPARE RUNTIME AUTHORITY'
                if runtime
                else 'PREPARE WORKER CUSTODY'
            )
            + f' to create the {len(pair)} protected workload identities: '
        )
        == (
            'PREPARE TECHNICAL WITNESS'
            if technical
            else 'PREPARE RUNTIME AUTHORITY'
            if runtime
            else 'PREPARE WORKER CUSTODY'
        ),
        'Operator did not confirm preparation',
    )
    old_umask = os.umask(0o077)
    try:
        folder.mkdir(mode=0o700, exist_ok=False)
        (folder / 'output').mkdir(mode=0o700)
        private = folder / 'identities'
        private.mkdir(mode=0o700)
        for purpose in pair:
            pem = private / (purpose + '.pem')
            public = folder / (purpose + '.pub')
            with pem.open('xb') as stream:
                subprocess.run(
                    ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072'],
                    stdout=stream,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=60,
                )
            pem.chmod(0o600)
            with public.open('xb') as stream:
                subprocess.run(
                    ['openssl', 'pkey', '-in', str(pem), '-pubout'],
                    stdout=stream,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=15,
                )
            public.chmod(0o600)
        raw = subprocess.check_output(['docker', *plan_args], timeout=30)
        require(0 < len(raw) <= 16384, 'Public plan output out of bounds')
        if runtime:
            old = json.loads(_read_private(state / RELATIVE / 'intake.json', 16384))
            new = json.loads(raw)
            require(
                len(
                    {
                        old['review_public_key'],
                        old['measurement_public_key'],
                        new['admission_public_key'],
                        new['transition_public_key'],
                    }
                )
                == 4,
                'Distinct native workload identities required',
            )
        if technical:
            public = qualify_public_intake(raw, project=project, cluster=cluster, source=source, image=image)
            require(
                not set(public.workloads).intersection(prior.workloads),
                'Distinct technical workload identities required',
            )
        _exclusive_file(folder / 'intake.json', raw)
        require(
            _git('rev-parse', 'HEAD') == source and not _git('status', '--porcelain', '--untracked-files=all'),
            'Source changed during preparation',
        )
        result = subprocess.run(['docker', *recovery_args], check=False)
        require(result.returncode == 0, 'Native custody setup incomplete; preserve private operator state')
        proof = json.loads(_read_private(folder / 'output/public-pins.json', 16384))
        intake = json.loads(raw)
        pins = proof.get('pins')
        require(
            set(proof)
            == {'schema', 'project', 'cluster', 'source', 'image', 'plan_fingerprint', 'intake_sha256', 'pins'}
            and proof['schema'] == readback_schema(runtime, technical)
            and all(proof[key] == intake[key] for key in ('project', 'cluster', 'source', 'image', 'plan_fingerprint'))
            and proof['intake_sha256'] == hashlib.sha256(raw).hexdigest()
            and type(pins) is dict
            and set(pins) == set(pair)
            and len(set(pins.values())) == len(pair)
            and all(type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) for value in pins.values()),
            'Public handoff not qualified',
        )
        print(
            (
                'TECHNICAL_WITNESS_OPERATOR_PREPARATION'
                if technical
                else 'RUNTIME_AUTHORITY_OPERATOR_PREPARATION'
                if runtime
                else 'WORKER_CUSTODY_OPERATOR_PREPARATION'
            )
            + '=PASS; public pins verified; no attachment or runtime authority.',
            flush=True,
        )
        if technical:
            from scripts.devcontainer.portable_technical_witness_install import verify_completed_technical

            verify_completed_technical(project, cluster, source, image, checkout, state)
        if runtime:
            from scripts.devcontainer.portable_runtime_authority_install import attach_runtime_authority

            attach_runtime_authority(project, cluster, source, image, checkout, state)
    finally:
        os.umask(old_umask)


if __name__ == '__main__':
    try:
        require(
            len(sys.argv) == 2 or (len(sys.argv) == 3 and sys.argv[2] in ('runtime', 'technical')),
            'Exact project required',
        )
        main(sys.argv[1], runtime=sys.argv[2:] == ['runtime'], technical=sys.argv[2:] == ['technical'])
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: worker custody setup incomplete. Preserve target; no automatic retry.') from None
