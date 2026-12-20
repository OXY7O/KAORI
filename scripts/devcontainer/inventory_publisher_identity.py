"""Prepare one protected, deployment-local inventory publisher key; no enrollment."""

from __future__ import annotations

import argparse
import fcntl
import hmac
import os
import re
import runpy
import shutil
import stat
import subprocess
import tempfile
from hashlib import sha256
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
_SCOPE = """
from contextlib import redirect_stdout
import sys
with redirect_stdout(sys.stderr):
    from run import app
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
with app.app_context():
    store = OpenBaoInstance.query.filter_by(ownership="internal", internal_slot="bundled",
                                             endpoint="https://secret-store:8200").one()
    connection = IntegrationInstance.query.filter_by(id=int(sys.argv[1])).one()
    if not is_source_only_inventory_preparation(connection):
        raise SystemExit("ineligible connection")
    print(store.cluster_id)
"""


def _private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('Publisher identity directory is not private.')


def _checked_file(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or not 0 < info.st_size <= 8192
    ):
        raise ValueError('Publisher identity file is not protected.')


def _openssl(executable: str, *args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(
        [executable, *args],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=30,
        env={**os.environ, 'LC_ALL': 'C'},
    )
    if result.returncode != 0:
        raise ValueError('Publisher identity operation failed.')
    return result.stdout


def ensure_publisher_identity(custody: Path) -> bytes:
    """Generate once, never replace an existing private key, return public PEM only."""
    _private_directory(custody)
    private, public = custody / 'publisher.pem', custody / 'publisher.pub'
    executable = shutil.which('openssl')
    if executable is None:
        raise ValueError('OpenSSL is required.')
    fd = os.open(custody / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError('Publisher identity lock is not protected.')
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix='.publisher-', dir=custody) as temp:
            staged = Path(temp)
            if not os.path.lexists(private):
                if os.path.lexists(public):
                    raise ValueError('Publisher public key exists without original private key.')
                new_key = staged / 'publisher.pem'
                _openssl(
                    executable, 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072', '-out', str(new_key)
                )
                new_key.chmod(0o600)
                with new_key.open('rb') as stream:
                    os.fsync(stream.fileno())
                os.link(new_key, private)
                new_key.unlink()
            _checked_file(private)
            pem = _openssl(executable, 'pkey', '-in', str(private), '-pubout')
            checked = _openssl(executable, 'rsa', '-pubin', '-text', '-noout', data=pem)
            if not pem.startswith(b'-----BEGIN PUBLIC KEY-----\n') or not checked.startswith(
                b'Public-Key: (3072 bit)\n'
            ):
                raise ValueError('Publisher identity requires an RSA-3072 public key.')
            if not os.path.lexists(public):
                new_public = staged / 'publisher.pub'
                fd = os.open(new_public, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(pem)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(new_public, public)
                new_public.unlink()
            _checked_file(public)
            if not hmac.compare_digest(public.read_bytes(), pem):
                raise ValueError('Publisher public key does not match original custody.')
            directory_fd = os.open(custody, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            return pem


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--connection', type=int, required=True)
    parser.add_argument('--public-pem', action='store_true')
    args = parser.parse_args()
    if os.name != 'posix' or not 1 <= args.connection <= 2_147_483_647:
        raise SystemExit('Existing local WSL/Linux connection required.')
    try:
        host = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        context, _, identity, _ = host['preflight']()
        project = 'kaori-dev-fresh-vscode-' + identity[:16]
        prefix = ['docker', '--context', context]
        workspace = subprocess.check_output(
            [
                *prefix,
                'ps',
                '--no-trunc',
                '-q',
                '--filter',
                'label=com.docker.compose.project=' + project,
                '--filter',
                'label=com.docker.compose.service=workspace',
            ],
            text=True,
            timeout=15,
        ).strip()
        if re.fullmatch(r'[a-f0-9]{64}', workspace) is None:
            raise ValueError('Exact running workspace unavailable.')
        cluster = subprocess.check_output(
            [
                *prefix,
                'exec',
                '--user',
                '1000:1000',
                '--workdir',
                '/workspace/kaori',
                workspace,
                'python',
                '-B',
                '-c',
                _SCOPE,
                str(args.connection),
            ],
            text=True,
            timeout=30,
            stderr=subprocess.DEVNULL,
        ).strip()
        if str(UUID(cluster)) != cluster:
            raise ValueError('Exact OpenBao cluster unavailable.')
        parent = Path.home() / '.kaori-publisher-identities'
        for directory in (parent, parent / identity, parent / identity / cluster):
            _private_directory(directory)
        pem = ensure_publisher_identity(parent / identity / cluster / str(args.connection))
        if args.public_pem:
            print(pem.decode('ascii'), end='')
        else:
            print('PUBLISHER_IDENTITY_PREPARED=PASS; PUBLIC_PEM_SHA256=' + sha256(pem).hexdigest())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        raise SystemExit('Publisher identity preparation failed; preserve existing custody.') from None


if __name__ == '__main__':
    main()
