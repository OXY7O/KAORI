"""Installer-only creation and exact reconciliation of two isolated role keys.

The protected installer must qualify the plan and installation authority
before invoking this helper inside its dedicated volume writer. No provider
token, signer key, private key export or application authority.
"""

from __future__ import annotations

import base64
import fcntl
import os
import re
import stat
from contextlib import contextmanager

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
from scripts.devcontainer.managed_ssh_evidence_plan import ManagedEvidencePlan


def _deny():
    return ValueError('Managed SSH role custody refused; preserve target.')


@contextmanager
def _dir(path, *, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise _deny()
        yield fd
    finally:
        os.close(fd)


def _identity(fd):
    handle = os.open('identity.pem', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= 8192
        ):
            raise _deny()
        raw = stream.read(8193)
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size != 3072:
        raise _deny()
    public = key.public_key()
    return {
        'public_der': base64.b64encode(
            public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        ).decode('ascii'),
        'public_sha256': _public_pin(public),
    }


def _create(fd):
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    raw = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    handle = os.open('identity.pem', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(handle, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)
    return _identity(fd)


def prepare_role_custody(project_directory, plan, *, allow_create=True):
    """Create absent-only exact scope; any partial/unknown state holds.

    Return only public DER and public pins, never private material. A later
    installer invocation must independently compare the signed permit and
    actual native readback before activation. No repair or rotation here.
    """
    try:
        if (
            type(allow_create) is not bool
            or type(plan) is not ManagedEvidencePlan
            or re.fullmatch(r'[a-f0-9]{64}', plan.fingerprint) is None
            or tuple(r.purpose for r in plan.roles) != ('sign', 'inspect')
        ):
            raise _deny()
        with _dir(project_directory) as project:
            if os.fstatvfs(project).f_flag & os.ST_RDONLY:
                raise _deny()
            if allow_create:
                try:
                    os.mkdir('managed-ssh-roles', mode=0o700, dir_fd=project)
                    os.fsync(project)
                except FileExistsError:
                    pass
            with _dir('managed-ssh-roles', parent=project) as roles:
                fcntl.flock(roles, fcntl.LOCK_EX if allow_create else fcntl.LOCK_SH)
                fresh = False
                if allow_create:
                    try:
                        os.mkdir(plan.fingerprint, mode=0o700, dir_fd=roles)
                        os.fsync(roles)
                        fresh = True
                    except FileExistsError:
                        pass
                with _dir(plan.fingerprint, parent=roles) as scope:
                    result = {}
                    if not fresh and set(os.listdir(scope)) != {'sign', 'inspect'}:
                        raise _deny()
                    for purpose in ('sign', 'inspect'):
                        if fresh:
                            os.mkdir(purpose, mode=0o700, dir_fd=scope)
                            os.fsync(scope)
                        with _dir(purpose, parent=scope) as directory:
                            if not fresh and set(os.listdir(directory)) != {'identity.pem'}:
                                raise _deny()
                            result[purpose] = _create(directory) if fresh else _identity(directory)
                    if result['sign']['public_sha256'] == result['inspect']['public_sha256']:
                        raise _deny()
                    return result
    except Exception:
        raise _deny() from None
