"""Fixed prewarmed observer role and independently inspected host client."""

from __future__ import annotations

import json
import os
import re
import signal
import sys
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    valid_reservation,
    verify_lifecycle_observation,
)
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_combined_technical_lifecycle_observer import (
    MAX_FRAME,
    created_wire,
    decode_observation,
    finished,
    ready,
    removed_wire,
    serve,
)
from scripts.devcontainer.worker_combined_technical_material_transport import read_broker_public_pin
from scripts.devcontainer.worker_combined_technical_prepared_group import (
    PreparedCombinedRoleGroup,
    _deny,
)
from scripts.devcontainer.worker_result_process import ResultPipe

ROLE_LABEL = 'kaori.combined.lifecycle-role'
NONCE_LABEL = 'kaori.combined.lifecycle-nonce'


def lifecycle_role_args(bound, reservation, *, broker_pin, gate_image):
    from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, RUNTIME_RELATIVE, _binding, _job, _mount

    if type(bound) is not BoundLedger or not valid_reservation(reservation):
        raise _deny()
    ready(reservation, bound.checkout, broker_pin, gate_image)
    _binding(bound.project, bound.cluster, bound.source, bound.image)
    _binding(bound.project, bound.cluster, bound.native_source, bound.image)
    args = _job(bound.project, bound.checkout, network='none')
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
        ROLE_LABEL + '=observer',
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
        _mount(
            bound.project,
            'worker-deployment-principals/observer/identity.pem',
            '/run/kaori/principal-role/identity.pem',
        ),
        '--mount',
        _mount(bound.project, 'ssh-material-broker/public.pem', '/run/kaori/combined-broker-public/public.pem'),
        '--mount',
        _mount(bound.project, 'ssh-material-broker/public-pin', '/run/kaori/combined-broker-public/public-pin'),
        '--mount',
        f'type=volume,source={bound.project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy,readonly',
    ]
    return [
        *args,
        bound.image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_combined_technical_lifecycle_role',
        bound.project,
        str(bound.connection_id),
        reservation.task_id,
        reservation.nonce,
        bound.checkout,
        broker_pin,
        gate_image,
    ]


def qualify_lifecycle_role(bound, reservation, identifier, image_env, row, *, broker_pin, gate_image, phase):
    from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role

    try:
        return _qualify_fixed_role(
            bound.image,
            lifecycle_role_args(bound, reservation, broker_pin=broker_pin, gate_image=gate_image),
            identifier,
            image_env,
            row,
            phase=phase,
        )
    except Exception:
        return False


