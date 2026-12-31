"""Public stage delivery and one-use claim primitives for fresh setup only.

No Docker, provider or application access. The integration must independently
bind both directory mounts, current installer process and guarded lifecycle
state before invoking these helpers, then recheck live currentness before any
mutation. A claim is a refusal-on-replay record, not an execution grant.
"""
from __future__ import annotations

import fcntl
import os
import stat
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_lifecycle_decision as decision
from scripts.devcontainer import fresh_native_custody_public as public

LIMIT = 4096


def _deny():
    return ValueError('Fresh stage delivery unqualified; preserve target without retry')


def _same_directory(path, fd):
    if path.resolve(strict=True) != path:
        raise _deny()
    actual, opened = path.lstat(), os.fstat(fd)
    if (
        not stat.S_ISDIR(actual.st_mode)
        or (actual.st_dev, actual.st_ino) != (opened.st_dev, opened.st_ino)
        or actual.st_uid != 1000
        or stat.S_IMODE(actual.st_mode) != 0o700
    ):
        raise _deny()


@contextmanager
def _locked(path):
    if type(path) is not Path and not isinstance(path, Path):
        raise _deny()
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _same_directory(path, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        _same_directory(path, fd)
        yield fd
        _same_directory(path, fd)
    finally:
        os.close(fd)


def _read(fd, name):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 1000
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or not 0 < before.st_size <= LIMIT
        ):
            raise _deny()
        raw = stream.read(LIMIT + 1)
        after = os.fstat(stream.fileno())
        observed = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if len(raw) != before.st_size or (
            before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns
        ) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns
        ) or (observed.st_dev, observed.st_ino) != (after.st_dev, after.st_ino):
            raise _deny()
        return raw


def _create(fd, name, raw):
    if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
        raise _deny()
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(handle, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)
    if _read(fd, name) != raw:
        raise _deny()


def _names(request, now):
    decision.approval_payload(request, now)
    return (
        request.stage + '.request.json',
        request.stage + '.approval.json',
        'fresh-lifecycle-' + request.stage + '.consumed.json',
    )


def refuse_stage(exchange: Path, stage: str) -> bool:
    """Refuse a pending stage, never revoke an already-delivered decision."""
    if stage not in decision.STAGES:
        raise _deny()
    try:
        with _locked(exchange) as fd:
            refused = stage + '.refused'
            if stage + '.approval.json' in os.listdir(fd):
                return False
            if refused in os.listdir(fd):
                if _read(fd, refused) != b'refused':
                    raise _deny()
            else:
                _create(fd, refused, b'refused')
            return True
    except Exception:
        raise _deny() from None


def _not_refused(fd, stage):
    if stage + '.refused' in os.listdir(fd):
        raise _deny()


def issue_request(exchange: Path, request: decision.StageRequest, *, now: datetime):
    try:
        req, approval, _ = _names(request, now)
        with _locked(exchange) as fd:
            _not_refused(fd, request.stage)
            if req in os.listdir(fd) or approval in os.listdir(fd):
                raise _deny()
            _create(fd, req, request.raw)
    except Exception:
        raise _deny() from None


def publish_approval(exchange: Path, request: decision.StageRequest, pin: bytes, wire: bytes, *, now: datetime):
    try:
        req, approval, _ = _names(request, now)
        decision.verify_approval(wire, pin, request=request, now=now)
        with _locked(exchange) as fd:
            _not_refused(fd, request.stage)
            if _read(fd, req) != request.raw:
                raise _deny()
            _create(fd, approval, wire)
            if _read(fd, req) != request.raw:
                raise _deny()
            decision.verify_approval(_read(fd, approval), pin, request=request, now=now)
    except Exception:
        raise _deny() from None


def consume_approval(exchange: Path, state: Path, request: decision.StageRequest, pin: bytes, *, now: datetime) -> str:
    try:
        req, approval, claim = _names(request, now)
        if exchange == state:
            raise _deny()
        with _locked(exchange) as fd, _locked(state) as protected:
            _not_refused(fd, request.stage)
            a, b = os.fstat(fd), os.fstat(protected)
            if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
                raise _deny()
            if _read(fd, req) != request.raw:
                raise _deny()
            wire = _read(fd, approval)
            decision.verify_approval(wire, pin, request=request, now=now)
            receipt = public.canonical({
                'schema': 'kaori.native_fresh_lifecycle.stage_consumption.v1',
                'stage': request.stage,
                'request_sha256': request.fingerprint,
                'approval_sha256': sha256(wire).hexdigest(),
                **public.FLAGS,
            })
            _create(protected, claim, receipt)
            if _read(fd, req) != request.raw or _read(fd, approval) != wire:
                raise _deny()
            if _read(protected, claim) != receipt:
                raise _deny()
            decision.verify_approval(wire, pin, request=request, now=now)
            return request.fingerprint
    except Exception:
        raise _deny() from None
