"""Drive the existing scoped SSH writer on an already installed portable DEV target."""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = 'kaori-dev-native-portable-state-v1'
PROJECT_RE = r'kaori-dev-fresh-vscode-[a-f0-9]{16}'
CLUSTER_RE = r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}'
IMAGE_RE = r'sha256:[a-f0-9]{64}'
TARGET_CA = '/run/kaori/openbao-ca.crt'
PROBE = """
import json, ssl, sys, urllib.request
ctx = ssl.create_default_context(cafile=sys.argv[1])
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
with opener.open('https://secret-store:8200/v1/sys/health', timeout=5) as response:
    status = json.load(response)
if status.get('cluster_id') != sys.argv[2] or status.get('sealed') is not False:
    raise SystemExit('Existing local OpenBao identity or readiness differs')
print('PORTABLE_SSH_TRANSPORT=PASS: existing OpenBao verified over TLS')
"""
STATE_PROBE = """
import re, stat
from pathlib import Path
root = Path('/proof')
values = []
for item, pattern in [('installed-source', r'[a-f0-9]{40}'), ('cluster-id', r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')]:
    p = root / item
    info = p.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_size > 128:
        raise SystemExit('Installed identity receipt unavailable')
    value = p.read_text('ascii').strip()
    if not re.fullmatch(pattern, value):
        raise SystemExit('Invalid installed identity receipt')
    values.append(value)
proof = root / 'native-local-recovery-verified'
info = proof.lstat()
if (not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_size > 128
    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
    raise SystemExit('Verified recovery receipt unavailable')
if proof.read_text('ascii') != ' '.join(values) + '\\n':
    raise SystemExit('Verified recovery identity differs')
print(*values)
"""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


@dataclass(frozen=True)
class Target:
    project: str
    image: str
    source: str
    cluster: str

    def __post_init__(self) -> None:
        for pattern, value in (
            (PROJECT_RE, self.project), (IMAGE_RE, self.image), (r'[a-f0-9]{40}', self.source),
            (CLUSTER_RE, self.cluster),
        ):
            require(re.fullmatch(pattern, value) is not None, 'Invalid portable installation identity')


def _docker(*args: str) -> str:
    return subprocess.check_output(['docker', *args], cwd=ROOT, text=True, timeout=30).strip()


def _state_mount(project: str, item: str, destination: str) -> str:
    subpath = project + '/' + item
    return f'type=volume,source={STATE},volume-nocopy,volume-subpath={subpath},target={destination},readonly'


def _job(network: str) -> list[str]:
    return [
        'run', '--rm', '--pull', 'never', '--network', network, '--user', '1000:1000',
        '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
        '--log-driver', 'none', '--entrypoint', 'python',
    ]


def _ca_mount(target: Target) -> str:
    return _state_mount(target.project, 'public-ca.crt', TARGET_CA)


def resolve_target(project: str) -> Target:
    require(re.fullmatch(PROJECT_RE, project) is not None, 'Expected a portable DEV project')
    require(_docker('volume', 'inspect', '--format', '{{.Driver}}|{{index .Labels "io.kaori.role"}}', STATE)
            == 'local|portable-operator-state-v1', 'Existing portable state volume unavailable')
    workspace = _docker(
        'ps', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={project}',
        '--filter', 'label=com.docker.compose.service=workspace',
    )
    require(re.fullmatch(r'[a-f0-9]{64}', workspace) is not None, 'Expected one existing workspace')
    image = _docker('inspect', '--type', 'container', '--format', '{{.Image}}', workspace)
    require(re.fullmatch(IMAGE_RE, image) is not None, 'Workspace image is not immutable')
    network = project + '_default'
    require(_docker('network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', network)
            == project, 'Provider network identity differs')
    state_mounts = []
    for name in ('installed-source', 'cluster-id', 'native-local-recovery-verified'):
        state_mounts.extend(['--mount', _state_mount(project, name, '/proof/' + name)])
    installed, cluster = _docker(*_job('none'), *state_mounts, image, '-I', '-B', '-c', STATE_PROBE).split()
    subprocess.run(['git', 'merge-base', '--is-ancestor', installed, 'HEAD'], cwd=ROOT, check=True, timeout=10)
    return Target(project, image, installed, cluster)


def probe_args(target: Target) -> list[str]:
    return [
        *_job(target.project + '_default'), '--mount', _ca_mount(target), target.image,
        '-I', '-B', '-c', PROBE, TARGET_CA, target.cluster,
    ]


