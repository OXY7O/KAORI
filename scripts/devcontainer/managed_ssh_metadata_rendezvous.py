"""Bounded public-only rendezvous for a single protected recovery ceremony."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.managed_issuer_host_controller import _directory_fd
from scripts.devcontainer.managed_issuer_protocol import canonical_statement

READY = 'kaori.local.managed_ssh_metadata.native_ready.v1'
CONTINUATION = 'kaori.local.managed_ssh_metadata.continue.v1'
WAIT_SECONDS = 240


def _deny():
    return ValueError('Managed SSH metadata rendezvous refused; preserve target.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _time(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(0) or result.isoformat() != value:
        raise _deny()
    return result


def ready_payload(session_ref, metadata_ref, plan_ref, *, now):
    if not all(_hex(v) for v in (session_ref, metadata_ref, plan_ref)) or now.utcoffset() != timedelta(0):
        raise _deny()
    return dict(
        schema=READY, session_ref=session_ref, metadata_ref=metadata_ref, plan_ref=plan_ref, ready_at=now.isoformat()
    )


def verify_ready(ready, session_ref, metadata_ref, plan_ref, *, now):
    try:
        issued = _time(ready['ready_at'])
        if (
            ready != ready_payload(session_ref, metadata_ref, plan_ref, now=issued)
            or not now - timedelta(seconds=60) <= issued <= now
        ):
            raise _deny()
        return ready
    except Exception:
        raise _deny() from None


def continuation_payload(ready, proof, count, *, collected_at, issuer_expiry, now, require_existing=False):
    try:
        ready_at = _time(ready['ready_at'])
        if (
            ready != ready_payload(ready['session_ref'], ready['metadata_ref'], ready['plan_ref'], now=ready_at)
            or type(proof) is not dict
            or type(require_existing) is not bool
            or type(count) is not int
            or not 0 < count <= 200
            or collected_at.utcoffset() != timedelta(0)
            or now.utcoffset() != timedelta(0)
            or not ready_at <= collected_at <= now < issuer_expiry
            or now - ready_at >= timedelta(seconds=WAIT_SECONDS)
        ):
            raise _deny()
        expires = min(ready_at + timedelta(seconds=WAIT_SECONDS), now + timedelta(minutes=3), issuer_expiry)
        return dict(
            schema=CONTINUATION,
            state='active',
            session_ref=ready['session_ref'],
            metadata_ref=ready['metadata_ref'],
            ready_ref=sha256(canonical_statement(ready)).hexdigest(),
            proof_ref=sha256(canonical_statement(proof)).hexdigest(),
            count=count,
            require_existing=require_existing,
            collected_at=collected_at.isoformat(),
            issued_at=now.isoformat(),
            expires_at=expires.isoformat(),
        )
    except Exception:
        raise _deny() from None


def verify_continuation(raw, pin, ready, proof, *, issuer_expiry, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 16384 or type(pin) is not bytes or len(pin) != 32:
            raise _deny()
        value = json.loads(raw)
        if (
            type(value) is not dict
            or set(value) != {'payload', 'signature'}
            or canonical_statement(value) != raw
            or not _hex(value['signature'], 128)
        ):
            raise _deny()
        body = value['payload']
        issued, expires, collected = (_time(body[k]) for k in ('issued_at', 'expires_at', 'collected_at'))
        if not issued <= now < expires or body != continuation_payload(
            ready,
            proof,
            body['count'],
            collected_at=collected,
            issuer_expiry=issuer_expiry,
            now=issued,
            require_existing=body['require_existing'],
        ):
            raise _deny()
        executable = shutil.which('openssl')
        if executable is None:
            raise _deny()
        with tempfile.TemporaryDirectory(prefix='kaori-metadata-continuation-') as temporary:
            directory = Path(temporary)
            (directory / 'pin.der').write_bytes(bytes.fromhex('302a300506032b6570032100') + pin)
            (directory / 'statement').write_bytes(canonical_statement(body))
            (directory / 'signature').write_bytes(bytes.fromhex(value['signature']))
            if subprocess.run(
                [
                    executable,
                    'pkeyutl',
                    '-verify',
                    '-pubin',
                    '-keyform',
                    'DER',
                    '-inkey',
                    str(directory / 'pin.der'),
                    '-rawin',
                    '-in',
                    str(directory / 'statement'),
                    '-sigfile',
                    str(directory / 'signature'),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=10,
            ).returncode:
                raise _deny()
        return body
    except Exception:
        raise _deny() from None


_FILES = {'metadata-ready.json', 'proof.json', 'abort.json', 'combined-readback.json', 'readback.json'}


def read_frame(directory, name, *, require_readonly=False):
    """Fixed public filenames; absence can be polled, unsafe content refuses."""
    if name not in _FILES:
        raise _deny()
    fd = _directory_fd(directory)
    try:
        if require_readonly and not os.fstatvfs(fd).f_flag & os.ST_RDONLY:
            raise _deny()
        try:
            handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            return None
        with os.fdopen(handle, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or not 0 < info.st_size <= 131072
            ):
                raise _deny()
            raw = stream.read(131073)
        value = json.loads(raw)
        if type(value) is not dict or canonical_statement(value) != raw:
            raise _deny()
        return value
    finally:
        os.close(fd)


def publish_frame(directory, name, value):
    """Atomic write-once publication, never overwrite or resume a prior frame."""
    if name not in _FILES or type(value) is not dict:
        raise _deny()
    raw = canonical_statement(value)
    if not 0 < len(raw) <= 131072:
        raise _deny()
    fd = _directory_fd(directory)
    stage = '.metadata-' + secrets.token_hex(16)
    try:
        if os.fstatvfs(fd).f_flag & os.ST_RDONLY:
            raise _deny()
        handle = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(stage, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.fsync(fd)
        finally:
            os.unlink(stage, dir_fd=fd)
    finally:
        os.close(fd)
