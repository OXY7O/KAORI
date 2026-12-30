"""Fresh native installer public owner approval delivery.

Separate fixed root-owned writer/reader mounts and independently installed
public deployment pin. No signing key, native authority, App access,
provider registration or launch is accepted by this boundary.
"""

from __future__ import annotations

import fcntl
import os
import posixpath
import re
import stat
from pathlib import Path

from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_ports as ports
from scripts.devcontainer.issuer_receipt import _write_once_public_receipt

PARENT = Path('/run/kaori/fresh-custody-approval-parent')
WRITER = Path('/run/kaori/fresh-custody-approval-writer')
OWNER_PIN = Path('/run/kaori/fresh-custody-owner.pub')


def _deny():
    return ValueError('Fresh custody public approval delivery unqualified; preserve target')


def _issuer_volume(binding):
    if not cohort._binding_valid(binding):
        raise _deny()
    return binding.project + '-issuer-authority'


def installed_owner_pin_mount(binding):
    return (
        f'type=volume,source={_issuer_volume(binding)},volume-subpath=root.pub,volume-nocopy,'
        f'target={OWNER_PIN},readonly'
    )


def _parent_subpath(binding):
    if not cohort._binding_valid(binding):
        raise _deny()
    return ports.private_subpath(binding.project, 'combined-independent-witness/fresh-custody-approval')


def fresh_approval_parent_mount(binding):
    return f'type=volume,source={ports.VOLUME},volume-subpath={_parent_subpath(binding)},volume-nocopy,target={PARENT}'


def fresh_approval_writer_mount(value):
    return f'type=volume,source={ports.VOLUME},volume-subpath={ports._approval_subpath(value)},volume-nocopy,target={WRITER}'


