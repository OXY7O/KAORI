"""Fixed native v4 decision roles with explicit independent mount boundaries.

No live registration. Observer/reviewer have no network or custody key;
admission/transition see one exact protected workload identity and no DB or
reviewer key. All roles re-read their own independent public appointment.
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
from pathlib import Path

from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    valid_reservation,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_combined_technical_decision_transport import (
    ready,
    serve_measurement,
    serve_reviewer,
    serve_signer,
)

ROLES = ('measurement', 'reviewer', 'admission', 'transition')
NONCE_LABEL = 'kaori.combined.decision-nonce'
ROLE_LABEL = 'kaori.combined.decision-role'


def _deny():
    return ValueError('Protected combined native decision role refused')


def decision_role_args(bound, reservation, request_fingerprint, role, *, release_digest=None):
    from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, RUNTIME_RELATIVE, _binding, _job, _mount

    if (
        type(bound) is not BoundLedger
        or not valid_reservation(reservation)
        or not _digest(request_fingerprint)
        or role not in ROLES
        or (role == 'measurement' and not _digest(release_digest))
        or (role != 'measurement' and release_digest is not None)
    ):
        raise _deny()
    _binding(bound.project, bound.cluster, bound.source, bound.image)
    _binding(bound.project, bound.cluster, bound.native_source, bound.image)
    signer = role in ('admission', 'transition')
    args = _job(bound.project, bound.checkout, network=bound.project + '_default' if signer else 'none')
    args[0] = 'create'
    args.remove('--rm')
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
    ]
    if role == 'measurement':
        from scripts.devcontainer.worker_combined_technical_public_release import release_mounts

        args += release_mounts(bound.project, reservation.nonce)
    if signer:
        args += [
            '--mount',
            _mount(bound.project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
            '--mount',
            _mount(
                bound.project,
                RUNTIME_RELATIVE + '/identities/' + role + '.pem',
                '/run/kaori/worker-authority-custody/' + role + '.pem',
            ),
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        ]
    else:
        identity = 'observer' if role == 'measurement' else 'reviewer'
        args += [
            '--mount',
            _mount(
                bound.project,
                'worker-deployment-principals/' + identity + '/identity.pem',
                '/run/kaori/principal-role/identity.pem',
            ),
        ]
    return [
        *args,
        bound.image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_combined_technical_decision_role',
        role,
        bound.project,
        str(bound.connection_id),
        reservation.task_id,
        reservation.nonce,
        request_fingerprint,
        *([release_digest] if role == 'measurement' else []),
    ]


def qualify_decision_role(
    bound, reservation, request_fingerprint, role, identifier, image_env, row, *, phase, release_digest=None
):
    from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role

    try:
        args = decision_role_args(bound, reservation, request_fingerprint, role, release_digest=release_digest)
        return _qualify_fixed_role(bound.image, args, identifier, image_env, row, phase=phase)
    except Exception:
        return False


def main():
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
    from scripts.devcontainer.worker_combined_technical_public_release import mounted_release_matches
    from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context, _role_key

    if len(sys.argv) not in (7, 8) or os.geteuid() != 1000 or os.getegid() != 1000 or _DB.exists():
        raise _deny()
    role, project, connection, task, nonce, request_fp = sys.argv[1:7]
    release_digest = sys.argv[7] if len(sys.argv) == 8 else None
    if (
        role not in ROLES
        or re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None
        or (role == 'measurement' and not mounted_release_matches(release_digest))
        or (role != 'measurement' and release_digest is not None)
    ):
        raise _deny()
    reservation = CombinedLaunchReservation(task, nonce)
    scope = {'request_fingerprint': request_fp}
    ready(reservation, scope, role)
    signer = role in ('admission', 'transition')
    if _KEY.exists() == signer:
        raise _deny()
    if any(
        Path('/run/kaori/worker-authority-custody/' + purpose + '.pem').exists() != (signer and purpose == role)
        for purpose in ('review', 'measurement', 'admission', 'transition')
    ):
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
        '/run/kaori/worker-authority-custody/' + role + '.pem' if signer else str(_KEY),
    ):
        if not os.statvfs(path).f_flag & os.ST_RDONLY:
            raise _deny()
    raw = _read_public('intake.json')
    intake = json.loads(raw)
    if intake['project'] != project:
        raise _deny()

    def bound():
        return _context(project, intake['cluster'], intake['source'], intake['image'], int(connection))

    p, native = bound()
    pins = read_native_owner_pins(p, intake['image'])
    if pins is None:
        raise _deny()

    def current():
        return (
            _read_public('intake.json') == raw
            and bound() == (p, native)
            and read_native_owner_pins(p, intake['image']) == pins
            and (role != 'measurement' or mounted_release_matches(release_digest))
        )

    signal.alarm(180)
    if role == 'measurement':
        from scripts.devcontainer.worker_authority_observation import read_worker_release, selected_ee_release

        serve_measurement(
            p,
            *pins,
            reservation,
            scope,
            _role_key(),
            sys.stdin.buffer,
            sys.stdout.buffer,
            binding_current=current,
            hold_terminal=True,
            require_pair=True,
            release=read_worker_release(Path('/workspace/kaori')),
            selected=selected_ee_release(),
        )
    elif role == 'reviewer':
        serve_reviewer(
            p,
            *pins,
            reservation,
            scope,
            _role_key(),
            sys.stdin.buffer,
            sys.stdout.buffer,
            binding_current=current,
            hold_terminal=True,
        )
    else:
        serve_signer(
            p,
            *pins,
            reservation,
            scope,
            role,
            sys.stdin.buffer,
            sys.stdout.buffer,
            binding_current=current,
            hold_terminal=True,
        )


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected combined native decision role refused; preserve attempt.') from None
