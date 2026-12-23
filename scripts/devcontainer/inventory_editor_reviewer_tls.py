"""Prepare a reviewer-only loopback TLS leaf, without changing any trust store."""

from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import ssl
import stat
import subprocess
import tempfile
from pathlib import Path

from scripts.devcontainer.inventory_editor_reviewer_credential import _protected_directory

REVIEWER_HOST = 'reviewer.localhost'
CANONICAL_REVIEWER_HOST = 'localhost'


def _run(openssl: str, *args: str) -> bytes:
    result = subprocess.run(
        [openssl, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=15,
    )
    if result.returncode != 0:
        raise ValueError('Reviewer TLS certificate is not qualified.')
    return result.stdout


def _check(openssl: str, cert: Path, key: Path, *, host: str = REVIEWER_HOST) -> str:
    if host not in (REVIEWER_HOST, CANONICAL_REVIEWER_HOST):
        raise ValueError('Unqualified reviewer TLS hostname.')
    for file in (cert, key):
        info = file.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or not 0 < info.st_size <= 8192
        ):
            raise ValueError('Reviewer TLS file is not protected.')
    raw = str(cert)
    _run(openssl, 'x509', '-in', raw, '-noout', '-checkend', '86400')
    sans = _run(openssl, 'x509', '-in', raw, '-noout', '-ext', 'subjectAltName').decode('ascii').splitlines()
    if len(sans) != 2 or sans[1].strip() != f'DNS:{host}':
        raise ValueError('Reviewer TLS certificate covers a different hostname.')
    basic = _run(openssl, 'x509', '-in', raw, '-noout', '-ext', 'basicConstraints').decode('ascii').splitlines()
    if len(basic) != 2 or basic[1].strip() != 'CA:FALSE':
        raise ValueError('The reviewer TLS certificate must be an end-entity leaf.')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return hashlib.sha256(_run(openssl, 'x509', '-in', raw, '-outform', 'DER')).hexdigest()


def prepare_reviewer_tls(custody: Path, *, host: str = REVIEWER_HOST) -> str:
    """Initialize or re-verify the leaf only. Never replaces an older identity."""
    if host not in (REVIEWER_HOST, CANONICAL_REVIEWER_HOST):
        raise ValueError('Unqualified reviewer TLS hostname.')
    _protected_directory(custody)
    openssl = shutil.which('openssl')
    if openssl is None:
        raise ValueError('OpenSSL is required for reviewer TLS.')
    destination = custody / 'reviewer-tls'
    fd = os.open(custody / '.tls-lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError('Reviewer TLS lock is not protected.')
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not os.path.lexists(destination):
            with tempfile.TemporaryDirectory(prefix='.reviewer-tls-', dir=custody) as directory:
                staging = Path(directory) / 'identity'
                staging.mkdir(mode=0o700)
                cert, key = staging / 'tls.crt', staging / 'tls.key'
                _run(
                    openssl,
                    'req',
                    '-x509',
                    '-newkey',
                    'ec',
                    '-pkeyopt',
                    'ec_paramgen_curve:P-256',
                    '-noenc',
                    '-days',
                    '90',
                    '-subj',
                    f'/CN={host}',
                    '-addext',
                    f'subjectAltName=DNS:{host}',
                    '-addext',
                    'basicConstraints=critical,CA:FALSE',
                    '-addext',
                    'extendedKeyUsage=serverAuth',
                    '-keyout',
                    str(key),
                    '-out',
                    str(cert),
                )
                for path in (cert, key):
                    path.chmod(0o600)
                    with path.open('rb') as saved:
                        os.fsync(saved.fileno())
                _check(openssl, cert, key, host=host)
                staging.rename(destination)
        _protected_directory(destination)
        cert, key = destination / 'tls.crt', destination / 'tls.key'
        if not all(os.path.lexists(path) for path in (cert, key)):
            raise ValueError('Existing reviewer TLS identity is incomplete; preserve custody.')
        return _check(openssl, cert, key, host=host)
