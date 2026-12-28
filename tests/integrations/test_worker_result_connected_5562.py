"""Connected protected transport: exact role separation, currentness and no retry."""

import json
import subprocess
from datetime import timedelta

import pytest

from app.bootstrap.result_failure_operator import ResultClosure, closure_ref
from app.bootstrap.result_key_operator import context_wire, result_read_ref
from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerOutcome, failure_wire
from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.worker_authority_principals import RoleProof, role_statement
from scripts.devcontainer.worker_ledger_transport import encode_read_proof
from scripts.devcontainer.worker_result_transaction_transport import OwnerTransportBinding
from tests.integrations.test_result_worker_delivery_5557 import context as template_context  # noqa: F401
from tests.integrations.test_runtime_decision_delivery_5562 import current  # noqa: F401
from tests.integrations.test_ssh_material_broker_5204 import material_plan  # noqa: F401


def binding(p):
    return OwnerTransportBinding(
        p.project,
        p.cluster,
        p.source_revision,
        p.source_revision,
        'sha256:' + 'a' * 64,
        '/workspace/kaori',
        p.connection_id,
        1,
        {
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
        },
    )


def signed(p, keys, role, operation, ref, nonce, now):
    statement = role_statement(
        p,
        role=role,
        operation=operation,
        content_ref=ref,
        nonce=nonce,
        issued_at=now,
        expires_at=now + timedelta(seconds=30),
    )
    return RoleProof(statement, keys[role].sign(statement), nonce)


@pytest.mark.parametrize('fault', ['none', 'wrong_observer', 'proof_error', 'lost_commit', 'drift'])
def test_failure_transport_separates_roles_and_never_retries(material_plan, monkeypatch, fault):  # noqa: F811
    from scripts.devcontainer import worker_result_transaction_transport as tx

    p, keys, context, _, _, now = material_plan
    launch = LaunchIdentity(context.scope['task_id'], context.scope['launch_nonce'], 'a' * 64)
    closure = ResultClosure(launch.container_id, launch.launch_nonce, 'denied', now, True)
    ref = closure_ref(context, closure)
    observer = signed(
        p, keys, 'observer', 'observe-result-cessation', '0' * 64 if fault == 'wrong_observer' else ref, '9' * 64, now
    )
    calls = []

    def run(args, **kwargs):
        op = args[args.index('scripts.devcontainer.worker_ledger_transport') + 1]
        nonce = args[-2]
        calls.append(op)
        if op == 'owner-failure-prove':
            assert args[args.index('--network') + 1] == 'none'
            assert not any('postgresql-runtime' in x for x in args)
            assert kwargs['input'] == tx.failure_review_packet(failure_wire(context, launch, closure), observer)
            proof = tx.sign_request(p, keys['reviewer'], op, nonce, kwargs['input'], now=now)
            assert proof is not None
            return subprocess.CompletedProcess(args, int(fault == 'proof_error'), encode_read_proof(proof), b'')
        assert op == 'owner-failure-run'
        assert not any('reviewer/identity.pem' in x for x in args)
        assert any('postgresql-runtime' in x for x in args)
        packet = tx.decode_packet(kwargs['input'], expected_nonce=nonce)
        assert packet is not None and packet[0] == failure_wire(context, launch, closure) and packet[2] == observer
        if fault == 'lost_commit':
            raise subprocess.TimeoutExpired(args, 1)
        return subprocess.CompletedProcess(
            args, 0, tx.outcome_wire(OwnerOutcome('committed', 'b' * 64, b''), nonce), b''
        )

    monkeypatch.setattr(subprocess, 'run', run)
    outcome = tx.call_failure_transport(
        p,
        binding(p),
        context,
        launch,
        closure,
        observer,
        current=lambda: not (fault == 'drift' and len(calls) == 2),
        clock=lambda: now,
    )
    assert (
        outcome.status
        == {
            'none': 'committed',
            'wrong_observer': 'refused',
            'proof_error': 'refused',
            'lost_commit': 'commit-unknown',
            'drift': 'committed-unverified',
        }[fault]
    )
    assert len(calls) == {'wrong_observer': 0, 'proof_error': 1}.get(fault, 2)


