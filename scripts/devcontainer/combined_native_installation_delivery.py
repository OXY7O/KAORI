"""Create-only public package transport for the protected installation owner.

A generation is one file in its exact private volume subpath. The writer
has no signing identity and the reader has no writable mount. No mount
or service is started by this source-only contract.
"""

from __future__ import annotations

import fcntl
import os
import posixpath
import stat
from pathlib import Path

from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_installation_package import (
    _PACKAGE_LIMIT,
    NativeInstallationIntent,
    qualify_public_package,
)
from scripts.devcontainer.combined_native_witness_producer import _scope_valid
from scripts.devcontainer.issuer_receipt import _write_once_public_receipt
from scripts.devcontainer.portable_docker import VOLUME, private_subpath

_PATHS = {
    'reader': '/run/kaori/combined-native-installation-package',
    'writer': '/run/kaori/combined-native-installation-package-writer',
}
_FILE = 'package.json'


def _deny():
    return AutomationPilotDenied('Protected native installation package delivery refused')


def _subpath(intent):
    if (
        type(intent) is not NativeInstallationIntent
        or not _scope_valid(intent.scope)
        or not _digest(intent.fingerprint)
    ):
        raise _deny()
    return private_subpath(intent.scope.project, 'combined-independent-witness/installation/' + intent.fingerprint)


def package_mount(intent, role):
    if role not in _PATHS:
        raise _deny()
    mount = f'type=volume,source={VOLUME},volume-subpath={_subpath(intent)},volume-nocopy,target={_PATHS[role]}'
    return mount + ',readonly' if role == 'reader' else mount


def _open_directory(intent, role):
    if role not in _PATHS or role == 'writer' and os.geteuid() != 0:
        raise _deny()
    target = _PATHS[role]
    suffix = '/volumes/' + VOLUME + '/_data/' + _subpath(intent)
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == target or row[4].startswith(target + '/'))
    ]
    required, forbidden = ('ro', 'rw') if role == 'reader' else ('rw', 'ro')
    if (
        len(rows) != 1
        or rows[0][4] != target
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or required not in rows[0][5].split(',')
        or forbidden in rows[0][5].split(',')
    ):
        raise _deny()
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY) != (role == 'reader')
        ):
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def _file_identity(info):
    # Reading can legitimately update atime on a writable installation mount.
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _read_file(fd):
    file_fd = os.open(_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(file_fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o444
            or info.st_nlink != 1
            or info.st_dev != os.fstat(fd).st_dev
            or not 0 < info.st_size <= _PACKAGE_LIMIT
        ):
            raise _deny()
        raw = stream.read(_PACKAGE_LIMIT + 1)
        if len(raw) != info.st_size or _file_identity(os.fstat(stream.fileno())) != _file_identity(info):
            raise _deny()
        return raw


def install_public_package(wire, *, intent, expected_fingerprint, **ports):
    """Create once; preserve and refuse an uncertain or mismatched target."""
    fd = None
    try:

        def check():
            return qualify_public_package(wire, expected_fingerprint=expected_fingerprint, intent=intent, **ports)

        expected = check()
        fd = _open_directory(intent, 'writer')
        fcntl.flock(fd, fcntl.LOCK_EX)
        names = os.listdir(fd)
        if names:
            if names != [_FILE] or _read_file(fd) != wire:
                raise _deny()
            if check() != expected or _read_file(fd) != wire or os.listdir(fd) != [_FILE]:
                raise _deny()
            return 'already-recorded'
        if _write_once_public_receipt(fd, _FILE, wire, check) != wire:
            raise _deny()
        if os.listdir(fd) != [_FILE] or _read_file(fd) != wire or check() != expected:
            raise _deny()
        return 'published'
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def read_public_package(*, intent, expected_fingerprint, **ports):
    """Fixed read-only mount, two exact byte reads and independent qualification."""
    fd = None
    try:
        fd = _open_directory(intent, 'reader')
        if os.listdir(fd) != [_FILE]:
            raise _deny()
        wire = _read_file(fd)
        result = qualify_public_package(wire, expected_fingerprint=expected_fingerprint, intent=intent, **ports)
        if _read_file(fd) != wire or os.listdir(fd) != [_FILE]:
            raise _deny()
        return result
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
