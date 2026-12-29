"""Private source-review evidence alongside the existing terminal archive.

Only the existing exact owner UID1000 archive RW/RO mount and independently
installed native appointment are allowed. A source file records correlation
of an original consumption, not success, currentness or authority. The final
Plan reviewer must separately verify the terminal archive, full source
admission, current scope and remote closure. No new role or live registration.
"""

from __future__ import annotations

import fcntl
import os

from sqlalchemy import text

from app.extensions.db import db
from scripts.devcontainer import combined_terminal_review_archive_delivery as storage
from scripts.devcontainer.combined_source_review_archive import (
    MAX_SOURCE_ARCHIVE_BYTES,
    verify_source_review_archive,
)
from scripts.devcontainer.worker_authority_principals import read_protected_appointment


def _deny():
    return ValueError('Protected combined source review archive unavailable or unqualified')


def _name(p, binding):
    # Reuse exact verified project/connection and attempt path restrictions.
    return 'source-' + storage._name(p, binding).removeprefix('attempt-')


def _read(fd, name, *, readonly):
    return storage._read(fd, name, readonly=readonly, max_bytes=MAX_SOURCE_ARCHIVE_BYTES)


def _verify(wire, *, p, verified_native, binding, authority, targets, consumed_at, read_pins):
    """Bounded, rollback-only independent owner read under archive lock."""
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise _deny()

    def appointment():
        return read_protected_appointment(
            project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=verified_native
        )

    try:
        if appointment() != p:
            raise _deny()
        native = read_pins()
        if type(native) is not tuple or len(native) != 2:
            raise _deny()
        session.begin()
        session.execute(text("SET LOCAL lock_timeout = '5s'"))
        session.execute(text("SET LOCAL statement_timeout = '10s'"))
        args = dict(
            p=p,
            runtime_pins=native[0],
            roots=native[1],
            binding=binding,
            authority=authority,
            targets=targets,
            consumed_at=consumed_at,
        )
        result = verify_source_review_archive(wire, **args)
        if (
            read_pins() != native
            or appointment() != p
            or verify_source_review_archive(wire, **args) != result
            or appointment() != p
            or read_pins() != native
        ):
            raise _deny()
        return result
    finally:
        session.rollback()


def verify_protected_source_review_archive(*, p, verified_native, binding, authority, targets, consumed_at, read_pins):
    """Read exact source evidence only; independent terminal review remains required."""
    fd = None
    try:
        name = _name(p, binding)
        fd = storage._directory(p, 'reader')
        fcntl.flock(fd, fcntl.LOCK_SH)
        storage._check_no_pending(fd, name)
        wire = _read(fd, name, readonly=True)
        result = _verify(
            wire,
            p=p,
            verified_native=verified_native,
            binding=binding,
            authority=authority,
            targets=targets,
            consumed_at=consumed_at,
            read_pins=read_pins,
        )
        if _read(fd, name, readonly=True) != wire:
            raise _deny()
        storage._check_no_pending(fd, name)
        return result
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def publish_source_review_archive(wire, *, p, verified_native, binding, authority, targets, consumed_at, read_pins):
    """Create only after exact canonical original consumption proof; never overwrite.

    Intended for the protected owner after the attempt, outside its time
    budget. An uncertain or failed file write cannot turn a committed result
    into a new attempt. Preserve pending evidence and require reconciliation.
    """
    fd = None
    try:
        if type(wire) is not bytes or not 0 < len(wire) <= MAX_SOURCE_ARCHIVE_BYTES:
            raise _deny()
        args = dict(
            p=p,
            verified_native=verified_native,
            binding=binding,
            authority=authority,
            targets=targets,
            consumed_at=consumed_at,
            read_pins=read_pins,
        )
        name = _name(p, binding)
        fd = storage._directory(p, 'writer')
        fcntl.flock(fd, fcntl.LOCK_EX)
        storage._check_no_pending(fd, name)
        result = _verify(wire, **args)
        try:
            prior = _read(fd, name, readonly=False)
        except FileNotFoundError:
            prior = None
        if prior is not None:
            if prior != wire or _read(fd, name, readonly=False) != wire or _verify(wire, **args) != result:
                raise _deny()
            storage._check_no_pending(fd, name)
            return 'already-recorded'
        pending = storage._pending(name)
        temp = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=fd)
        with os.fdopen(temp, 'wb') as stream:
            stream.write(wire)
            stream.flush()
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
        if _verify(wire, **args) != result:
            raise _deny()
        os.link(pending, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.fsync(fd)
        os.unlink(pending, dir_fd=fd)
        os.fsync(fd)
        if _read(fd, name, readonly=False) != wire or _read(fd, name, readonly=False) != wire:
            raise _deny()
        storage._check_no_pending(fd, name)
        if _verify(wire, **args) != result:
            raise _deny()
        return 'published'
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
