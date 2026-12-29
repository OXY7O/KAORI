"""Protected create-only per-attempt public v4 authority publication.

No provider signer, secret material, database credentials or actual native
writer registration. A distinct appointed reviewer authorizes only an exact
current committed owner readback. Ambiguous publication requires reconciliation;
never overwrite, delete or retry a used reservation.
"""

from __future__ import annotations

import os
import posixpath
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.portable_docker import PROJECT, VOLUME, private_subpath
from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    appointment_fingerprint,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_combined_technical_authority import (
    MountedCombinedAuthority,
    combined_authority_files,
    decode_mounted_combined_authority,
)

_DEST = Path('/run/kaori/combined-authority-writer')
_NAMES = ('authority.json', 'measurement.json', 'intent.json')
ReadCurrent = Callable[[], MountedCombinedAuthority | None]


@dataclass(frozen=True, slots=True)
class CombinedPublicationOutcome:
    status: str
    files_fingerprint: str | None = None


def _deny():
    return ValueError('Combined public authority publication refused; preserve attempt')


def _readback_ref(p: PrincipalAppointment, value: MountedCombinedAuthority, files: tuple[bytes, bytes, bytes]) -> str:
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_authority_delivery.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'binding': value.binding.statement(),
                'consumption_fingerprint': value.attempt.consumption_fingerprint,
                'task_id': value.reservation.task_id,
                'launch_nonce': value.reservation.nonce,
                'files': {name: sha256(raw).hexdigest() for name, raw in zip(_NAMES, files, strict=True)},
                'expires_at': value.attempt.consumed.expires_at.isoformat(),
                'execution_authorized': False,
            }
        )
    ).hexdigest()


def _qualify(p, pins, roots, value, files, read_current, now) -> bool:
    try:
        return (
            type(value) is MountedCombinedAuthority
            and value.binding.connection_id == p.connection_id
            and all(type(raw) is bytes and 0 < len(raw) <= 16384 for raw in files)
            and decode_mounted_combined_authority(
                *files, p=p, runtime_pins=pins, roots=roots, reservation=value.reservation, now=now
            )
            == value
            and read_current() == value
        )
    except Exception:
        return False


def authorize_combined_publication(
    p: PrincipalAppointment,
    pins: RuntimeAuthorityPins,
    roots: tuple[bytes, bytes, bytes],
    value: MountedCombinedAuthority,
    reviewer: Ed25519PrivateKey,
    *,
    nonce: str,
    now: datetime,
    read_current: ReadCurrent,
) -> RoleProof | None:
    try:
        files = combined_authority_files(value)
        if reviewer.public_key().public_bytes_raw() != p.reviewer_key or not _qualify(
            p, pins, roots, value, files, read_current, now
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='authorize-delivery',
            content_ref=_readback_ref(p, value, files),
            nonce=nonce,
            issued_at=now,
            expires_at=min(now + timedelta(seconds=30), value.attempt.consumed.expires_at),
        )
        return RoleProof(statement, reviewer.sign(statement), nonce)
    except Exception:
        return None


def _writer_mount(project: str) -> bool:
    if os.geteuid() != 0 or type(project) is not str or PROJECT.fullmatch(project) is None:
        return False
    suffix = '/volumes/' + VOLUME + '/_data/' + private_subpath(project, 'worker-combined-technical/attempts')
    rows = [
        f
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(f := line.split()) > 8 and f[4] == str(_DEST)
    ]
    return (
        len(rows) == 1
        and rows[0][3].endswith(suffix)
        and posixpath.normpath(rows[0][3]) == rows[0][3]
        and 'rw' in rows[0][5].split(',')
        and 'ro' not in rows[0][5].split(',')
    )


def _open_dir(name, *, dir_fd=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        os.close(fd)
        raise _deny()
    return fd


def _file_readback(fd, name, expected):
    f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(f, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o644
            or info.st_nlink != 1
            or info.st_size != len(expected)
            or stream.read(16385) != expected
        ):
            raise _deny()
        end = os.fstat(stream.fileno())
        if (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        ) != (
            end.st_dev,
            end.st_ino,
            end.st_mode,
            end.st_uid,
            end.st_gid,
            end.st_nlink,
            end.st_size,
            end.st_mtime_ns,
            end.st_ctime_ns,
        ):
            raise _deny()


def publish_combined_authority(
    p: PrincipalAppointment,
    pins: RuntimeAuthorityPins,
    roots: tuple[bytes, bytes, bytes],
    value: MountedCombinedAuthority,
    proof: RoleProof,
    *,
    nonce: str,
    clock: Callable[[], datetime],
    read_current: ReadCurrent,
) -> CombinedPublicationOutcome:
    """Atomic visibility of immutable public receipt bundle under exact attempt subpath."""
    base = attempt = staged = None
    reserved = False
    published = False
    ref = None
    try:
        files = combined_authority_files(value)
        ref = _readback_ref(p, value, files)

        def current():
            now = clock()
            return (
                type(proof) is RoleProof
                and proof.nonce == nonce
                and _qualify(p, pins, roots, value, files, read_current, now)
                and verify_role_proof(
                    p,
                    proof.statement,
                    proof.signature,
                    role='reviewer',
                    operation='authorize-delivery',
                    content_ref=ref,
                    nonce=nonce,
                    now=now,
                )
            )

        if not _writer_mount(p.project) or not current():
            return CombinedPublicationOutcome('refused')
        base = _open_dir(str(_DEST))
        if os.fstatvfs(base).f_flag & os.ST_RDONLY:
            return CombinedPublicationOutcome('refused')
        # mkdir is a reservation CAS. Never re-open a previous attempt as writer.
        try:
            os.mkdir(value.reservation.nonce, 0o755, dir_fd=base)
        except FileExistsError:
            return CombinedPublicationOutcome('reconciliation_required', ref)
        reserved = True
        attempt = _open_dir(value.reservation.nonce, dir_fd=base)
        os.fchmod(attempt, 0o755)
        os.mkdir('.staged', 0o755, dir_fd=attempt)
        staged = _open_dir('.staged', dir_fd=attempt)
        os.fchmod(staged, 0o755)
        for name, raw in zip(_NAMES, files, strict=True):
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=staged)
            with os.fdopen(fd, 'wb') as stream:
                os.fchmod(stream.fileno(), 0o644)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            _file_readback(staged, name, raw)
        os.fsync(staged)
        if not current():
            raise _deny()
        os.rename('.staged', 'authority', src_dir_fd=attempt, dst_dir_fd=attempt)
        published = True
        os.fsync(attempt)
        os.fsync(base)
        for name, raw in zip(_NAMES, files, strict=True):
            _file_readback(staged, name, raw)
        if not current():
            return CombinedPublicationOutcome('published_unverified', ref)
        return CombinedPublicationOutcome('published', ref)
    except Exception:
        return CombinedPublicationOutcome(
            'published_unverified' if published else 'reconciliation_required' if reserved else 'refused', ref
        )
    finally:
        for fd in (staged, attempt, base):
            if fd is not None:
                os.close(fd)
