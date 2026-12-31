"""Concrete native parent ports with real disposable owner DB and root files.

Worker/gate Docker captures and native Transit are generated fixture witnesses,
not live host access. The actual worker protocol and independent lifecycle
signer are exercised; no user credential, source execution or Apply.
"""

import json
import socket
import threading
from dataclasses import asdict
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_material_4800 import _plan
from test_remote_combined_technical_owner_session_4800 import pair as pair
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate
from test_remote_combined_technical_replacement_owner_4800 import prepare_replacement_fixture
from test_remote_combined_technical_stream_4800 import _combined, _feed

from app.bootstrap.combined_technical_owner_operator import admission_request_wire
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_technical_material as material
from app.infrastructure_automation import remote_combined_technical_transport as transport
from app.models.job import JobExecution
from scripts.devcontainer import worker_combined_technical_key_delivery as key_service
from scripts.devcontainer import worker_combined_technical_owner_transport as owner_transport
from scripts.devcontainer import worker_combined_technical_runtime as runtime
from scripts.devcontainer import worker_combined_technical_writer as writer
from scripts.devcontainer import worker_combined_technical_writer_transport as publication_transport
from scripts.devcontainer.worker_authority_observation import selected_ee_release
from scripts.devcontainer.worker_combined_technical_authority import decode_mounted_combined_authority
from scripts.devcontainer.worker_combined_technical_launch import combined_launch_contract
from scripts.devcontainer.worker_combined_technical_lifecycle_observer import (
    LifecycleObserverSession,
    created_wire,
    decode_observation,
    removed_wire,
)
from scripts.devcontainer.worker_combined_technical_native_parent import CombinedNativePorts
from scripts.devcontainer.worker_combined_technical_parent import run_combined_preflight
from scripts.devcontainer.worker_combined_technical_worker_client import CombinedWorkerClient
from scripts.devcontainer.worker_result_network import GateBinding, expected_readback
from tests.integrations.test_worker_result_launch_5562 import inspection

PIN = '9' * 64


def clock():
    return datetime.now(UTC)


class FixtureChannel:
    def __init__(self, target):
        left, right = socket.socketpair()
        self.sockets = (left, right)
        for s in self.sockets:
            s.settimeout(8)
        self.reader, self.writer = left.makefile('rb'), left.makefile('wb')
        self.rr, self.rw = right.makefile('rb'), right.makefile('wb')
        self.status = None

        def run():
            try:
                self.status = target(self.rr, self.rw)
            except Exception:
                self.status = 125

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def send(self, frame, deadline):
        assert clock() < deadline
        self.writer.write(canonical_statement(frame) + b'\n')
        self.writer.flush()

    def receive(self, deadline):
        assert clock() < deadline
        data = self.reader.readline(400001)
        assert data and data.endswith(b'\n')
        frame = json.loads(data)
        assert canonical_statement(frame) + b'\n' == data
        return frame

    def finish(self, deadline):
        self.thread.join(timeout=max(0.1, min(3, (deadline - clock()).total_seconds())))
        return not self.thread.is_alive() and self.status == 0

    def close(self):
        for s in self.sockets:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.thread.join(timeout=2)
        assert not self.thread.is_alive()
        for f in (self.reader, self.writer, self.rr, self.rw):
            try:
                f.close()
            except BrokenPipeError:
                pass
        for s in self.sockets:
            s.close()