@pytest.mark.parametrize('fault', ['none', 'wrong_proof', 'wrong_nonce', 'noncanonical', 'changed', 'expired'])
def test_fresh_result_read_requires_exact_scope_and_role(material_plan, monkeypatch, fault):  # noqa: F811
    from scripts.devcontainer.worker_result_connected import read_current_result

    p, keys, context, _, _, now = material_plan
    calls = []

    def run(args, **kwargs):
        op = args[args.index('scripts.devcontainer.worker_ledger_transport') + 1]
        nonce = args[-2]
        calls.append(op)
        packet = json.loads(kwargs['input'])
        assert packet['scope'] == context.scope
        assert 0 < kwargs['timeout'] <= 60
        if op == 'result-prove':
            assert args[args.index('--network') + 1] == 'none'
            assert not any('postgresql-runtime' in x for x in args)
            proof = signed(
                p,
                keys,
                'reviewer',
                'read-result-key',
                '0' * 64 if fault == 'wrong_proof' else result_read_ref(p, context.scope),
                nonce,
                now,
            )
            return subprocess.CompletedProcess(args, 0, encode_read_proof(proof), b'')
        assert op == 'result-read'
        assert not any('reviewer/identity.pem' in x for x in args)
        assert any('postgresql-runtime' in x for x in args)
        out = canonical_statement(
            {
                'schema': 'kaori.automation.result_key_transport_result.v1',
                'nonce': '0' * 64 if fault == 'wrong_nonce' else nonce,
                'state': 'current',
                'wire': context_wire(context).hex(),
            }
        )
        return subprocess.CompletedProcess(args, 0, out + (b' ' if fault == 'noncanonical' else b''), b'')

    monkeypatch.setattr(subprocess, 'run', run)
    result = read_current_result(
        p,
        binding(p),
        context,
        current=lambda: not (fault == 'changed' and len(calls) == 2),
        clock=lambda: context.expires_at if fault == 'expired' else now,
    )
    assert result == (context if fault == 'none' else None)
    assert len(calls) == {'wrong_proof': 1, 'expired': 0}.get(fault, 2)


@pytest.mark.parametrize('fault', ['none', 'wrong_ref', 'stale', 'lost'])
def test_observer_transport_uses_separate_role_and_exact_closure(material_plan, monkeypatch, fault):  # noqa: F811
    from scripts.devcontainer.worker_result_connected import observe_transport
    from scripts.devcontainer.worker_result_observer import observer_packet

    p, keys, context, _, _, now = material_plan
    launch = LaunchIdentity(context.scope['task_id'], context.scope['launch_nonce'], 'a' * 64)
    closure = ResultClosure(launch.container_id, launch.launch_nonce, 'denied', now, True)
    raw = failure_wire(context, launch, closure)
    ref = closure_ref(context, closure)
    capture, removed = {'synthetic': 'created'}, {'synthetic': 'removed'}
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert args[args.index('--network') + 1] == 'none'
        assert any('observer/identity.pem' in x for x in args)
        assert not any('reviewer/identity.pem' in x or 'postgresql-runtime' in x for x in args)
        assert kwargs['input'] == observer_packet(raw, capture, removed)
        nonce = args[-1]
        proof = signed(
            p, keys, 'observer', 'observe-result-cessation', '0' * 64 if fault == 'wrong_ref' else ref, nonce, now
        )
        return subprocess.CompletedProcess(args, int(fault == 'lost'), encode_read_proof(proof), b'')

    monkeypatch.setattr(subprocess, 'run', run)
    proof = observe_transport(
        p,
        binding(p),
        raw,
        capture,
        broker_pin='b' * 64,
        gate_image='sha256:' + 'c' * 64,
        removed=removed,
        current=lambda: True,
        clock=lambda: now + timedelta(seconds=61) if fault == 'stale' else now,
    )
    assert (proof is not None) == (fault == 'none')
    assert len(calls) == (0 if fault == 'stale' else 1)


