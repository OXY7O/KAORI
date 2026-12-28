"""Combined private worker frames and strict codecs with real disposable owner proof."""

import json
from collections import deque
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_remote_combined_technical_controller_4800 import _fixture_launch
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_material_4800 import _plan
from test_remote_combined_technical_replacement_owner_4800 import prepare_replacement_fixture
from test_remote_combined_technical_stream_4800 import _combined, _feed
from test_remote_technical_signed_handoff_4800 import _envelope

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_technical_broker as broker
from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation import remote_combined_technical_material as material
from app.infrastructure_automation import remote_combined_technical_replacement as replacement
from app.infrastructure_automation import remote_combined_technical_transport as transport
from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedKeyOffer,
    CombinedWorkerAuthority,
    combined_start_statement,
)
from scripts.devcontainer import worker_combined_technical_runtime as runtime
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority

_PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
_PIN = 'c' * 64


def clock():
    return datetime.now(UTC)


class FixturePipe:
    """Dynamic parent transport with real DB stages; no native broker/host access."""

    def __init__(self, fixture, monkeypatch, drift):
        self.session, self.values, self.state, self.now = fixture
        self.binding = self.values['binding']
        self.targets = self.values['targets']
        self.monkeypatch = monkeypatch
        self.drift = drift
        self.sent = []
        self.frames = deque()
        self.task = str(uuid4())
        self.authority = self.state[0]
        with self.session.begin():
            self.attempt = ctl.stage_combined_attempt(**self.values, now=clock())
            assert self.attempt is not None
        self.intake = transport.CombinedWorkerIntake(self.binding, self.targets, self.attempt, self.task, clock())
        frame = {'kind': 'combined-intake', 'wire': transport.intake_wire(self.intake).hex()}
        if drift == 'legacy-frame':
            frame['kind'] = 'queued-context'
        elif drift == 'intake-field':
            row = json.loads(bytes.fromhex(frame['wire']))
            row['unexpected'] = True
            frame['wire'] = canonical_statement(row).hex()
        self.queue(frame)

    def queue(self, frame):
        self.frames.append(canonical_statement(frame) + b'\n')

    def readline(self, maximum):
        return self.frames.popleft()[:maximum] if self.frames else b''

    def flush(self):
        pass

    def write(self, raw):
        frame = json.loads(raw)
        self.sent.append(frame['kind'])
        if frame['kind'] == 'combined-key-offer':
            offer = CombinedKeyOffer(bytes.fromhex(frame['public_key']), bytes.fromhex(frame['signature']))
            receipt = _envelope(
                {
                    'schema': 'kaori.automation.combined_technical_result_key.v1',
                    'purpose': 'combined_technical_observation_result',
                    'state': 'active',
                    'binding': self.binding.statement(),
                    'public_key': offer.public_key.hex(),
                    'issued_at': self.intake.started_at.isoformat(),
                    'expires_at': self.attempt.consumed.expires_at.isoformat(),
                },
                self.state[1],
            )
            owner = CombinedWorkerAuthority(
                self.binding.statement()['parameter_fingerprint'],
                self.task,
                self.authority.result_root_key,
                receipt,
                self.authority.reviewer_key,
                self.authority.reviewer_authority_ref,
            )
            statement = combined_start_statement(
                self.binding, self.task, owner, self.intake.started_at, self.attempt.consumed.expires_at
            )
            from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation

            observation = _fixture_launch(
                self.values,
                self.state,
                self.attempt,
                offer,
                self.intake.started_at,
                CombinedLaunchReservation(self.task, '7' * 64),
            )
            self.start = ctl.CombinedWorkerStartEvidence(
                offer, owner, self.state[2].sign(statement), self.intake.started_at, observation
            )
            with self.session.begin():
                self.started = ctl.stage_combined_worker_start(**self.values, start=self.start, now=clock())
                assert self.started is not None
            start = replace(self.start, reviewer_signature=b'x' * 64) if self.drift == 'start-signature' else self.start
            self.queue({'kind': 'combined-start-confirmed', 'wire': transport.start_wire(start, self.started).hex()})
        elif frame['kind'] == 'combined-start-accepted':
            assert frame['start_fingerprint'] == self.started.start_fingerprint
            review, signature, _members = prepare_replacement_fixture(
                self.session, self.values, self.state, self.now, self.attempt, self.started, self.monkeypatch
            )
            with self.session.begin():
                self.proof = replacement.stage_combined_credential_replacement(
                    **self.values, start=self.start, review=review, reviewer_signature=signature, now=clock()
                )
                assert self.proof is not None
            self.state[0] = replace(self.state[0], replacement_evidence=self.proof)
            self.plan = _plan(self.values, self.proof, self.now, self.state)
            self.monkeypatch.setattr(material, 'resolve_current_combined_material_plan', lambda **kw: self.plan)
            self.monkeypatch.setattr(
                transport,
                'resolve_deployment_authority',
                lambda scope, **kw: self.plan.native.deployment if scope == self.plan.native.deployment.scope else None,
            )
            with self.session.begin():
                self.receipt = material.stage_combined_material_use(**self.values, start=self.start, now=clock())
                assert self.receipt is not None
            proof, plan, receipt = self.proof, self.plan, self.receipt
            if self.drift == 'replacement-signature':
                proof = replace(proof, reviewer_signature=b'x' * 64)
            if self.drift == 'material-host':
                plan = replace(plan, hosts=(replace(plan.hosts[0], address='10.0.1.7'), *plan.hosts[1:]))
            if self.drift == 'material-marker':
                receipt = replace(receipt, fingerprint='f' * 64)
            if self.drift == 'deployment-ref':
                self.monkeypatch.setattr(transport, 'resolve_deployment_authority', lambda *a, **kw: None)
            self.queue({'kind': 'combined-material', 'wire': transport.material_wire(proof, plan, receipt).hex()})
        elif frame['kind'] == 'combined-material-currentness-request':
            assert frame['use_fingerprint'] == self.receipt.fingerprint
            nonce = frame['nonce']
            with self.session.begin():
                proof = broker.authorize_combined_material_read(
                    **self.values,
                    start=self.start,
                    reviewer_key=self.state[2],
                    project=_PROJECT,
                    broker_public_sha256=_PIN,
                    nonce=nonce,
                    now=clock(),
                )
                assert proof is not None
            self.queue(
                {
                    'kind': 'combined-material-currentness-proof',
                    'nonce': '0' * 64 if self.drift == 'foreign-nonce' else nonce,
                    'statement': proof.statement.hex(),
                    'signature': proof.signature.hex(),
                }
            )
        elif frame['kind'] == 'combined-signed-partial-result':
            self.result = bytes.fromhex(frame['wire'])
        else:
            pytest.fail('unexpected protected frame')
        return len(raw)