def captures(value, p, started_at, offer, *, split=False):
    reservation = value.reservation
    release = selected_ee_release()
    spec = combined_launch_contract(
        value.binding,
        project=p.project,
        checkout='/workspace/kaori',
        reservation=reservation,
        broker_pin=PIN,
        namespace='container:' + 'c' * 64,
        image_id=release.config_digest,
        image_env=('PATH=/usr/bin',),
        split_receipt=split,
        split_collect=split,
    )
    gate = GateBinding(p.project, 'e' * 64, 'f' * 64, '172.30.0.2', 'sha256:' + '1' * 64, reservation.nonce)
    gate_row = {
        'Id': 'c' * 64,
        'Image': gate.image,
        'State': {'Running': True},
        'Config': {
            'Labels': {'kaori.result.egress-nonce': reservation.nonce},
            'User': '0:0',
            'Entrypoint': ['/bin/sh'],
            'Cmd': ['-c', 'exec sleep 210'],
            'Env': ['TZ=UTC'],
        },
        'HostConfig': {
            'Privileged': False,
            'ReadonlyRootfs': True,
            'CapDrop': ['ALL'],
            'CapAdd': ['CAP_NET_ADMIN'],
            'SecurityOpt': ['no-new-privileges:true'],
            'PidMode': '',
            'NetworkMode': gate.network_id,
        },
        'NetworkSettings': {'Networks': {p.project + '_default': {'NetworkID': gate.network_id}}},
        'Mounts': [],
    }
    before = {
        'schema': 'kaori.automation.combined_closed_launch_capture.v1',
        'observed_at': started_at.isoformat(),
        'binding': spec.binding_fingerprint,
        'gate': asdict(gate),
        'worker_row': inspection(spec),
        'gate_row': gate_row,
        'rules': expected_readback(()),
    }
    row = inspection(spec)
    row['State'].update(Status='running', Running=True, Pid=101)
    running = {
        **before,
        'schema': 'kaori.automation.combined_running_closed_capture.v1',
        'observed_at': clock().isoformat(),
        'worker_row': row,
    }
    return (
        spec,
        gate,
        {'schema': 'kaori.automation.combined_closed_offer_capture.v1', 'created': before, 'running': running},
    )


