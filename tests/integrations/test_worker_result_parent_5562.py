"""Parent sequencing with protected-role fixture ports; no deployment or host access."""

from dataclasses import asdict, replace

import pytest

from app.bootstrap.remote_ssh_material_operator import _encoded
from app.bootstrap.result_failure_operator import ResultClosure
from app.bootstrap.result_key_operator import context_wire
from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerOutcome
from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.worker_result_key_delivery import authorize_worker_start
from scripts.devcontainer.worker_result_key_transport import authorize_committed_material
from scripts.devcontainer.worker_result_session import ResultWorkerSession
from tests.integrations.test_ssh_material_broker_5204 import material_plan  # noqa: F401


@pytest.mark.parametrize(
    'fault',
    [
        'none',
        'start_unknown',
        'material_drift',
        'material_decode',
        'material_refused',
        'duplicate',
        'removal',
        'bad_exit',
        'result_unknown',
    ],
)
def test_single_attempt_parent_order(material_plan, fault, capsys):  # noqa: F811
    from scripts.devcontainer.worker_result_parent import run_committed_attempt

    p, keys, started, plan, receipt, now = material_plan
    queued = replace(started, started_at=None, start_fingerprint=None)
    launch = LaunchIdentity(queued.scope['task_id'], queued.scope['launch_nonce'], 'a' * 64)
    offer = ResultWorkerSession(queued).offer()
    material = canonical_statement(
        {
            'schema': 'kaori.automation.committed_material_use.v1',
            'plan': b'invalid-plan'.hex() if fault == 'material_decode' else _encoded(plan).hex(),
            'receipt': {**asdict(receipt), 'expires_at': receipt.expires_at.isoformat()},
        }
    )
    events = []
    nonce = 'f' * 64
    challenge = {'kind': 'material-currentness-request', 'nonce': nonce, 'use_fingerprint': receipt.fingerprint}
    frames = [
        {'kind': 'result-key-offer', 'public_key': offer.public_key.hex(), 'proof': offer.proof.hex()},
        {'kind': 'worker-start-proof', 'proof': ('4' * 128)},
        challenge,
        challenge if fault == 'duplicate' else {'kind': 'signed-partial-result', 'wire': b'fixture-result'.hex()},
    ]

    class Ports:
        def open(self, context, deadline):
            assert context == queued and deadline == queued.expires_at
            events.append('open')

        def receive(self, deadline):
            assert deadline == queued.expires_at
            frame = frames.pop(0)
            events.append(frame['kind'])
            return frame

        def send(self, frame, deadline):
            assert deadline == queued.expires_at
            events.append(frame['kind'])

        def deliver(self, context, observed_offer):
            assert context == queued and observed_offer == offer
            events.append('deliver')
            return True

        def owner(self, request):
            events.append(request.operation)
            assert request.launch == launch
            if request.operation == 'start':
                assert request.evidence == context_wire(queued)
                return (
                    OwnerOutcome('commit-unknown')
                    if fault == 'start_unknown'
                    else OwnerOutcome('committed', started.start_fingerprint, context_wire(started))
                )
            assert request.evidence == context_wire(started)
            if request.operation == 'material':
                return OwnerOutcome('committed', receipt.fingerprint, material)
            if request.operation == 'read-material':
                if fault == 'material_refused':
                    return OwnerOutcome('refused')
                return OwnerOutcome(
                    'current', receipt.fingerprint, material + (b' ' if fault == 'material_drift' else b'')
                )
            assert request.operation == 'result'
            assert request.payload == b'fixture-result'
            assert 'removed' in events
            return (
                OwnerOutcome('commit-unknown')
                if fault == 'result_unknown'
                else OwnerOutcome('committed', 'd' * 64, b'')
            )

        def start_proof(self, context):
            assert context == started
            return authorize_worker_start(p, keys['reviewer'], started, nonce=launch.launch_nonce, now=now)

        def material_proof(self, context, wire, challenge_nonce):
            assert context == started and wire == material
            events.append('material-proof')
            return authorize_committed_material(p, keys['reviewer'], started, wire, nonce=challenge_nonce, now=now)

        def activate(self, hosts, *, deadline):
            assert deadline == plan.expires_at
            assert hosts == plan.hosts
            assert 'read-material' in events
            events.append('egress')
            return True

        def verify_active(self, hosts):
            assert hosts == plan.hosts
            return True

        def finish(self, deadline):
            events.append('exit')
            return fault != 'bad_exit'

        def remove(self, reason):
            events.append('remove')
            if fault == 'removal':
                return None
            events.append('removed')
            return ResultClosure(launch.container_id, launch.launch_nonce, reason, now, True)

        def failure(self, context, closure):
            events.append('failure')
            assert closure.local_removed and not closure.remote_cessation_verified
            assert context in (queued, started)
            return OwnerOutcome('committed', 'c' * 64, b'')

    outcome = run_committed_attempt(p, queued, launch, Ports(), clock=lambda: now, trace=True)
    trace = capsys.readouterr().out
    assert 'REMOTE_PREFLIGHT_STAGE_TIMING=result-open;' in trace
    assert 'REMOTE_PREFLIGHT_STAGE_TIMING=result-remove;' in trace
    assert 'fixture-result' not in trace
    if fault == 'none':
        assert outcome.status == 'committed'
        for phase in (
            'result-key',
            'result-start',
            'result-start-proof',
            'material-stage',
            'material-read',
            'material-plan-validation',
            'material-gate',
            'material-proof',
            'facts-receive',
            'result-finish',
            'result-commit',
        ):
            assert f'REMOTE_PREFLIGHT_STAGE_TIMING={phase};' in trace
        assert events == [
            'open',
            'result-key-offer',
            'deliver',
            'receipt-ready',
            'worker-start-proof',
            'start',
            'start-confirmed',
            'material',
            'read-material',
            'egress',
            'material-plan',
            'material-currentness-request',
            'read-material',
            'material-proof',
            'material-currentness-proof',
            'signed-partial-result',
            'exit',
            'remove',
            'removed',
            'result',
        ]
    elif fault in ('start_unknown', 'result_unknown'):
        assert outcome.status == 'commit-unknown'
        assert events.count('remove') == 1 and 'failure' not in events
    elif fault == 'removal':
        assert outcome.status == 'teardown-unverified'
        assert 'failure' not in events and 'result' not in events
    else:
        assert outcome.status == 'failed-closed'
        assert events.count('failure') == 1 and 'result' not in events
        if fault in ('material_drift', 'material_decode', 'material_refused'):
            assert 'egress' not in events
            phase = 'material-read' if fault == 'material_refused' else 'material-plan-validation'
            assert f'REMOTE_PREFLIGHT_STAGE_REFUSED={phase}' in trace
            assert 'invalid-plan' not in trace
        if fault == 'duplicate':
            assert events.count('material-proof') == 1