def _private_intake(target: Target, *, needs_issuer: bool = True) -> Path:
    path = Path('/run/user/1000/kaori') / target.project / 'ssh-enrollment-intake'
    require(path.resolve(strict=True) == path, 'Expected canonical private intake')
    require(subprocess.check_output(['stat', '-f', '-c', '%T', str(path)], text=True, timeout=5).strip() == 'tmpfs',
            'Credential intake must be in RAM')
    for parent in (path.parent.parent, path.parent, path):
        info = parent.stat()
        require(info.st_uid == 1000 and stat.S_IMODE(info.st_mode) == 0o700, 'Private intake directory not qualified')
    for name in (('credential', 'issuer-token') if needs_issuer else ('credential',)):
        info = (path / name).lstat()
        require(
            stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1 and 0 < info.st_size <= (4097 if name == 'issuer-token' else 16384),
            'Private intake file not qualified',
        )
    return path



def _approval_mounts(target: Target) -> list[str]:
    args = ['--workdir', '/workspace/kaori']
    for filename in ('admission.json', 'reviewer.pub', 'custodian.pub'):
        args.extend(['--mount', _state_mount(
            target.project, 'local-ssh-enrollment-' + filename, '/run/kaori/ssh-enrollment/' + filename
        )])
    for directory in ('app', 'scripts'):
        args.extend(['--mount', f'type=bind,source={ROOT / directory},target=/workspace/kaori/{directory},readonly'])
    return args



def check_authority(target: Target) -> str:
    volume = target.project + '-issuer-authority'
    observed = _docker('volume', 'inspect', '--format',
                       '{{.Driver}}|{{index .Labels "org.kaori.issuer-authority.project"}}', volume)
    require(observed == 'local|' + target.project, 'Existing deployment signing root is not qualified')
    args = [
        *_job('none'), '--workdir', '/workspace/kaori',
        '--mount', f'type=volume,source={volume},volume-nocopy,volume-subpath=root.pub,'
                   'target=/run/kaori/ssh-authority/root.pub,readonly',
    ]
    for filename in ('authority.json', 'reviewer.pub', 'custodian.pub'):
        args.extend(['--mount', _state_mount(
            target.project, 'local-ssh-enrollment-' + filename, '/run/kaori/ssh-authority/' + filename
        )])
    for directory in ('app', 'scripts'):
        args.extend(['--mount', f'type=bind,source={ROOT / directory},target=/workspace/kaori/{directory},readonly'])
    return _docker(*args, target.image, '-B', '-m', 'scripts.devcontainer.portable_ssh_authority',
                   target.project, target.cluster)

def verify_args(target: Target) -> list[str]:
    return [
        *_job('none'), *_approval_mounts(target),
        '-e', 'KAORI_LOCAL_SSH_APPROVAL_CHECK=1', '-e', 'KAORI_LOCAL_RECOVERY_TARGET=' + target.project,
        target.image, '-B', '-m', 'scripts.ssh_native_enrollment', 'check-local',
        target.project, target.source, target.image, target.cluster,
    ]


def writer_args(target: Target, digest: str) -> list[str]:
    require(re.fullmatch(r'[a-f0-9]{64}', digest) is not None, 'Expected a verified signed packet digest')
    intake = _private_intake(target)
    args = [*_job(target.project + '_default'), '--mount', _ca_mount(target), *_approval_mounts(target)]
    for filename in ('credential', 'issuer-token'):
        args.extend(['--mount', f'type=bind,source={intake / filename},target=/run/kaori/ssh-enrollment/{filename},readonly'])
    for name, value in {
        'APP_ENV': 'production',
        'KAORI_LOCAL_RECOVERY_TARGET': target.project,
        'KAORI_LOCAL_SSH_ENROLLMENT': '1',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
        'INTEGRATION_OPENBAO_CA_BUNDLE': TARGET_CA,
    }.items():
        args.extend(['-e', f'{name}={value}'])
    return [
        *args, target.image, '-B', '-m', 'scripts.ssh_native_enrollment', 'enroll-local',
        target.project, target.source, target.image, target.cluster, digest,
    ]




def recovery_args(target: Target, digest: str, readback: Path) -> list[str]:
    require(re.fullmatch(r'[a-f0-9]{64}', digest) is not None, 'Expected a verified signed packet digest')
    intake = _private_intake(target, needs_issuer=False)
    ca = '/run/kaori/operator-ca.crt'
    args = [
        *_job(target.project + '_default'), '--interactive', '--tty',
        '--mount', _state_mount(target.project, 'public-ca.crt', ca), *_approval_mounts(target),
        '--mount', f'type=bind,source={intake / "credential"},target=/run/kaori/ssh-enrollment/credential,readonly',
        '--mount', f'type=bind,source={readback},target=/run/kaori/ssh-enrollment/recovery-readback',
    ]
    for name, value in {
        'APP_ENV': 'production', 'KAORI_LOCAL_RECOVERY_TARGET': target.project,
        'KAORI_LOCAL_SSH_RECOVERY': '1', 'KAORI_NATIVE_SSH_RECOVERY': '1',
        'APP_BUILD_SHA': target.source, 'KAORI_NATIVE_RECOVERY_IMAGE': target.image,
        'KAORI_NATIVE_SSH_ADMISSION_DIGEST': digest,
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
        'INTEGRATION_OPENBAO_CA_BUNDLE': ca,
    }.items():
        args.extend(['-e', name + '=' + value])
    return [*args, target.image, '-B', '-m', 'scripts.openbao_native_recovery',
            'recover-ssh-enrollment', target.cluster]