def _mounted(target, volume, subpath, *, readonly, file, uid=0):
    suffix = '/volumes/' + volume + '/_data/' + subpath
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(target) or row[4].startswith(str(target) + '/'))
    ]
    mode, other = ('ro', 'rw') if readonly else ('rw', 'ro')
    info = target.lstat()
    if (
        len(rows) != 1
        or rows[0][4] != str(target)
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or mode not in rows[0][5].split(',')
        or other in rows[0][5].split(',')
        or target.resolve(strict=True) != target
        or info.st_uid != uid
        or not (stat.S_ISREG(info.st_mode) if file else stat.S_ISDIR(info.st_mode))
        or (stat.S_IMODE(info.st_mode) != 0o444 if file else info.st_mode & 0o022)
        or bool(os.statvfs(target).f_flag & os.ST_RDONLY) != readonly
    ):
        raise _deny()
    return info


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def read_installed_owner_pin(binding):
    """Read the exact deployment-installed public pin, not a receipt-chosen key."""
    volume = _issuer_volume(binding)
    initial = _mounted(OWNER_PIN, volume, 'root.pub', readonly=True, file=True)
    with os.fdopen(os.open(OWNER_PIN, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            _identity(info) != _identity(initial)
            or info.st_nlink != 1
            or info.st_size != 65
            or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        raw = stream.read(66)
        if re.fullmatch(rb'[a-f0-9]{64}\n', raw) is None or _identity(os.fstat(stream.fileno())) != _identity(info):
            raise _deny()
    if _identity(_mounted(OWNER_PIN, volume, 'root.pub', readonly=True, file=True)) != _identity(initial):
        raise _deny()
    return bytes.fromhex(raw[:-1].decode('ascii'))


def _open_parent(binding):
    if os.geteuid() != 0:
        raise _deny()
    initial = _mounted(PARENT, ports.VOLUME, _parent_subpath(binding), readonly=False, file=False, uid=1000)
    fd = os.open(PARENT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            (info.st_dev, info.st_ino) != (initial.st_dev, initial.st_ino)
            or info.st_uid != 1000
            or stat.S_IMODE(info.st_mode) != 0o700
            or os.fstatvfs(fd).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_approval(value, *, readonly):
    if not readonly and os.geteuid() != 0:
        raise _deny()
    target = ports.APPROVAL if readonly else WRITER
    initial = _mounted(target, ports.VOLUME, ports._approval_subpath(value), readonly=readonly, file=False)
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            (info.st_dev, info.st_ino) != (initial.st_dev, initial.st_ino)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY) != readonly
        ):
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_receipt(fd):
    with os.fdopen(
        os.open(ports.APPROVAL_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb'
    ) as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o444
            or info.st_nlink != 1
            or info.st_dev != os.fstat(fd).st_dev
            or not 0 < info.st_size <= ports.APPROVAL_LIMIT
        ):
            raise _deny()
        raw = stream.read(ports.APPROVAL_LIMIT + 1)
        if len(raw) != info.st_size or _identity(os.fstat(stream.fileno())) != _identity(info):
            raise _deny()
        return raw


def _read_intakes(binding):
    return tuple(ports._read_protected_intake(binding, i) for i in range(3))


def _prepare(binding, read_binding, clock):
    return cohort.prepare_fresh_custody_cohort(
        binding=binding,
        ports=cohort.FreshCustodyReadPorts(read_binding, lambda: _read_intakes(binding), clock, lambda: None),
    )


def _check(value, wire, key, *, read_binding, clock, fd, readonly):
    fresh = _prepare(value.binding, read_binding, clock)
    if (
        fresh.fingerprint != value.fingerprint
        or fresh.raw_intakes != value.raw_intakes
        or fresh.intakes != value.intakes
        or read_installed_owner_pin(value.binding) != key
    ):
        raise _deny()
    ports._qualify_approval(wire, value, key, clock())
    other = _open_approval(value, readonly=readonly)
    try:
        info, current = os.fstat(fd), os.fstat(other)
        if (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino):
            raise _deny()
    finally:
        os.close(other)
    if read_binding() != value.binding or read_installed_owner_pin(value.binding) != key:
        raise _deny()


def prepare_approval_generation(binding, wire, *, read_binding, clock):
    """Create only the exact approved generation in the narrow dedicated parent."""
    fd = None
    try:
        value = _prepare(binding, read_binding, clock)
        key = read_installed_owner_pin(binding)
        ports._qualify_approval(wire, value, key, clock())
        fd = _open_parent(binding)
        fcntl.flock(fd, fcntl.LOCK_EX)

        def check():
            fresh = _prepare(binding, read_binding, clock)
            if (
                fresh.fingerprint != value.fingerprint
                or fresh.raw_intakes != value.raw_intakes
                or fresh.intakes != value.intakes
                or read_installed_owner_pin(binding) != key
            ):
                raise _deny()
            ports._qualify_approval(wire, value, key, clock())
            other = _open_parent(binding)
            try:
                a, b = os.fstat(fd), os.fstat(other)
                if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
                    raise _deny()
            finally:
                os.close(other)

        check()
        if os.listdir(fd):
            raise _deny()
        os.mkdir(value.fingerprint, mode=0o755, dir_fd=fd)
        os.fsync(fd)
        created = os.open(value.fingerprint, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            info = os.fstat(created)
            if info.st_uid != 0 or info.st_mode & 0o022 or info.st_dev != os.fstat(fd).st_dev or os.listdir(created):
                raise _deny()
            os.fsync(created)
            check()
            after = os.stat(value.fingerprint, dir_fd=fd, follow_symlinks=False)
            if (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino) or os.listdir(fd) != [value.fingerprint]:
                raise _deny()
        finally:
            os.close(created)
        return value.fingerprint
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def publish_owner_approval(binding, wire, *, read_binding, clock):
    """Create the exact root-owned public receipt once; never overwrite/retry."""
    fd = None
    try:
        value = _prepare(binding, read_binding, clock)
        key = read_installed_owner_pin(binding)
        ports._qualify_approval(wire, value, key, clock())
        fd = _open_approval(value, readonly=False)
        fcntl.flock(fd, fcntl.LOCK_EX)

        def check():
            _check(value, wire, key, read_binding=read_binding, clock=clock, fd=fd, readonly=False)

        check()
        if os.listdir(fd):
            raise _deny()
        if _write_once_public_receipt(fd, ports.APPROVAL_FILE, wire, check) != wire:
            raise _deny()
        check()
        if os.listdir(fd) != [ports.APPROVAL_FILE] or _read_receipt(fd) != wire:
            raise _deny()
        return value.fingerprint
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def read_delivered_approval(binding, *, read_binding, clock):
    """Independent RO readback with exact pin, scope, current intakes and receipt."""
    fd = None
    try:
        value = _prepare(binding, read_binding, clock)
        key = read_installed_owner_pin(binding)
        fd = _open_approval(value, readonly=True)
        if os.listdir(fd) != [ports.APPROVAL_FILE]:
            raise _deny()
        wire = _read_receipt(fd)
        _check(value, wire, key, read_binding=read_binding, clock=clock, fd=fd, readonly=True)
        if os.listdir(fd) != [ports.APPROVAL_FILE] or _read_receipt(fd) != wire:
            raise _deny()
        ports._qualify_approval(wire, value, key, clock())
        return value.fingerprint
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