@pytest.mark.parametrize('drift', ['none', 'nonce', 'flag', 'fingerprint', 'trailing', 'unknown'])
def test_owner_outcome_requires_exact_private_wire(drift):
    import json

    from scripts.devcontainer.worker_result_transaction_transport import decode_owner_outcome, outcome_wire

    nonce = '9' * 64
    expected = OwnerOutcome('committed', 'a' * 64, b'')
    wire = outcome_wire(expected, nonce)
    obj = json.loads(wire)
    if drift == 'nonce':
        obj['nonce'] = '8' * 64
    elif drift == 'flag':
        obj['execution_authorized'] = True
    elif drift == 'fingerprint':
        obj['fingerprint'] = 'wrong'
    elif drift == 'unknown':
        obj['status'] = 'retry'
    wire = canonical_statement(obj) + (b' ' if drift == 'trailing' else b'')
    assert decode_owner_outcome(wire, expected_nonce=nonce) == (expected if drift == 'none' else None)


@pytest.mark.parametrize('mode', ['valid', 'noncanonical', 'duplicate_tail', 'timeout', 'bad_exit'])
def test_bound_worker_pipe_real_process(mode):
    import subprocess
    import sys
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer.worker_result_process import ResultPipe

    script = {
        'valid': 'import sys;sys.stdin.buffer.readline();print(\'{\\"kind\\":\\"ready\\"}\',flush=True)',
        'noncanonical': 'import sys;sys.stdin.buffer.readline();print(\'{ \\"kind\\": \\"ready\\"}\',flush=True)',
        'duplicate_tail': 'import sys;sys.stdin.buffer.readline();print(\'{\\"kind\\":\\"ready\\"}\\n{\\"kind\\":\\"extra\\"}\',flush=True)',
        'timeout': 'import sys,time;sys.stdin.buffer.readline();time.sleep(5)',
        'bad_exit': 'import sys;sys.stdin.buffer.readline();print(\'{\\"kind\\":\\"ready\\"}\',flush=True);sys.exit(125)',
    }[mode]
    with subprocess.Popen(
        [sys.executable, '-B', '-c', script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as process:
        pipe = ResultPipe(process)
        deadline = datetime.now(UTC) + timedelta(seconds=0.5 if mode == 'timeout' else 4)
        try:
            pipe.send({'kind': 'context'}, deadline)
            if mode in ('timeout', 'noncanonical'):
                with pytest.raises(ValueError):
                    pipe.receive(deadline)
            else:
                assert pipe.receive(deadline) == {'kind': 'ready'}
                assert pipe.finish(deadline) == (mode == 'valid')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)


@pytest.mark.parametrize('fault', ['none', 'review_error', 'db_error', 'db_drift', 'current_drift'])
def test_protected_owner_client_separates_proof_and_database(material_plan, monkeypatch, fault):  # noqa: F811
    import subprocess

    from app.bootstrap.result_transaction_operator import OwnerRequest, authorize_request
    from scripts.devcontainer import worker_result_transaction_transport as tx
    from scripts.devcontainer.worker_ledger_transport import encode_read_proof

    p, keys, started, _, _, now = material_plan
    launch = LaunchIdentity(started.scope['task_id'], started.scope['launch_nonce'], 'a' * 64)
    request = OwnerRequest('read-material', launch, started.scope, context_wire(started))
    # Use write operation to prove lost result is never retryable.
    request = replace(request, operation='material')
    scope = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    binding = tx.OwnerTransportBinding(
        p.project,
        p.cluster,
        p.source_revision,
        p.source_revision,
        'sha256:' + 'a' * 64,
        '/workspace/kaori',
        p.connection_id,
        1,
        scope,
    )
    calls = []

    def run(args, **kwargs):
        operation = args[args.index('scripts.devcontainer.worker_ledger_transport') + 1]
        nonce = args[-2]
        calls.append(operation)
        if operation == 'owner-prove':
            assert not any('postgresql-runtime' in arg for arg in args)
            assert args[args.index('--network') + 1] == 'none'
            proof = authorize_request(p, keys['reviewer'], request, nonce=nonce, now=now)
            assert proof is not None
            return subprocess.CompletedProcess(args, 1 if fault == 'review_error' else 0, encode_read_proof(proof), b'')
        assert operation == 'owner-run'
        assert not any('reviewer/identity.pem' in arg for arg in args)
        assert any('postgresql-runtime' in arg for arg in args)
        observed = tx.decode_packet(kwargs['input'], expected_nonce=nonce)
        assert observed is not None and observed[0] == tx.request_wire(request)
        return subprocess.CompletedProcess(
            args,
            1 if fault == 'db_error' else 0,
            tx.outcome_wire(
                OwnerOutcome('committed', 'c' * 64, b'fixture'), nonce if fault != 'db_drift' else '0' * 64
            ),
            b'',
        )

    monkeypatch.setattr(subprocess, 'run', run)

    def current():
        return fault != 'current_drift' or not calls

    result = tx.call_owner_transport(p, binding, request, current=current, clock=lambda: now)
    assert result.status == (
        'committed'
        if fault == 'none'
        else 'refused'
        if fault in ('review_error', 'current_drift')
        else 'commit-unknown'
    )
    assert calls == (['owner-prove'] if fault in ('review_error', 'current_drift') else ['owner-prove', 'owner-run'])