@pytest.mark.parametrize('pair', [False, True], indirect=True)
@pytest.mark.parametrize('fault', [None, 'lost-publication-readback', 'clock', 'clock-missing', 'clock-replay'])
def test_concrete_parent_runs_one_complete_partial_result_with_real_owner(pair, tmp_path, monkeypatch, fault):
    candidate, reservation, reviewer, owner, bound, read_pins, exchange, calls = pair
    db, p, pins, roots, req, authority, intent, keys = candidate
    reviewer.read_broker_pin = lambda: PIN
    split = reviewer.split_receipt
    clock_case = fault in ('clock', 'clock-missing', 'clock-replay')
    if clock_case and not split:
        pytest.skip('Clock boundary transport is split-collect only')
    boundary_calls = []
    values = {'binding': intent.binding, 'targets': req.target.targets, 'read_current': lambda: authority}
    state = [authority, keys['runtime'], keys['reviewer']]
    channels = []
    monkeypatch.setattr(writer, '_DEST', tmp_path)
    monkeypatch.setattr(writer, '_writer_mount', lambda project: project == p.project)

    class FixtureOwner:
        split_receipt = split
        exchange_deadline = None

        def exchange(self, *args):
            return exchange(*args)

        def result_receipt(self, p0, pins0, roots0, context, *, read_pins):
            assert split

            def current():
                result = owner_transport.invoke_combined_admission_owner(
                    bound,
                    admission_request_wire('read', intent.binding, req.target.targets, authority),
                    read_pins=read_pins,
                    clock=clock,
                    exchange=exchange,
                )
                return result.value if result.status == 'current' else None

            measured = key_service.prepare_split_result_key(
                p, pins, roots, context, issued_at=clock(), now=clock(), read_current=current
            )
            assert measured is not None
            return canonical_statement(
                {'payload': json.loads(measured.statement), 'signature': keys['runtime'].sign(measured.statement).hex()}
            )

        def result_key(self, p0, pins0, roots0, context, *, read_pins):
            assert not split

            def current():
                result = owner_transport.invoke_combined_admission_owner(
                    bound,
                    admission_request_wire('read', intent.binding, req.target.targets, authority),
                    read_pins=read_pins,
                    clock=clock,
                    exchange=exchange,
                )
                return result.value if result.status == 'current' else None

            measured = key_service.prepare_combined_result_key(
                p, pins, roots, context, issued_at=clock(), now=clock(), read_current=current
            )
            if measured is None:
                return None
            receipt = canonical_statement(
                {'payload': json.loads(measured.statement), 'signature': keys['runtime'].sign(measured.statement).hex()}
            )
            return key_service.authorize_combined_worker_start(
                p, pins, roots, context, receipt, keys['reviewer'], now=clock(), read_current=current
            )

    class FixturePublication:
        def run(self, owner_group, value, *, read_pins):
            ch = FixtureChannel(
                lambda r, w: publication_transport.serve_writer(
                    p, pins, roots, reservation, r, w, binding_current=lambda: True, clock=clock
                )
            )
            channels.append(ch)
            assert ch.receive(value.attempt.consumed.expires_at) == json.loads(publication_transport.ready(reservation))

            def review(raw):
                return exchange('combined-publication-review', raw, 20, json.loads(raw)['nonce'])

            def current():
                return publication_transport.collect_publication_owner_reply(
                    bound, value, read_pins=read_pins, clock=clock, exchange=exchange
                )

            def readback():
                if fault == 'lost-publication-readback':
                    return None
                folder = tmp_path / reservation.nonce / 'authority'
                files = tuple((folder / n).read_bytes() for n in ('authority.json', 'measurement.json', 'intent.json'))
                return decode_mounted_combined_authority(
                    *files, p=p, runtime_pins=pins, roots=roots, reservation=reservation, now=clock()
                )

            return publication_transport.run_prepared_publication(
                p,
                pins,
                roots,
                value,
                reviewer_exchange=review,
                writer_reader=ch.reader,
                writer_writer=ch.writer,
                read_owner=current,
                readback=readback,
                binding_current=lambda: True,
                clock=clock,
            )

    observer = LifecycleObserverSession(
        p,
        pins,
        roots,
        reservation,
        keys['observer'],
        checkout='/workspace/kaori',
        broker_pin=PIN,
        gate_image='sha256:' + '1' * 64,
        binding_current=lambda: True,
        clock=clock,
    )

    class FixtureWorker:
        split_receipt = split
        split_collect = split
        broker_pin = PIN
        removed_proof = None
        opened = False

        def open(self, value, observer):
            self.opened = True
            self.value = value

            def fake_collect(**args):
                assert args['read_current_worker']() is not None
                if clock_case:
                    boundary = args['clock_boundary']
                    targets = args['targets'][:1] if fault == 'clock-missing' else args['targets']
                    for target in targets:
                        if not boundary(target.alias, 'begin'):
                            return None
                        if fault == 'clock-replay':
                            assert not boundary(target.alias, 'begin')
                            return None
                        if not boundary(target.alias, 'end'):
                            return None
                return args['session'].finish(
                    _feed(_combined()).finish(status='successful', rc=0),
                    read_current=args['read_current_worker'],
                    clock=clock,
                )

            monkeypatch.setattr(runtime, 'collect_combined_worker_result', fake_collect)
            ch = FixtureChannel(
                lambda r, w: runtime.run_combined_worker_protocol(
                    value,
                    reader=r,
                    writer=w,
                    expected_task_id=reservation.task_id,
                    expected_connection_id=value.binding.connection_id,
                    project=p.project,
                    broker_public_sha256=PIN,
                    source_path='/fixture',
                    clock=clock,
                    read_current_mount=lambda: value,
                    prewarmed=True,
                    split_receipt=split,
                    split_collect=split,
                )
            )
            channels.append(ch)
            self.client = CombinedWorkerClient(
                value,
                ch,
                project=p.project,
                broker_pin=PIN,
                binding_current=lambda: True,
                clock=clock,
                split_receipt=split,
                split_collect=split,
            )
            self.client.ready()
            started_at, offer = self.client.offer()
            self.spec, self.gate, capture = captures(value, p, started_at, offer, split=split)
            proof = decode_observation(
                observer.accept(created_wire(value, self.spec, self.gate, 'd' * 64, offer, started_at, capture))
            )
            assert proof is not None
            return started_at, offer, proof

        def fresh_challenge(self, context, reservation, challenge):
            assert split
            return self.client.fresh_challenge(context, reservation, challenge)

        def confirm_fresh_start(self, start, reservation, confirmation):
            from app.infrastructure_automation.remote_combined_technical_controller import CombinedStartedAttempt

            assert split
            result = self.client.confirm_fresh_start(start, reservation, confirmation)
            assert result
            record = confirmation.started
            self._prepare_replacement(
                CombinedStartedAttempt(record.attempt, record.task_id, record.started_at, record.start_fingerprint)
            )
            return result

        def confirm_start(self, start, started):
            assert not split
            result = self.client.confirm_start(start, started)
            assert result
            self._prepare_replacement(started)
            return result

        def _prepare_replacement(self, started):
            prepare_replacement_fixture(db, values, state, clock(), self.value.attempt, started, monkeypatch)
            cached = []

            def resolve(**kw):
                proof = kw['read_current']().replacement_evidence
                if not cached:
                    plan = _plan(values, proof, clock(), state)
                    cached.append(plan)
                    monkeypatch.setattr(
                        transport,
                        'resolve_deployment_authority',
                        lambda scope, **kw: plan.native.deployment if scope == plan.native.deployment.scope else None,
                    )
                return cached[0]

            monkeypatch.setattr(material, 'resolve_current_combined_material_plan', resolve)

        def collect(self, plan, receipt, replacement, *, read_proof):
            def boundary(alias, phase):
                boundary_calls.append((alias, phase))
                return True

            wire = self.client.collect(
                plan,
                receipt,
                replacement,
                read_proof=read_proof,
                **({'clock_boundary': boundary} if clock_case else {}),
            )
            if fault in ('clock-missing', 'clock-replay'):
                assert wire is None and self.client.phase == 'failed'
                return None
            assert wire is not None and self.client.finish()
            return wire

        def remove(self, observer):
            if not self.opened:
                return None
            capture = {
                'schema': 'kaori.automation.combined_removed_capture.v1',
                'observed_at': clock().isoformat(),
                'binding': self.spec.binding_fingerprint,
                'worker_id': 'd' * 64,
                'gate_id': 'c' * 64,
                'worker_rows': [],
                'gate_rows': [],
                'remote_cessation_verified': False,
            }
            self.removed_proof = decode_observation(observer.accept(removed_wire(capture)))
            return self.removed_proof

    worker = FixtureWorker()
    ports = CombinedNativePorts(
        bound,
        reservation,
        reviewer.projection,
        intent.binding,
        authority,
        FixtureOwner(),
        FixturePublication(),
        observer,
        worker,
        read_pins=read_pins,
        current=lambda: True,
        clock=clock,
    )
    try:
        result = run_combined_preflight(
            intent.binding,
            req.target.targets,
            reservation,
            ports,
            worker_image_digest=selected_ee_release().config_digest,
            clock=clock,
        )
        if fault == 'lost-publication-readback':
            assert result.status == 'reconciliation_required' and not worker.opened
        elif fault in ('clock-missing', 'clock-replay'):
            assert result.status != 'partial_recorded' and not result.full_preflight_verified
            expected = [(req.target.targets[0].alias, 'begin')]
            if fault == 'clock-missing':
                expected.append((req.target.targets[0].alias, 'end'))
            assert boundary_calls == expected
        else:
            if fault == 'clock':
                assert boundary_calls == [
                    (target.alias, phase) for target in req.target.targets for phase in ('begin', 'end')
                ]
            else:
                assert not boundary_calls
            assert (
                result.status == 'partial_recorded'
                and result.local_removed
                and result.result_fingerprint
                and not result.full_preflight_verified
                and not result.execution_authorized
            )
            with db.begin():
                job = db.execute(
                    select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
                ).scalar_one()
                assert job.status == 'partially_succeeded'
            assert reviewer.closed and owner.closed and ports.post.closed
    finally:
        for channel in channels:
            channel.close()