@pytest.mark.parametrize('fault', ['none', 'wrong_launch', 'wrong_ref', 'expired', 'refused'])
def test_prepared_observer_never_falls_back(material_plan, monkeypatch, fault):  # noqa: F811
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.devcontainer.worker_result_connected import observe_transport
    from scripts.devcontainer.worker_result_observer import observer_packet

    p, keys, context, _, _, now = material_plan
    launch = LaunchIdentity(context.scope['task_id'], context.scope['launch_nonce'], 'a' * 64)
    closure = ResultClosure(launch.container_id, launch.launch_nonce, 'denied', now, True)
    raw = failure_wire(context, launch, closure)
    ref = closure_ref(context, closure)
    capture, removed = {'synthetic': 'created'}, {'synthetic': 'removed'}
    b = binding(p)
    calls = []

    def exchange(purpose, body, deadline):
        calls.append(purpose)
        assert purpose == 'cessation' and body == observer_packet(raw, capture, removed)
        if fault == 'refused':
            raise ValueError('fixture refusal')
        proof = signed(
            p, keys, 'observer', 'observe-result-cessation', '0' * 64 if fault == 'wrong_ref' else ref, '8' * 64, now
        )
        return encode_read_proof(proof)

    def cold(*args, **kwargs):
        pytest.fail('prewarmed authority may never invoke a cold observer')

    monkeypatch.setattr(subprocess, 'run', cold)
    observers = SimpleNamespace(
        binding=b,
        launch=replace(launch, container_id='f' * 64) if fault == 'wrong_launch' else launch,
        broker_pin='b' * 64,
        gate_image='sha256:' + 'c' * 64,
        closed=False,
        nonces={'cessation': '8' * 64},
        call=exchange,
    )
    proof = observe_transport(
        p,
        b,
        raw,
        capture,
        broker_pin='b' * 64,
        gate_image='sha256:' + 'c' * 64,
        removed=removed,
        current=lambda: True,
        observers=observers,
        clock=lambda: now + timedelta(seconds=61) if fault == 'expired' else now,
    )
    assert (proof is not None) == (fault == 'none')
    assert len(calls) == (0 if fault in ('wrong_launch', 'expired') else 1)


def test_committed_failure_wire_has_terminal_empty_payload(material_plan, monkeypatch):  # noqa: F811
    from scripts.devcontainer import worker_result_transaction_transport as tx

    p, keys, context, _, _, now = material_plan
    launch = LaunchIdentity(context.scope['task_id'], context.scope['launch_nonce'], 'a' * 64)
    closure = ResultClosure(launch.container_id, launch.launch_nonce, 'denied', now, True)
    raw = failure_wire(context, launch, closure)
    ref = closure_ref(context, closure)
    observer = signed(p, keys, 'observer', 'observe-result-cessation', ref, '8' * 64, now)
    reviewer = signed(p, keys, 'reviewer', 'confirm-result-failure', ref, '9' * 64, now)
    monkeypatch.setattr(tx, 'decode_failure_wire', lambda *a, **k: (context, launch, closure))
    monkeypatch.setattr(tx, 'commit_failure', lambda *a, **k: OwnerOutcome('committed', 'd' * 64))
    outcome = tx.execute_owner_packet(
        p, ('', '', b'', b''), 'owner-failure-run', reviewer.nonce, tx.owner_packet(raw, reviewer, observer)
    )
    assert tx.decode_owner_outcome(tx.outcome_wire(outcome, reviewer.nonce), expected_nonce=reviewer.nonce) == (
        OwnerOutcome('committed', 'd' * 64, b'')
    )


