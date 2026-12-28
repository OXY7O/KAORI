"""Fixed public-only deferred v4 registry verifier.

Expensive verification starts before any measurement. The independent
provenance role uses the existing pinned public verifier and tools, never
receives a GitHub/provider credential, Docker socket or arbitrary artifact.
It issues exactly the first short-lived proof epoch after other roles ready.
No live registration here.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    valid_reservation,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_combined_technical_observation_transport import issue_registry_pair, registry_pair
from scripts.devcontainer.worker_combined_technical_prepared_group import PreparedCombinedRoleGroup, _deny
from scripts.devcontainer.worker_combined_technical_public_release import (
    CombinedPublicRelease,
    mounted_release_matches,
    release_mounts,
)
from scripts.devcontainer.worker_combined_technical_public_tools import CombinedPublicTools, tools_mount
from scripts.devcontainer.worker_registry_epoch import _MAX_INPUT, DeferredRegistry, serve_deferred_registry

ROLE_LABEL = 'kaori.combined.registry-role'
NONCE_LABEL = 'kaori.combined.registry-nonce'


def registry_args(bound, reservation, worker_nonce, ee_nonce, *, release_digest):
    from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, _binding, _job, _mount

    if (
        type(bound) is not BoundLedger
        or not valid_reservation(reservation)
        or not all(_digest(n) for n in (worker_nonce, ee_nonce, release_digest))
        or len({reservation.nonce, worker_nonce, ee_nonce}) != 3
    ):
        raise _deny()
    _binding(bound.project, bound.cluster, bound.source, bound.image)
    _binding(bound.project, bound.cluster, bound.native_source, bound.image)
    args = _job(bound.project, bound.checkout, network='bridge')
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
        ROLE_LABEL + '=provenance',
        '--label',
        NONCE_LABEL + '=' + reservation.nonce,
    ]
    for name, path in (('intake.json', 'intake.json'), ('output/public-pins.json', 'public-pins.json')):
        args += ['--mount', _mount(bound.project, RELATIVE + '/' + name, '/run/kaori/worker-attachment-input/' + path)]
    args += [
        '--mount',
        _mount(bound.project, 'worker-deployment-principals/registration', '/run/kaori/worker-deployment-principals'),
        '--mount',
        _mount(
            bound.project,
            'worker-deployment-principals/provenance/identity.pem',
            '/run/kaori/principal-role/identity.pem',
        ),
        *release_mounts(bound.project, reservation.nonce),
        '--mount',
        tools_mount(bound.project, reservation.nonce),
    ]
    return [
        *args,
        bound.image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_combined_technical_registry_role',
        bound.project,
        str(bound.connection_id),
        reservation.task_id,
        reservation.nonce,
        worker_nonce,
        ee_nonce,
        release_digest,
    ]


def qualify_registry_role(
    bound, reservation, identifier, image_env, row, *, worker_nonce, ee_nonce, release_digest, phase
):
    from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role

    try:
        return _qualify_fixed_role(
            bound.image,
            registry_args(bound, reservation, worker_nonce, ee_nonce, release_digest=release_digest),
            identifier,
            image_env,
            row,
            phase=phase,
        )
    except Exception:
        return False


class PreparedCombinedRegistry(PreparedCombinedRoleGroup):
    roles = ('provenance',)
    nonce_label = NONCE_LABEL

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.public_tools = CombinedPublicTools(self.bound, self.reservation)
        self.public_release = CombinedPublicRelease(self.bound, self.reservation)
        self.worker_nonce, self.ee_nonce = secrets.token_hex(32), secrets.token_hex(32)
        self.epoch = None
        self.public_preparation_attempted = False
        self.issued = False

    def _role_args(self, role):
        if role != 'provenance':
            raise _deny()
        return registry_args(
            self.bound,
            self.reservation,
            self.worker_nonce,
            self.ee_nonce,
            release_digest=self.public_release.digest,
        )

    def _qualified(self, role, row, phase):
        return role == 'provenance' and qualify_registry_role(
            self.bound,
            self.reservation,
            self.ids[role],
            self.image_env,
            row,
            worker_nonce=self.worker_nonce,
            ee_nonce=self.ee_nonce,
            release_digest=self.public_release.digest,
            phase=phase,
        )

    def prepare_release(self):
        self.public_release.prepare()

    def create(self, deadline):
        if not self.public_release.attempted:
            self.prepare_release()
        if not self.public_release.current():
            raise _deny()
        if not self.public_tools.attempted:
            self.public_tools.prepare()
        if not self.public_tools.current():
            raise _deny()
        return super().create(deadline)

    def prepare_public(self, bundles, deadline):
        if self.public_preparation_attempted or self.closed:
            raise _deny()
        self.public_preparation_attempted = True
        try:
            self.create(deadline)
            self._check('created')
            self._remaining(deadline)
            process = self.attach(self.ids['provenance'])
            self.processes['provenance'] = process
            self.epoch = DeferredRegistry(process)
            self.epoch.prepare(bundles)
            self._check('running')
            self.started = True
        except Exception:
            self.failed = True
            raise _deny() from None

    def issue(self):
        from scripts.devcontainer.worker_authority_observation import read_worker_release, selected_ee_release
        from scripts.devcontainer.worker_authority_principals import parse_appointment

        if (
            self.issued
            or not self.binding_current()
            or self.epoch is None
            or not self.public_release.current()
            or not self.public_tools.current()
        ):
            return None
        self.issued = True
        try:
            raw = self.epoch.issue()
            self._check('exited')
            p = parse_appointment(self.bound.appointment)
            release = read_worker_release(Path('/workspace/kaori'))
            if (
                registry_pair(
                    raw,
                    p,
                    release,
                    selected_ee_release(),
                    worker_nonce=self.worker_nonce,
                    ee_nonce=self.ee_nonce,
                    now=self.clock(),
                )
                is None
            ):
                raise _deny()
            return raw, self.worker_nonce, self.ee_nonce
        except Exception:
            self.failed = True
            return None

    def close(self, deadline):
        verified = super().close(deadline)
        if self.epoch is not None:
            try:
                self.epoch.close()
            except Exception:
                verified = False
        if not verified:
            return False
        tools_clean = self.public_tools.close()
        release_clean = self.public_release.close()
        return tools_clean and release_clean

    def _finish_running(self, role, deadline):
        # A not-yet-issued registry process has no authority; retire it via
        # exact stop/readback rather than issuing an unnecessary proof.
        pass


def main():
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_authority_observation import read_worker_release, selected_ee_release
    from scripts.devcontainer.worker_evidence_producer import _public_verification
    from scripts.devcontainer.worker_ledger_transport import _DB, _KEY, _context, _role_key

    if len(sys.argv) != 8 or os.geteuid() != 1000 or os.getegid() != 1000 or _DB.exists() or not _KEY.exists():
        raise _deny()
    project, connection, task, nonce, worker_nonce, ee_nonce, release_digest = sys.argv[1:]
    reservation = CombinedLaunchReservation(task, nonce)
    if (
        not valid_reservation(reservation)
        or not mounted_release_matches(release_digest)
        or re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None
        or not all(_digest(n) for n in (worker_nonce, ee_nonce))
        or len({nonce, worker_nonce, ee_nonce}) != 3
        or any(
            Path('/run/kaori/worker-authority-custody/' + k + '.pem').exists()
            for k in ('review', 'measurement', 'admission', 'transition')
        )
    ):
        raise _deny()
    for path in (
        '/workspace/kaori/app',
        '/workspace/kaori/scripts',
        '/workspace/kaori/.devcontainer/automation-worker-image',
        '/workspace/kaori/.devcontainer/automation-worker-release.json',
        '/run/kaori/worker-deployment-principals/appointment.json',
        '/run/kaori/worker-attachment-input/intake.json',
        '/run/kaori/worker-attachment-input/public-pins.json',
        '/run/kaori/evidence-tools',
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
    release = read_worker_release(Path('/workspace/kaori'))
    selected = selected_ee_release()
    data = sys.stdin.buffer.readline(_MAX_INPUT + 2)
    if not 1 < len(data) <= _MAX_INPUT + 1 or not data.endswith(b'\n'):
        raise _deny()
    bundles = json.loads(data)
    if type(bundles) is not dict or set(bundles) != {'worker_bundles', 'ee_bundles'}:
        raise _deny()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(_public_verification, release, bundles['worker_bundles'])
        b = pool.submit(_public_verification, selected, bundles['ee_bundles'])
        worker, ee = a.result(), b.result()
    if worker is None or ee is None:
        raise _deny()

    def issue():
        if (
            bound() != (p, native)
            or _read_public('intake.json') != raw
            or not mounted_release_matches(release_digest)
            or read_worker_release(Path('/workspace/kaori')) != release
            or selected_ee_release() != selected
        ):
            raise _deny()
        return issue_registry_pair(
            p,
            _role_key(),
            worker,
            ee,
            release=release,
            selected=selected,
            worker_nonce=worker_nonce,
            ee_nonce=ee_nonce,
            now=datetime.now(UTC),
        )

    signal.alarm(120)
    serve_deferred_registry(sys.stdin.buffer, sys.stdout.buffer, issue)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected public combined registry role refused; preserve attempt.') from None