class PreparedLifecycleObserver(PreparedCombinedRoleGroup):
    roles = ('observer',)
    nonce_label = NONCE_LABEL

    def __init__(self, *args, broker_pin, gate_image, **kwargs):
        super().__init__(*args, **kwargs)
        ready(self.reservation, self.bound.checkout, broker_pin, gate_image)
        self.broker_pin, self.gate_image = broker_pin, gate_image
        self.pipe = None
        self.created_proof = None
        self.removed = None
        self.value = None
        self.observation_attempted = False
        self.removal_attempted = False

    def _role_args(self, role):
        if role != 'observer':
            raise _deny()
        return lifecycle_role_args(self.bound, self.reservation, broker_pin=self.broker_pin, gate_image=self.gate_image)

    def _qualified(self, role, row, phase):
        return role == 'observer' and qualify_lifecycle_role(
            self.bound,
            self.reservation,
            self.ids[role],
            self.image_env,
            row,
            broker_pin=self.broker_pin,
            gate_image=self.gate_image,
            phase=phase,
        )

    def start(self, deadline):
        if not self.created or self.started or self.failed or self.closed:
            raise _deny()
        try:
            self._check('created')
            self._remaining(deadline)
            ident = self.ids['observer']
            process = self.attach(ident)
            self.processes['observer'] = process
            self.pipe = ResultPipe(process, frame_max=MAX_FRAME + 1)
            if self.pipe.receive(deadline) != json.loads(
                ready(self.reservation, self.bound.checkout, self.broker_pin, self.gate_image)
            ):
                raise _deny()
            self._check('running')
            self._remaining(deadline)
            self.started = True
        except Exception:
            self.failed = True
            raise _deny() from None

    def observe_created(self, value, spec, gate, identifier, offer, started_at, capture):
        if self.observation_attempted or not self.binding_current() or value.reservation != self.reservation:
            return None
        self.observation_attempted = True
        try:
            deadline = min(value.attempt.consumed.expires_at, started_at + timedelta(seconds=5))
            self._remaining(deadline)
            self.pipe.send(
                json.loads(created_wire(value, spec, gate, identifier, offer, started_at, capture)), deadline
            )
            proof = decode_observation(canonical_statement(self.pipe.receive(deadline)))
            if (
                proof is None
                or proof.container_id != identifier
                or proof.offer_key != offer.public_key
                or proof.worker_image_digest != spec.image_id
                or not verify_lifecycle_observation(
                    value.binding,
                    value.attempt,
                    proof,
                    self.reservation,
                    value.authority,
                    phase='created',
                    now=self.clock(),
                )
                or not self.binding_current()
                or self.clock() >= deadline
            ):
                raise _deny()
            self.value, self.created_proof = value, proof
            return proof
        except Exception:
            self.failed = True
            return None

    def observe_removed(self, capture, deadline):
        if self.removal_attempted or self.created_proof is None or not self.binding_current():
            return None
        self.removal_attempted = True
        try:
            self._remaining(deadline)
            self.pipe.send(json.loads(removed_wire(capture)), deadline)
            proof = decode_observation(canonical_statement(self.pipe.receive(deadline)))
            value = self.value
            if (
                proof is None
                or not verify_lifecycle_observation(
                    value.binding,
                    value.attempt,
                    proof,
                    self.reservation,
                    value.authority,
                    phase='removed',
                    now=self.clock(),
                    original=self.created_proof,
                )
                or not self.binding_current()
            ):
                raise _deny()
            self.removed = proof
            return proof
        except Exception:
            self.failed = True
            return None

    def _finish_running(self, role, deadline):
        if not self.failed:
            self.pipe.send({'finish': asdict(self.reservation)}, deadline)
            if self.pipe.receive(deadline) != json.loads(finished(self.reservation)) or not self.pipe.finish(deadline):
                raise _deny()


def main():
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
    from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context, _role_key

    if len(sys.argv) != 8 or os.geteuid() != 1000 or os.getegid() != 1000 or _DB.exists() or not _KEY.exists():
        raise _deny()
    project, connection, task, nonce, checkout, broker_pin, gate_image = sys.argv[1:]
    if (
        re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None
        or read_broker_public_pin() != broker_pin
        or any(
            Path('/run/kaori/worker-authority-custody/' + k + '.pem').exists()
            for k in ('review', 'measurement', 'admission', 'transition')
        )
    ):
        raise _deny()
    reservation = CombinedLaunchReservation(task, nonce)
    ready(reservation, checkout, broker_pin, gate_image)
    for path in (
        '/workspace/kaori/app',
        '/workspace/kaori/scripts',
        '/run/kaori/automation-worker-authority',
        '/run/kaori/worker-deployment-principals/appointment.json',
        '/run/kaori/worker-attachment-input/intake.json',
        '/run/kaori/worker-attachment-input/public-pins.json',
        '/run/kaori/runtime-authority-input/intake.json',
        '/run/kaori/runtime-authority-input/public-pins.json',
        str(_KEY),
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
            and read_broker_public_pin() == broker_pin
        )

    signal.alarm(210)
    serve(
        p,
        *pins,
        reservation,
        _role_key(),
        sys.stdin.buffer,
        sys.stdout.buffer,
        checkout=checkout,
        broker_pin=broker_pin,
        gate_image=gate_image,
        binding_current=current,
        hold_terminal=True,
    )


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected combined lifecycle observer refused; preserve attempt.') from None
