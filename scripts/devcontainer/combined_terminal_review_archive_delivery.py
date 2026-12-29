"""Private create-only terminal archive delivery; not installed or registered.

Only the existing installation-owned UID-1000 DB owner writer and separate RO owner reader may see
these topology-bearing proof bytes. Do not mount this into the web, signer or
passive worker. No external data, credential material, or new authorization.
A crash with a pending filename is an explicit HOLD, not automatic repair.
"""

from __future__ import annotations

import fcntl
import os
import posixpath
import stat
from pathlib import Path

from app.bootstrap.combined_terminal_review_archive import (
    MAX_ARCHIVE_BYTES,
    archive_request,
    prepare_terminal_archive,
    verify_terminal_archive,
)
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_installation_delivery import _file_identity
from scripts.devcontainer.portable_docker import VOLUME, private_subpath
from scripts.devcontainer.worker_authority_principals import appointment_fingerprint

READER = Path('/run/kaori/combined-terminal-review')
WRITER = Path('/run/kaori/combined-terminal-review-writer')


def _deny():
    return AutomationPilotDenied('Protected combined terminal archive mount or evidence refused')


def _subpath(p):
    appointment_fingerprint(p)
    return private_subpath(p.project, f'combined-terminal-review/{p.connection_id}')


def terminal_archive_mount(p, role):
    """Exact private volume for this connection; no public or arbitrary path."""
    if role not in ('reader', 'writer'):
        raise _deny()
    target = READER if role == 'reader' else WRITER
    mount = f'type=volume,source={VOLUME},volume-subpath={_subpath(p)},volume-nocopy,target={target}'
    return mount + ',readonly' if role == 'reader' else mount


def _directory(p, role):
    if role not in ('reader', 'writer') or os.geteuid() != 1000 or os.getegid() != 1000:
        raise _deny()
    target = READER if role == 'reader' else WRITER
    suffix = '/volumes/' + VOLUME + '/_data/' + _subpath(p)
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(target) or row[4].startswith(str(target) + '/'))
    ]
    required, forbidden = ('ro', 'rw') if role == 'reader' else ('rw', 'ro')
    if (
        len(rows) != 1
        or rows[0][4] != str(target)
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or required not in rows[0][5].split(',')
        or forbidden in rows[0][5].split(',')
        or target.resolve(strict=True) != target
    ):
        raise _deny()
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 1000
            or info.st_gid != 1000
            or stat.S_IMODE(info.st_mode) != 0o700
            or bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY) != (role == 'reader')
        ):
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def _name(p, binding):
    if (
        type(binding) is not CombinedTechnicalResultBinding
        or binding.connection_id != p.connection_id
        or not _digest(binding.attempt_nonce)
    ):
        raise _deny()
    binding.statement()
    return 'attempt-' + binding.attempt_nonce + '.json'


def _pending(name):
    return '.' + name + '.pending'


def _check_no_pending(fd, name):
    try:
        os.stat(_pending(name), dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise _deny()


def _read(fd, name, *, readonly, max_bytes=MAX_ARCHIVE_BYTES):
    src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(src, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 1000
            or info.st_gid != 1000
            or stat.S_IMODE(info.st_mode) != 0o400
            or info.st_nlink != 1
            or info.st_dev != os.fstat(fd).st_dev
            or not 0 < info.st_size <= max_bytes
            or bool(os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY) != readonly
        ):
            raise _deny()
        raw = stream.read(max_bytes + 1)
        if len(raw) != info.st_size or _file_identity(os.fstat(stream.fileno())) != _file_identity(info):
            raise _deny()
        return raw


def _current_wire(p, binding):
    fd = None
    try:
        name = _name(p, binding)
        fd = _directory(p, 'reader')
        fcntl.flock(fd, fcntl.LOCK_SH)
        _check_no_pending(fd, name)
        raw = _read(fd, name, readonly=True)
        if _read(fd, name, readonly=True) != raw:
            raise _deny()
        _check_no_pending(fd, name)
        return raw
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def read_protected_terminal_request(*, p, verified_native, binding, result_fingerprint, read_pins, clock):
    """Strict private request for the existing historical reviewer challenge.

    Not a canonical terminal receipt before fresh owner revalidation.
    """
    wire = _current_wire(p, binding)
    raw = archive_request(
        wire,
        p=p,
        verified_native=verified_native,
        binding=binding,
        result_fingerprint=result_fingerprint,
        read_pins=read_pins,
        clock=clock,
    )
    if _current_wire(p, binding) != wire:
        raise _deny()
    return raw


def verify_protected_terminal_archive(
    *, p, verified_native, binding, result_fingerprint, reviewer, nonce, read_pins, clock
):
    """Replay only canonical historical read from independently fixed RO mount."""
    wire = _current_wire(p, binding)
    result = verify_terminal_archive(
        wire,
        p=p,
        verified_native=verified_native,
        binding=binding,
        result_fingerprint=result_fingerprint,
        reviewer=reviewer,
        nonce=nonce,
        read_pins=read_pins,
        clock=clock,
    )
    if _current_wire(p, binding) != wire:
        raise _deny()
    return result


def publish_terminal_archive(
    raw, *, p, verified_native, binding, result_fingerprint, reviewer, nonce, read_pins, clock
):
    """Create once after canonical terminal read; never replace or retry unknown.

    Only the exact existing historical reviewer permission is used and no
    reviewer challenge, transport response, material selection or key is saved.
    """
    fd = None
    try:
        args = dict(
            p=p,
            verified_native=verified_native,
            binding=binding,
            result_fingerprint=result_fingerprint,
            reviewer=reviewer,
            nonce=nonce,
            read_pins=read_pins,
            clock=clock,
        )
        wire = prepare_terminal_archive(raw, **args)
        name = _name(p, binding)
        fd = _directory(p, 'writer')
        fcntl.flock(fd, fcntl.LOCK_EX)
        _check_no_pending(fd, name)
        try:
            previous = _read(fd, name, readonly=False)
        except FileNotFoundError:
            previous = None
        if previous is not None:
            if previous != wire or _read(fd, name, readonly=False) != wire:
                raise _deny()
            verify_terminal_archive(wire, **args)
            _check_no_pending(fd, name)
            return 'already-recorded'
        pending = _pending(name)
        temp = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=fd)
        with os.fdopen(temp, 'wb') as stream:
            stream.write(wire)
            stream.flush()
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
        # If verification, linking, or durability is uncertain, preserve the
        # pending marker; no automatic cleanup/retry against the same attempt.
        verify_terminal_archive(wire, **args)
        os.link(pending, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.fsync(fd)
        os.unlink(pending, dir_fd=fd)
        os.fsync(fd)
        if _read(fd, name, readonly=False) != wire or _read(fd, name, readonly=False) != wire:
            raise _deny()
        _check_no_pending(fd, name)
        verify_terminal_archive(wire, **args)
        return 'published'
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
