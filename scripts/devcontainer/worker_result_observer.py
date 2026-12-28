"""Independent result launch/removal observer role, separate from DB and custody.

The protected deployment observer captures actual Docker and kernel state.
The network-disabled appointed observer replays that exact capture and signs
only a fixed activation request or exact local cessation. Like the existing
worker observer, the trusted Docker host is the observation boundary; this
does not attest against a hostile host administrator or remote SSH cessation.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import TypedDict

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.result_failure_operator import ResultClosure, closure_ref
from app.bootstrap.result_transaction_operator import (
    LaunchIdentity,
    _valid_launch,
    authorize_request,
    decode_failure_wire,
    decode_request,
)
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _time
from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, _binding, _job, _mount
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, RoleProof, role_statement
from scripts.devcontainer.worker_result_launch import ResultWorkerLifecycle, launch_contract, qualify_container
from scripts.devcontainer.worker_result_network import (
    GateBinding,
    _docker,
    _inspect,
    matches_gate_container,
    matches_readback,
)

_MAX = 262144
_BINDING_FIELDS = (
    'project',
    'connection_id',
    'checkout',
    'task_id',
    'launch_nonce',
    'broker_pin',
    'namespace',
    'image_id',
    'image_env',
)


def _deny() -> ValueError:
    return ValueError('Protected result observer refused')


def capture_created(worker: ResultWorkerLifecycle) -> dict:
    """Actual host readbacks twice; no key or DB authority in this capture."""
    first = worker.observe_created()
    gate_row, rules = worker.gate.capture_closed()
    worker_row = _inspect(first.container_id)
    if (
        not qualify_container(worker.spec, worker_row, first.container_id, phase='created')
        or worker.observe_created() != first
    ):
        raise _deny()
    return {
        'schema': 'kaori.automation.result_closed_launch_capture.v1',
        'observed_at': datetime.now(UTC).isoformat(),
        'binding': {k: getattr(worker.spec, k) for k in _BINDING_FIELDS},
        'gate': asdict(worker.gate.binding),
        'worker_row': worker_row,
        'gate_row': gate_row,
        'rules': rules,
    }


def capture_removed(worker: ResultWorkerLifecycle, closure: ResultClosure) -> dict:
    """Independent fresh local absence; Docker CLI failure is not absence."""
    ident = worker.identity
    gate_id = worker.spec.namespace.removeprefix('container:')
    if (
        ident is None
        or not worker._removed
        or (closure.container_id, closure.launch_nonce) != (ident.container_id, ident.launch_nonce)
        or closure.local_removed is not True
        or closure.remote_cessation_verified is not False
        or worker.gate.identifier is not None
    ):
        raise _deny()
    for identifier in (ident.container_id, gate_id):
        if re.fullmatch(r'[a-f0-9]{64}', identifier) is None or _docker(
            'ps', '-aq', '--no-trunc', '--filter', 'id=' + identifier
        ):
            raise _deny()
    return {
        'schema': 'kaori.automation.result_removed_capture.v1',
        'observed_at': datetime.now(UTC).isoformat(),
        'worker_id': ident.container_id,
        'gate_id': gate_id,
        'worker_rows': [],
        'gate_rows': [],
        'remote_cessation_verified': False,
    }


def _qualified_capture(
    p: PrincipalAppointment,
    launch: LaunchIdentity,
    capture: dict,
    *,
    checkout: str,
    broker_pin: str,
    gate_image: str,
    now: datetime,
    max_age: int = 30,
) -> datetime | None:
    try:
        if (
            set(capture) != {'schema', 'observed_at', 'binding', 'gate', 'worker_row', 'gate_row', 'rules'}
            or capture['schema'] != 'kaori.automation.result_closed_launch_capture.v1'
            or set(capture['binding']) != set(_BINDING_FIELDS)
        ):
            return None
        stamp = _time(capture['observed_at'])
        if stamp is None or not now - timedelta(seconds=max_age) <= stamp <= now:
            return None
        spec = launch_contract(**{**capture['binding'], 'image_env': tuple(capture['binding']['image_env'])})
        gate = GateBinding(**capture['gate'])
        gate_id = spec.namespace.removeprefix('container:')
        if (
            (spec.project, spec.connection_id, spec.checkout, spec.broker_pin)
            != (p.project, p.connection_id, checkout, broker_pin)
            or (spec.task_id, spec.launch_nonce) != (launch.task_id, launch.launch_nonce)
            or (gate.project, gate.launch_nonce, gate.image) != (p.project, launch.launch_nonce, gate_image)
            or not matches_gate_container(gate, capture['gate_row'], gate_id)
            or not matches_readback(capture['rules'], ())
            or not qualify_container(spec, capture['worker_row'], launch.container_id, phase='created')
        ):
            return None
        return stamp
    except Exception:
        return None


def sign_launch_observation(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    raw: bytes,
    capture: dict,
    *,
    checkout: str,
    broker_pin: str,
    gate_image: str,
    nonce: str,
    now: datetime,
) -> RoleProof | None:
    try:
        request = decode_request(raw, p, now=now)
        if request is None or request.operation != 'activate' or key.public_key().public_bytes_raw() != p.observer_key:
            return None
        stamp = _qualified_capture(
            p, request.launch, capture, checkout=checkout, broker_pin=broker_pin, gate_image=gate_image, now=now
        )
        item = json.loads(request.evidence)
        measured = _time(item['measured_at'])
        if stamp is None or measured is None or stamp < measured:
            return None
        return authorize_request(p, key, request, nonce=nonce, now=now, role='observer')
    except Exception:
        return None


def sign_removal_observation(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    raw: bytes,
    capture: dict,
    removed: dict,
    *,
    checkout: str,
    broker_pin: str,
    gate_image: str,
    nonce: str,
    now: datetime,
) -> RoleProof | None:
    try:
        decoded = decode_failure_wire(raw, p, now=now)
        if decoded is None or key.public_key().public_bytes_raw() != p.observer_key:
            return None
        context, launch, closure = decoded
        stamp = _qualified_capture(
            p,
            launch,
            capture,
            checkout=checkout,
            broker_pin=broker_pin,
            gate_image=gate_image,
            now=closure.observed_at,
            max_age=180,
        )
        observed = _time(removed['observed_at'])
        if (
            stamp is None
            or observed is None
            or not closure.observed_at <= observed <= now
            or not now - timedelta(seconds=30) <= observed
            or removed
            != {
                'schema': 'kaori.automation.result_removed_capture.v1',
                'observed_at': observed.isoformat(),
                'worker_id': launch.container_id,
                'gate_id': capture['binding']['namespace'].removeprefix('container:'),
                'worker_rows': [],
                'gate_rows': [],
                'remote_cessation_verified': False,
            }
        ):
            return None
        statement = role_statement(
            p,
            role='observer',
            operation='observe-result-cessation',
            content_ref=closure_ref(context, closure),
            nonce=nonce,
            issued_at=now,
            expires_at=min(closure.observed_at + timedelta(seconds=60), now + timedelta(seconds=30)),
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def observer_job(
    *,
    project: str,
    cluster: str,
    source: str,
    image: str,
    checkout: str,
    connection_id: int,
    broker_pin: str,
    gate_image: str,
    nonce: str,
) -> list[str]:
    _binding(project, cluster, source, image)
    if (
        type(connection_id) is not int
        or not 0 < connection_id <= 999999999
        or any(re.fullmatch(r'[a-f0-9]{64}', v) is None for v in (broker_pin, nonce))
        or re.fullmatch(r'sha256:[a-f0-9]{64}', gate_image) is None
    ):
        raise _deny()
    args = _job(project, checkout, network='none') + ['--interactive', '--tmpfs', '/tmp:rw,nosuid,nodev,size=16m']
    for n in ('intake.json', 'output/public-pins.json'):
        args += [
            '--mount',
            _mount(project, RELATIVE + '/' + n, '/run/kaori/worker-attachment-input/' + n.rsplit('/', 1)[-1]),
        ]
    args += [
        '--mount',
        _mount(project, 'worker-deployment-principals/registration', '/run/kaori/worker-deployment-principals'),
        '--mount',
        _mount(project, 'worker-deployment-principals/observer/identity.pem', '/run/kaori/principal-role/identity.pem'),
    ]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_result_observer',
        project,
        str(connection_id),
        checkout,
        broker_pin,
        gate_image,
        nonce,
    ]


def observer_packet(raw: bytes, capture: dict, removed: dict | None = None) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_observer_intake.v1',
            'request': raw.hex(),
            'capture': capture,
            'removed': removed,
        }
    )


def observer_ready(purpose: str | None, launch: LaunchIdentity, nonce: str) -> dict:
    if purpose not in ('activation', 'cessation') or not _valid_launch(launch):
        raise _deny()
    return {
        'schema': 'kaori.automation.result_observer_ready.v1',
        'purpose': purpose,
        'launch': asdict(launch),
        'nonce': nonce,
    }


class _ObserverScope(TypedDict):
    checkout: str
    broker_pin: str
    gate_image: str
    nonce: str
    now: datetime


def main() -> None:
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_ledger_transport import _context, _role_key, encode_read_proof

    if len(sys.argv) not in (7, 12) or os.geteuid() != 1000:
        raise _deny()
    project, connection, checkout, broker_pin, gate_image, nonce = sys.argv[1:7]
    launch = None
    purpose = None
    if len(sys.argv) == 12:
        flag, purpose, task_id, launch_nonce, container_id = sys.argv[7:]
        launch = LaunchIdentity(task_id, launch_nonce, container_id)
        if flag != '--prewarm' or purpose not in ('activation', 'cessation') or not _valid_launch(launch):
            raise _deny()
    intake = json.loads(_read_public('intake.json'))
    p, _ = _context(project, intake['cluster'], intake['source'], intake['image'], int(connection))
    # Complete native reads and identity validation before measurement, but
    # admit no input/signature until the exact later request is received.
    key = _role_key()
    if key.public_key().public_bytes_raw() != p.observer_key:
        raise _deny()
    if launch is not None:
        sys.stdout.buffer.write(canonical_statement(observer_ready(purpose, launch, nonce)) + b'\n')
        sys.stdout.buffer.flush()
    raw = sys.stdin.buffer.read(_MAX + 1)
    if launch is not None and not raw:
        return
    if not 0 < len(raw) <= _MAX:
        raise _deny()
    packet = json.loads(raw)
    request = bytes.fromhex(packet['request'])
    if observer_packet(request, packet['capture'], packet['removed']) != raw:
        raise _deny()
    common: _ObserverScope = {
        'checkout': checkout,
        'broker_pin': broker_pin,
        'gate_image': gate_image,
        'nonce': nonce,
        'now': datetime.now(UTC),
    }
    if launch is not None:
        if purpose == 'activation':
            req = decode_request(request, p, now=common['now'])
            if packet['removed'] is not None or req is None or req.launch != launch:
                raise _deny()
        else:
            decoded = decode_failure_wire(request, p, now=common['now'])
            if packet['removed'] is None or decoded is None or decoded[1] != launch:
                raise _deny()
    if packet['removed'] is None:
        proof = sign_launch_observation(p, key, request, packet['capture'], **common)
    else:
        proof = sign_removal_observation(p, key, request, packet['capture'], packet['removed'], **common)
    if proof is None:
        raise _deny()
    sys.stdout.buffer.write(encode_read_proof(proof))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected result observer refused; preserve target.') from None
