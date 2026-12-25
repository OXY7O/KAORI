"""One-time DEV commissioning. Must run in the deployment owner's private terminal."""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import portable_ssh_job as job

PURPOSE = b'kaori.dev.portable_ssh_authority.v1\n'


def _canonical(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode('ascii')


def _private_file(path: Path) -> None:
    info = path.lstat()
    job.require(stat.S_ISREG(info.st_mode) and info.st_uid == 1000 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096,
                'Unsafe deployment signing file')


def _openssl(*args: str, data: bytes | None = None, pass_fds: tuple[int, ...] = ()) -> bytes:
    return subprocess.run(
        ['openssl', *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        check=True, timeout=15, pass_fds=pass_fds,
    ).stdout


def _create_key(password: bytes) -> tuple[bytes, bytes]:
    plain = _openssl('genpkey', '-algorithm', 'ED25519')
    public = _openssl('pkey', '-pubout', data=plain)
    reader, writer = os.pipe()
    try:
        os.write(writer, password + b'\n')
        os.close(writer)
        writer = -1
        encrypted = _openssl('pkcs8', '-topk8', '-v2', 'aes-256-cbc', '-passout', f'fd:{reader}',
                             data=plain, pass_fds=(reader,))
        job.require(encrypted.startswith(b'-----BEGIN ENCRYPTED PRIVATE KEY-----'), 'Encrypted custody required')
        return encrypted, public
    finally:
        if writer >= 0:
            os.close(writer)
        os.close(reader)


def _password(role: str, *, different_from: bytes | None = None) -> bytes:
    while True:
        password = getpass.getpass(f'Buat passphrase signing {role} (minimal 16 karakter): ')
        again = getpass.getpass(f'Ulangi passphrase {role}: ')
        if password != again or not 16 <= len(password) <= 128:
            print(f'Passphrase {role} tidak cocok atau kurang dari 16 karakter. Ulangi untuk {role} saja.', flush=True)
            continue
        if different_from is not None and hmac.compare_digest(password.encode(), different_from):
            print(f'Gunakan passphrase lain untuk {role}.', flush=True)
            continue
        return password.encode()


def _save(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(path, flags, 0o600), 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _stage(target: job.Target, packet: bytes) -> None:
    volume = target.project + '-issuer-authority'
    observed = job._docker('volume', 'inspect', '--format',
                           '{{.Driver}}|{{index .Labels "org.kaori.issuer-authority.project"}}', volume)
    job.require(observed == 'local|' + target.project, 'Published deployment signing root is missing')
    args = [
        *job._job('none'), '--interactive', '--workdir', '/workspace/kaori',
        '--mount', f'type=volume,source={volume},volume-nocopy,volume-subpath=root.pub,'
                   'target=/run/kaori/ssh-authority/root.pub,readonly',
        '--mount', f'type=volume,source={job.STATE},volume-nocopy,volume-subpath={target.project},target=/stage',
    ]
    for directory in ('app', 'scripts'):
        args.extend(['--mount', f'type=bind,source={job.ROOT / directory},target=/workspace/kaori/{directory},readonly'])
    subprocess.run(
        ['docker', *args, target.image, '-B', '-m', 'scripts.devcontainer.portable_ssh_authority',
         'stage', target.project, target.cluster],
        input=packet, cwd=job.ROOT, check=True, timeout=30,
    )


def commission(target: job.Target) -> None:
    parent = Path.home() / '.kaori-deployment-signers'
    suffix = target.project.removeprefix('kaori-dev-fresh-vscode-')
    candidates = [path for path in parent.iterdir() if re.fullmatch(suffix + r'[a-f0-9]{48}', path.name)]
    job.require(len(candidates) == 1, 'Existing deployment custody is not unique')
    custody = candidates[0]
    info = custody.lstat()
    job.require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                'Existing deployment custody not qualified')
    root = custody / 'root.key'
    _private_file(root)
    role_directory = custody / 'ssh-role-signing'
    job.require(not os.path.lexists(role_directory), 'Role custody already exists; preserve keys, do not recreate')
    if input('Daftarkan signer DEV X300 untuk lethisa dan super? Ketik DAFTAR: ').strip().upper() != 'DAFTAR':
        raise RuntimeError('Pendaftaran tidak dilakukan')
    owner_password = _password('lethisa')
    reviewer_password = _password('super', different_from=owner_password)
    owner_key, owner_pin = _create_key(owner_password)
    reviewer_key, reviewer_pin = _create_key(reviewer_password)
    del owner_password, reviewer_password
    role_directory.mkdir(mode=0o700, exist_ok=False)
    for name, value in (('lethisa.key', owner_key), ('lethisa.pub', owner_pin),
                        ('super.key', reviewer_key), ('super.pub', reviewer_pin)):
        _save(role_directory / name, value)
    payload = _canonical({
        'schema': 'kaori.dev.portable_ssh_authority.v1', 'target': target.project, 'cluster': target.cluster,
        'requester': 'lethisa', 'checker': 'super', 'custodian_pin': owner_pin.decode('ascii'),
        'reviewer_pin': reviewer_pin.decode('ascii'), 'valid_until': (datetime.now(UTC) + timedelta(days=365)).isoformat(),
    })
    with tempfile.NamedTemporaryFile(prefix='kaori-public-ssh-assignment-') as statement:
        statement.write(PURPOSE + payload)
        statement.flush()
        signature = _openssl('pkeyutl', '-sign', '-rawin', '-inkey', str(root), '-in', statement.name)
    manifest = _canonical({
        'authority': base64.b64encode(payload).decode('ascii'), 'signature': base64.b64encode(signature).decode('ascii'),
    })
    _save(role_directory / 'authority.json', manifest)
    _stage(target, _canonical({
        'authority': base64.b64encode(manifest).decode('ascii'),
        'custodian': base64.b64encode(owner_pin).decode('ascii'),
        'reviewer': base64.b64encode(reviewer_pin).decode('ascii'),
    }))
    print(job.check_authority(target))


def rebind_existing(target: job.Target) -> None:
    """Recover only an existing verified public assignment; never generate a new key."""
    parent = Path.home() / '.kaori-deployment-signers'
    suffix = target.project.removeprefix('kaori-dev-fresh-vscode-')
    candidates = [path for path in parent.iterdir() if re.fullmatch(suffix + r'[a-f0-9]{48}', path.name)]
    job.require(len(candidates) == 1, 'Existing deployment custody is not unique')
    custody = candidates[0]
    directory = custody / 'ssh-role-signing'
    for path in (custody, directory):
        info = path.lstat()
        job.require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o700 and path.resolve() == path,
                    'Existing signer custody unavailable')
    root, manifest_path = custody / 'root.key', directory / 'authority.json'
    for path in (root, manifest_path, directory / 'lethisa.pub', directory / 'super.pub',
                 directory / 'lethisa.key', directory / 'super.key'):
        _private_file(path)
    old, owner, checker = (manifest_path.read_bytes(), (directory / 'lethisa.pub').read_bytes(),
                           (directory / 'super.pub').read_bytes())
    packet = _canonical({
        'authority': base64.b64encode(old).decode('ascii'),
        'custodian': base64.b64encode(owner).decode('ascii'),
        'reviewer': base64.b64encode(checker).decode('ascii'),
    })
    volume = target.project + '-issuer-authority'
    job.require(job._docker('volume', 'inspect', '--format',
                            '{{.Driver}}|{{index .Labels "org.kaori.issuer-authority.project"}}', volume)
                == 'local|' + target.project, 'Published deployment signing root is missing')
    args = [
        *job._job('none'), '--interactive', '--workdir', '/workspace/kaori',
        '--mount', f'type=volume,source={volume},volume-nocopy,volume-subpath=root.pub,'
                   'target=/run/kaori/ssh-authority/root.pub,readonly',
    ]
    for name in ('app', 'scripts'):
        args.extend(['--mount', f'type=bind,source={job.ROOT / name},target=/workspace/kaori/{name},readonly'])
    payload = subprocess.run(
        ['docker', *args, target.image, '-B', '-m', 'scripts.devcontainer.portable_ssh_authority',
         'prepare-rebind', target.project, target.cluster],
        cwd=job.ROOT, input=packet, stdout=subprocess.PIPE, check=True, timeout=30,
    ).stdout
    job.require(0 < len(payload) <= 8192, 'Verified existing assignment could not be rebound')
    expected = 'REBIND ' + target.project
    print('Preserve the old signed assignment. Rebind only existing public role pins; no new key or credential.')
    job.require(input('Type ' + expected + ': ') == expected, 'SSH assignment rebind refused')
    job.require(job.resolve_target(target.project) == target and manifest_path.read_bytes() == old,
                'Existing target or assignment changed before rebind')
    with tempfile.NamedTemporaryFile(prefix='kaori-public-ssh-rebind-') as statement:
        statement.write(PURPOSE + payload)
        statement.flush()
        signature = _openssl('pkeyutl', '-sign', '-rawin', '-inkey', str(root), '-in', statement.name)
    job.require(len(signature) == 64, 'Existing deployment signature refused')
    envelope = _canonical({
        'authority': base64.b64encode(payload).decode('ascii'),
        'signature': base64.b64encode(signature).decode('ascii'),
    })
    backup = directory / ('authority.previous-' + hashlib.sha256(old).hexdigest() + '.json')
    try:
        _save(backup, old)
    except FileExistsError:
        _private_file(backup)
        job.require(backup.read_bytes() == old, 'Prior assignment archive conflicts')
    job.require(manifest_path.read_bytes() == old and job.resolve_target(target.project) == target,
                'Assignment or target changed before staging')
    _stage(target, _canonical({
        'authority': base64.b64encode(envelope).decode('ascii'),
        'custodian': base64.b64encode(owner).decode('ascii'),
        'reviewer': base64.b64encode(checker).decode('ascii'),
    }))
    print(job.check_authority(target))
    with tempfile.TemporaryDirectory(prefix='.rebind-', dir=directory) as tmp:
        candidate = Path(tmp) / 'authority.json'
        _save(candidate, envelope)
        job.require(manifest_path.read_bytes() == old, 'Existing assignment changed; preserve evidence')
        os.replace(candidate, manifest_path)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    print('PORTABLE_SSH_EXISTING_AUTHORITY_REBOUND=PASS; no key created or credential imported')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--rebind-existing', action='store_true')
    args = parser.parse_args()
    try:
        job.require(os.getuid() == os.getgid() == 1000 and all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)),
                    'Buka terminal privat X300 untuk memilih passphrase.')
        job.require(not os.environ.get('DOCKER_HOST') and
                    job._docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
                    == 'unix:///var/run/docker.sock', 'Expected the local Docker socket')
        print('Pendaftaran signer KAORI DEV. Jangan masukkan password OpenBao atau login KAORI.', flush=True)
        target = job.resolve_target(args.project)
        if args.rebind_existing:
            rebind_existing(target)
        else:
            commission(target)
        return 0
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        text = str(exc) if isinstance(exc, RuntimeError) else 'Pendaftaran berhenti; simpan custody yang sudah ada.'
        print(text, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
