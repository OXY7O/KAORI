"""Fixed public authority writer and independent readback roles.

Only the writer has root DAC_OVERRIDE and one fixed writable attempts parent.
The separate nonroot reader receives the same parent readonly, derives the
exact nonce directory, and accepts no path or receipt bytes from its caller.
No DB, provider, signer, host access or live launch registration.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import signal
import stat
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    valid_reservation,
)
from app.infrastructure_automation.remote_combined_technical_transport import _obj
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_combined_technical_authority import decode_mounted_combined_authority
from scripts.devcontainer.worker_combined_technical_writer_transport import (
    _line,
    _send,
    finished,
    publication_wire,
    serve_writer,
)

ROLES = ('writer', 'readback')
NONCE_LABEL = 'kaori.combined.publication-nonce'
ROLE_LABEL = 'kaori.combined.publication-role'
_READBACK = Path('/run/kaori/combined-authority-readback')
_NAMES = ('authority.json', 'measurement.json', 'intent.json')


def _deny():
    return ValueError('Protected combined public publication role refused')


def publication_role_args(bound, reservation, role):
    from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, RUNTIME_RELATIVE, _binding, _job, _mount

    if type(bound) is not BoundLedger or not valid_reservation(reservation) or role not in ROLES:
        raise _deny()
    _binding(bound.project, bound.cluster, bound.source, bound.image)
    _binding(bound.project, bound.cluster, bound.native_source, bound.image)
    args = _job(bound.project, bound.checkout, network='none')
    args[0] = 'create'
    args.remove('--rm')
    writer = role == 'writer'
    if writer:
        args[args.index('--user') + 1] = '0:0'
        args += ['--cap-add', 'DAC_OVERRIDE']
    args += [
        '--interactive',
        '--tmpfs',
        '/tmp:rw,nosuid,nodev,size=64m',
        '--no-healthcheck',
        '--pids-limit',
        '64',
        '--ipc',
        'none',
        '--label',
        ROLE_LABEL + '=' + role,
        '--label',
        NONCE_LABEL + '=' + reservation.nonce,
    ]
    for relative, mount in ((RELATIVE, 'worker-attachment-input'), (RUNTIME_RELATIVE, 'runtime-authority-input')):
        for name, path in (('intake.json', 'intake.json'), ('output/public-pins.json', 'public-pins.json')):
            args += ['--mount', _mount(bound.project, relative + '/' + name, '/run/kaori/' + mount + '/' + path)]
    args += [
        '--mount',
        _mount(bound.project, 'worker-deployment-principals/registration', '/run/kaori/worker-deployment-principals'),
        '--mount',
        f'type=volume,source={bound.project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy,readonly',
        '--mount',
        _mount(
            bound.project,
            'worker-combined-technical/attempts',
            '/run/kaori/combined-authority-' + role,
            read_only=not writer,
        ),
    ]
    return [
        *args,
        bound.image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_combined_technical_publication_role',
        role,
        bound.project,
        str(bound.connection_id),
        reservation.task_id,
        reservation.nonce,
    ]


def qualify_publication_role(bound, reservation, role, identifier, image_env, row, *, phase):
    from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role

    try:
        return _qualify_fixed_role(
            bound.image,
            publication_role_args(bound, reservation, role),
            identifier,
            image_env,
            row,
            phase=phase,
            publication_writer=role == 'writer',
        )
    except Exception:
        return False


def _readonly_mount(project):
    from scripts.devcontainer.portable_docker import PROJECT, VOLUME, private_subpath

    if os.geteuid() != 1000 or PROJECT.fullmatch(project) is None:
        return False
    suffix = '/volumes/' + VOLUME + '/_data/' + private_subpath(project, 'worker-combined-technical/attempts')
    rows = [
        f
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(f := line.split()) > 8 and f[4] == str(_READBACK)
    ]
    return (
        len(rows) == 1
        and rows[0][3].endswith(suffix)
        and posixpath.normpath(rows[0][3]) == rows[0][3]
        and 'ro' in rows[0][5].split(',')
        and 'rw' not in rows[0][5].split(',')
    )


def _open_ro(name, *, dir_fd=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    info = os.fstat(fd)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or not os.fstatvfs(fd).f_flag & os.ST_RDONLY
    ):
        os.close(fd)
        raise _deny()
    return fd


def _read_files(fd):
    if set(os.listdir(fd)) != set(_NAMES):
        raise _deny()
    files = []
    for name in _NAMES:
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(f, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o644
                or info.st_nlink != 1
                or not 0 < info.st_size <= 16384
                or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
            ):
                raise _deny()
            data = stream.read(16385)
            if len(data) != info.st_size or os.fstat(stream.fileno()) != info:
                raise _deny()
            files.append(data)
    return tuple(files)


def read_publication(p, pins, roots, reservation, *, now):
    base = attempt = authority = None
    try:
        if not valid_reservation(reservation) or not _readonly_mount(p.project):
            return None
        base = _open_ro(str(_READBACK))
        attempt = _open_ro(reservation.nonce, dir_fd=base)
        if set(os.listdir(attempt)) != {'authority'}:
            return None
        authority = _open_ro('authority', dir_fd=attempt)
        files = _read_files(authority)
        value = decode_mounted_combined_authority(
            *files, p=p, runtime_pins=pins, roots=roots, reservation=reservation, now=now
        )
        return value if value is not None and _read_files(authority) == files else None
    except Exception:
        return None
    finally:
        for fd in (authority, attempt, base):
            if fd is not None:
                os.close(fd)


def readback_ready(reservation):
    return canonical_statement(
        {'schema': 'kaori.automation.combined_publication_readback_ready.v1', 'reservation': asdict(reservation)}
    )


def readback_request(value):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_publication_readback_request.v1',
            'reservation': asdict(value.reservation),
            'context_sha256': sha256(publication_wire(value)).hexdigest(),
        }
    )


def serve_readback(
    p,
    pins,
    roots,
    reservation,
    reader,
    writer,
    *,
    binding_current,
    clock=lambda: datetime.now(UTC),
    hold_terminal=False,
):
    if not binding_current():
        raise _deny()
    _send(writer, readback_ready(reservation))
    raw = _line(reader)
    if raw == canonical_statement({'finish': asdict(reservation)}):
        _send(writer, finished(reservation, 'readback'))
        return
    row = _obj(
        raw,
        {'reservation', 'context_sha256'},
        limit=4096,
        schema='kaori.automation.combined_publication_readback_request.v1',
    )
    value = read_publication(p, pins, roots, reservation, now=clock())
    if (
        value is None
        or readback_request(value) != raw
        or row['reservation'] != asdict(reservation)
        or not binding_current()
    ):
        raise _deny()
    _send(writer, publication_wire(value))
    if hold_terminal:
        if _line(reader) != canonical_statement({'finish': asdict(reservation)}):
            raise _deny()
        _send(writer, finished(reservation, 'readback'))


def main():
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
    from scripts.devcontainer.worker_combined_technical_writer import _writer_mount
    from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context

    if (
        len(sys.argv) != 6
        or _DB.exists()
        or _KEY.exists()
        or any(
            Path('/run/kaori/worker-authority-custody/' + k + '.pem').exists()
            for k in ('review', 'measurement', 'admission', 'transition')
        )
    ):
        raise _deny()
    role, project, connection, task, nonce = sys.argv[1:]
    if role not in ROLES or re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None:
        raise _deny()
    writer = role == 'writer'
    if os.geteuid() != (0 if writer else 1000) or os.getegid() != (0 if writer else 1000):
        raise _deny()
    reservation = CombinedLaunchReservation(task, nonce)
    if not valid_reservation(reservation) or not (_writer_mount(project) if writer else _readonly_mount(project)):
        raise _deny()
    for path in (
        '/workspace/kaori/app',
        '/workspace/kaori/scripts',
        '/run/kaori/automation-worker-authority',
        '/run/kaori/worker-deployment-principals/appointment.json',
        '/run/kaori/worker-attachment-input/intake.json',
        '/run/kaori/worker-attachment-input/public-pins.json',
        '/run/kaori/runtime-authority-input/intake.json',
        '/run/kaori/runtime-authority-input/public-pins.json',
    ):
        if not os.statvfs(path).f_flag & os.ST_RDONLY:
            raise _deny()
    raw = _read_public('intake.json')
    intake = json.loads(raw)
    if intake['project'] != project:
        raise _deny()

    def bound():
        return _context(project, intake['cluster'], intake['source'], intake['image'], int(connection), writer=writer)

    p, native = bound()
    pins = read_native_owner_pins(p, intake['image'])
    if pins is None:
        raise _deny()

    def current():
        return (
            _read_public('intake.json') == raw
            and bound() == (p, native)
            and read_native_owner_pins(p, intake['image']) == pins
            and (_writer_mount(project) if writer else _readonly_mount(project))
        )

    signal.alarm(180)
    target = serve_writer if writer else serve_readback
    target(p, *pins, reservation, sys.stdin.buffer, sys.stdout.buffer, binding_current=current, hold_terminal=True)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected combined public publication role refused; preserve attempt.') from None