@pytest.mark.parametrize(
    'drift',
    [
        None,
        'legacy-frame',
        'intake-field',
        'start-signature',
        'replacement-signature',
        'material-host',
        'material-marker',
        'deployment-ref',
        'foreign-nonce',
        'wrong-root',
        'wrong-mount-attempt',
    ],
)
def test_combined_exact_worker_protocol_no_legacy_or_foreign_proof(controller, monkeypatch, drift):
    pipe = FixturePipe(controller, monkeypatch, drift)
    used = []

    def collect(**args):
        used.append(True)
        assert args['binding'] == pipe.binding and args['plan'] == pipe.plan and args['receipt'] == pipe.receipt
        if args['read_current_worker']() != pipe.start.authority:
            return None
        return args['session'].finish(
            _feed(_combined()).finish(status='successful', rc=0), read_current=args['read_current_worker'], clock=clock
        )

    monkeypatch.setattr(runtime, 'collect_combined_worker_result', collect)
    authority = replace(pipe.authority, result_root_key=b'x' * 32) if drift == 'wrong-root' else pipe.authority
    mounted_attempt = (
        replace(pipe.attempt, consumption_fingerprint='0' * 64) if drift == 'wrong-mount-attempt' else pipe.attempt
    )
    mounted = MountedCombinedAuthority(
        authority, pipe.binding, pipe.targets, mounted_attempt, CombinedLaunchReservation(pipe.task, 'a' * 64)
    )
    code = runtime.run_combined_worker_protocol(
        mounted,
        reader=pipe,
        writer=pipe,
        expected_task_id=pipe.task,
        expected_connection_id=pipe.binding.connection_id,
        project=_PROJECT,
        broker_public_sha256=_PIN,
        source_path='/fixture',
        clock=clock,
        read_current_mount=lambda: mounted,
    )
    assert code == (0 if drift is None else 125)
    if drift is None:
        assert pipe.sent[0:2] == ['combined-key-offer', 'combined-start-accepted']
        assert pipe.sent[-1] == 'combined-signed-partial-result'
        assert pipe.result and used
        assert pipe.sent.count('combined-material-currentness-request') >= 2
    else:
        assert 'combined-signed-partial-result' not in pipe.sent
        if drift != 'foreign-nonce':
            assert not used
