"""One prewarmed independent v4 lifecycle observer, no daemon or private worker key.

The protected deployment host supplies exact daemon/gate readback. This
separate role independently replays the canonical closed capture and later
exact local absence, binds both to one reservation and signs only those
proofs. No generic caller-selected signature or live dispatch registration.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    valid_reservation,
)
from app.infrastructure_automation.remote_combined_technical_session import CombinedKeyOffer
from app.infrastructure_automation.remote_combined_technical_transport import (
    _bytes,
    _data,
    _fields,
    _launch_observation,
    _obj,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_combined_technical_launch import (
    CombinedWorkerLaunchContract,
    sign_combined_created,
    sign_combined_removed,
)
from scripts.devcontainer.worker_combined_technical_writer_transport import decode_publication, publication_wire
from scripts.devcontainer.worker_result_launch import WorkerMount
from scripts.devcontainer.worker_result_network import GateBinding

MAX_FRAME = 400000


def _deny():
    return ValueError('Protected combined lifecycle observer refused; preserve attempt')


def created_wire(value, spec, gate, identifier, offer, started_at, capture):
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_lifecycle_created_request.v1',
            'context': publication_wire(value).hex(),
            'spec': _data(spec),
            'gate': asdict(gate),
            'identifier': identifier,
            'offer': _data(offer),
            'started_at': started_at.isoformat(),
            'capture': capture,
        }
    )


def removed_wire(removed):
    return canonical_statement({'schema': 'kaori.automation.combined_lifecycle_removed_request.v1', 'capture': removed})


def observation_wire(proof):
    return canonical_statement({'schema': 'kaori.automation.combined_lifecycle_observation.v1', 'proof': _data(proof)})


def decode_observation(raw):
    try:
        row = _obj(raw, {'proof'}, limit=32768, schema='kaori.automation.combined_lifecycle_observation.v1')
        value = _launch_observation(row['proof'])
        return value if observation_wire(value) == raw else None
    except Exception:
        return None


def _spec(row):
    data = _fields(row, CombinedWorkerLaunchContract)
    return CombinedWorkerLaunchContract(
        **{
            **data,
            'image_env': tuple(data['image_env']),
            'mounts': tuple(WorkerMount(**_fields(x, WorkerMount)) for x in data['mounts']),
        }
    )


def ready(reservation, checkout, broker_pin, gate_image):
    if (
        not valid_reservation(reservation)
        or not _digest(broker_pin)
        or type(gate_image) is not str
        or not gate_image.startswith('sha256:')
        or not _digest(gate_image[7:])
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_lifecycle_observer_ready.v1',
            'reservation': asdict(reservation),
            'checkout': checkout,
            'broker_pin': broker_pin,
            'gate_image': gate_image,
        }
    )


def finished(reservation):
    return canonical_statement(
        {'schema': 'kaori.automation.combined_lifecycle_observer_finished.v1', 'reservation': asdict(reservation)}
    )


class LifecycleObserverSession:
    def __init__(
        self, p, pins, roots, reservation, observer, *, checkout, broker_pin, gate_image, binding_current, clock
    ):
        ready(reservation, checkout, broker_pin, gate_image)
        if observer.public_key().public_bytes_raw() != p.observer_key:
            raise _deny()
        self.p, self.pins, self.roots, self.reservation, self.key = p, pins, roots, reservation, observer
        self.checkout, self.broker_pin, self.gate_image = checkout, broker_pin, gate_image
        self.binding_current, self.clock = binding_current, clock
        self.value = self.spec = self.gate = self.created = self.capture = None
        self.phase = 'created'

    def accept(self, raw):
        if self.phase == 'closed':
            raise _deny()
        try:
            if not self.binding_current():
                raise _deny()
            now = self.clock()
            if self.phase == 'created':
                row = _obj(
                    raw,
                    {'context', 'spec', 'gate', 'identifier', 'offer', 'started_at', 'capture'},
                    limit=MAX_FRAME,
                    schema='kaori.automation.combined_lifecycle_created_request.v1',
                )
                value = decode_publication(
                    _bytes(row['context'], maximum=100000),
                    self.p,
                    self.pins,
                    self.roots,
                    reservation=self.reservation,
                    now=now,
                )
                spec = _spec(row['spec'])
                gate = GateBinding(**_fields(row['gate'], GateBinding))
                offer = CombinedKeyOffer(
                    _bytes(row['offer']['public_key'], length=32), _bytes(row['offer']['signature'], length=64)
                )
                started_at = _timestamp(row['started_at'])
                if (
                    value is None
                    or (spec.checkout, spec.broker_pin, gate.image) != (self.checkout, self.broker_pin, self.gate_image)
                    or gate.project != self.p.project
                    or gate.launch_nonce != self.reservation.nonce
                    or created_wire(value, spec, gate, row['identifier'], offer, started_at, row['capture']) != raw
                ):
                    raise _deny()
                proof = sign_combined_created(
                    binding=value.binding,
                    targets=value.targets,
                    authority=value.authority,
                    attempt=value.attempt,
                    appointment=self.p,
                    observer=self.key,
                    spec=spec,
                    gate=gate,
                    identifier=row['identifier'],
                    reservation=self.reservation,
                    offer=offer,
                    started_at=started_at,
                    capture=row['capture'],
                    now=now,
                )
                if proof is None or self.clock() >= min(
                    value.attempt.consumed.expires_at, started_at + timedelta(seconds=5)
                ):
                    raise _deny()
                self.value, self.spec, self.gate, self.created, self.capture = value, spec, gate, proof, row['capture']
                self.phase = 'removed'
            else:
                row = _obj(
                    raw, {'capture'}, limit=8192, schema='kaori.automation.combined_lifecycle_removed_request.v1'
                )
                if removed_wire(row['capture']) != raw:
                    raise _deny()
                value = self.value
                proof = sign_combined_removed(
                    binding=value.binding,
                    targets=value.targets,
                    authority=value.authority,
                    attempt=value.attempt,
                    appointment=self.p,
                    observer=self.key,
                    spec=self.spec,
                    gate=self.gate,
                    created=self.created,
                    created_capture=self.capture,
                    removed=row['capture'],
                    now=now,
                )
                if proof is None:
                    raise _deny()
                self.phase = 'closed'
            if not self.binding_current():
                raise _deny()
            return observation_wire(proof)
        except Exception:
            self.phase = 'closed'
            raise _deny() from None


def _line(reader):
    data = reader.readline(MAX_FRAME + 2)
    if type(data) is not bytes or not 1 < len(data) <= MAX_FRAME + 1 or not data.endswith(b'\n'):
        raise _deny()
    return data[:-1]


def _send(writer, raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_FRAME:
        raise _deny()
    view = memoryview(raw + b'\n')
    while view:
        n = writer.write(view)
        if type(n) is not int or not 0 < n <= len(view):
            raise _deny()
        view = view[n:]
    writer.flush()


def serve(
    p,
    pins,
    roots,
    reservation,
    observer,
    reader,
    writer,
    *,
    checkout,
    broker_pin,
    gate_image,
    binding_current,
    clock=lambda: datetime.now(UTC),
    hold_terminal=False,
):
    if not binding_current():
        raise _deny()
    session = LifecycleObserverSession(
        p,
        pins,
        roots,
        reservation,
        observer,
        checkout=checkout,
        broker_pin=broker_pin,
        gate_image=gate_image,
        binding_current=binding_current,
        clock=clock,
    )
    _send(writer, ready(reservation, checkout, broker_pin, gate_image))
    while session.phase != 'closed':
        raw = _line(reader)
        if raw == canonical_statement({'finish': asdict(reservation)}):
            _send(writer, finished(reservation))
            return
        _send(writer, session.accept(raw))
    if hold_terminal:
        if _line(reader) != canonical_statement({'finish': asdict(reservation)}):
            raise _deny()
        _send(writer, finished(reservation))