@pytest.mark.parametrize(
    'fault', ['none', 'uncertain', 'bad_context', 'no_observer', 'remove_failure', 'parent_refused']
)
def test_connected_activation_never_starts_unverified_attempt(current, template_context, monkeypatch, fault):  # noqa: F811
    from dataclasses import replace
    from types import SimpleNamespace
    from typing import cast

    from app.bootstrap.runtime_decision_operator import project_current_decisions
    from scripts.devcontainer import worker_result_connected as connected
    from scripts.devcontainer.worker_authority_principals import appointment_fingerprint
    from scripts.devcontainer.worker_result_launch import ResultWorkerLifecycle

    p, keys, ledger, prep, review, scope, now, _ = current
    projection = project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None
    _, _, template, _ = template_context
    queued = replace(
        template,
        appointment=appointment_fingerprint(p),
        project=p.project,
        connection_id=p.connection_id,
        scope={
            **template.scope,
            **{k: scope[k] for k in ('request_fingerprint', 'worker_identity', 'runtime_identity')},
        },
        measurement=prep.measurement,
        binding=replace(template.binding, runtime_evidence_fingerprint=prep.measurement.fingerprint),
        expires_at=projection.expires_at,
    )
    launch = LaunchIdentity(queued.scope['task_id'], queued.scope['launch_nonce'], 'e' * 64)
    events = []

    class Worker:
        def __init__(self):
            self.p = p
            self.identity = launch
            self.spec = SimpleNamespace(checkout='/workspace/kaori', broker_pin='b' * 64)
            self.gate = SimpleNamespace(binding=SimpleNamespace(image='sha256:' + 'c' * 64))

        def observe_created(self):
            return launch

        def remove(self, reason):
            events.append('removed')
            return (
                None
                if fault == 'remove_failure'
                else ResultClosure(launch.container_id, launch.launch_nonce, reason, now, True)
            )

    worker = Worker()
    monkeypatch.setattr(connected, 'capture_created', lambda w: {'created': True})
    monkeypatch.setattr(
        connected, 'observe_transport', lambda *a, **k: None if fault in ('no_observer', 'remove_failure') else object()
    )

    def activate(*args, **kwargs):
        req = args[2]
        assert req.operation == 'activate' and req.launch == launch
        events.append('activate')
        if fault == 'uncertain':
            return OwnerOutcome('commit-unknown')
        observed = (
            replace(queued, scope={**queued.scope, 'launch_nonce': '0' * 64}) if fault == 'bad_context' else queued
        )
        return OwnerOutcome('committed', queued.checkpoint_fingerprint, context_wire(observed))

    def parent(p, ctx, ident, ports, **kwargs):
        assert ctx == queued and ident == launch and ports.worker is worker
        events.append('start')
        return OwnerOutcome('refused') if fault == 'parent_refused' else OwnerOutcome('committed', 'f' * 64)

    def failure(self, context, closure):
        assert context == queued and closure.local_removed
        events.append('failure')
        return OwnerOutcome('committed', 'f' * 64, b'')

    monkeypatch.setattr(connected.ConnectedParentPorts, 'failure', failure)
    monkeypatch.setattr(connected, 'call_owner_transport', activate)
    monkeypatch.setattr(connected, 'run_committed_attempt', parent)
    result = connected.run_connected_attempt(
        p, binding(p), projection, cast(ResultWorkerLifecycle, worker), current=lambda: True, clock=lambda: now
    )

    assert (
        result.status
        == {
            'none': 'committed',
            'uncertain': 'commit-unknown',
            'bad_context': 'committed-unverified',
            'no_observer': 'refused',
            'remove_failure': 'teardown-unverified',
            'parent_refused': 'failed-closed',
        }[fault]
    )
    expected = {
        'none': ['activate', 'start'],
        'uncertain': ['activate', 'removed'],
        'bad_context': ['activate', 'removed'],
        'no_observer': ['removed'],
        'remove_failure': ['removed'],
        'parent_refused': ['activate', 'start', 'removed', 'failure'],
    }
    assert events == expected[fault]