def _receipt_dir(target: Target) -> Path:
    path = Path.home() / '.kaori-dev'
    for directory in (path, path / 'portable-ssh-receipts', path / 'portable-ssh-receipts' / target.project):
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 1000 and info.st_mode & 0o077 == 0,
                'Receipt directory must be a private operator directory')
    return path / 'portable-ssh-receipts' / target.project


def _write_private_record(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as stream:
        stream.write(text + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def _prepare_receipt(target: Target, digest: str) -> tuple[Path, Path, str]:
    approved = _docker(*verify_args(target))
    match = re.fullmatch(rf'({CLUSTER_RE}) ([a-f0-9]{{64}}) create', approved)
    if match is None or match[2] != digest:
        raise RuntimeError('Freshly verified dual-signed packet required for the write')
    record = match[1]
    directory = _receipt_dir(target)
    receipt = directory / f'local-ssh-enrollment-{record}-{digest}.verified'
    require(not receipt.exists() and not receipt.is_symlink(), 'SSH enrollment already verified')
    pending = directory / 'enrollment.pending'
    require(not pending.exists() and not pending.is_symlink(), 'SSH enrollment pending; reconcile before retry')
    selectors = ' '.join((target.source, target.image, target.cluster, record, digest, 'create'))
    _write_private_record(pending, selectors)
    return pending, receipt, selectors


def _confirm_readback(pending: Path, receipt: Path, selectors: str, result: str) -> Path:
    found = re.fullmatch(
        r'NATIVE_SSH_READBACK=PASS version=1 tokens=retired issuer=retired execution=denied '
        r'created_at=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z)',
        result,
    )
    if found is None or datetime.fromisoformat(found[1]) > datetime.now(UTC):
        raise RuntimeError('OpenBao readback uncertain; preserve pending receipt and do not retry')
    _write_private_record(receipt, selectors + ' version=1 created_at=' + found[1])
    pending.unlink()
    return receipt


def run_enrollment(target: Target, digest: str) -> Path:
    args = writer_args(target, digest)
    pending, receipt, selectors = _prepare_receipt(target, digest)
    return _confirm_readback(pending, receipt, selectors, _docker(*args))


def run_recovery(target: Target, digest: str) -> Path:
    require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
            'Native recovery needs the deployment operator in a private terminal')
    intake = _private_intake(target, needs_issuer=False)
    fd, temporary = tempfile.mkstemp(dir=intake, prefix='recovery-readback-')
    os.close(fd)
    readback = Path(temporary)
    args = recovery_args(target, digest, readback)
    try:
        pending, receipt, selectors = _prepare_receipt(target, digest)
    except Exception:
        readback.unlink()
        raise
    subprocess.run(['docker', *args], cwd=ROOT, check=True)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    with os.fdopen(os.open(readback, flags), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 256,
                'Native recovery readback missing; preserve pending receipt')
        result = stream.read(257).decode('ascii').strip()
    committed = _confirm_readback(pending, receipt, selectors, result)
    readback.unlink()
    return committed

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    execution = parser.add_mutually_exclusive_group()
    execution.add_argument('--enroll-packet-digest')
    execution.add_argument('--recover-packet-digest')
    parser.add_argument('--check-signing-authority', action='store_true')
    args = parser.parse_args()
    try:
        require(os.getuid() == os.getgid() == 1000, 'Expected DEV checkout operator')
        require(not any(c in str(ROOT) for c in ',\r\n'), 'Unsupported checkout path')
        require(not os.environ.get('DOCKER_HOST'), 'Do not override the local Docker endpoint')
        endpoint = _docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
        require(endpoint == 'unix:///var/run/docker.sock', 'Expected the local Docker socket')
        target = resolve_target(args.project)
        if args.check_signing_authority or args.enroll_packet_digest or args.recover_packet_digest:
            print(check_authority(target), flush=True)
        else:
            print(_docker(*probe_args(target)), flush=True)
        if args.enroll_packet_digest:
            print(run_enrollment(target, args.enroll_packet_digest), flush=True)
        elif args.recover_packet_digest:
            print(run_recovery(target, args.recover_packet_digest), flush=True)
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        message = str(exc) if isinstance(exc, RuntimeError) else 'Portable SSH job refused; inspect verified local state'
        parser.exit(1, message + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
