"""Source-only protected attempt orchestration: prewarm before measurement, never retry."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest

from app.bootstrap.result_failure_operator import ResultClosure
from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerOutcome
from app.bootstrap.runtime_decision_operator import encode_projection, project_current_decisions
from scripts.devcontainer import preflight_refusal_stage as refusal
from scripts.devcontainer import result_controller_attempt as svc
from scripts.devcontainer.result_controller_binding import ResultControllerBinding
from tests.integrations.test_runtime_decision_delivery_5562 import current  # noqa: F401
from tests.integrations.test_worker_result_connected_5562 import binding


@pytest.mark.parametrize(
    'fault', ['none', 'stale', 'missing', 'changed', 'projector_error', 'keys_refused', 'observer_refused']
)
def test_prepared_roles_before_one_fresh_measurement(current, monkeypatch, capsys, fault):  # noqa: F811
    p, _, ledger, prep, review, scope, now, _ = current
    projection = project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None
    b = binding(p)
    launch = LaunchIdentity(str(uuid4()), 'b' * 64, 'c' * 64)
    events = []
    stable = True
    controller = ResultControllerBinding(p, b, lambda: stable)

    class Gate:
        binding = SimpleNamespace(project=p.project, image='sha256:' + 'a' * 64)

        def closed_namespace(self):
            events.append('closed')
            return 'container:' + 'd' * 64

    class Worker:
        @classmethod
        def prepare(cls, *_args, **kwargs):
            assert kwargs['task_id'] == launch.task_id
            events.append('worker')
            return cls()

        def observe_created(self):
            events.append('observe')
            return launch

        def remove(self, reason):
            events.append('remove')
            return ResultClosure(launch.container_id, launch.launch_nonce, reason, now, True, False)

    class Role:
        names: tuple[str, ...] = ()

        def __init__(self, _binding, _launch, *, current):
            assert _binding == b and _launch == launch and current()
            self.closed = False
            self.clients: dict[str, Any] = {}

        def prepare(self):
            events.append(self.names[0])
            if self.names[0] == 'custody' and fault == 'keys_refused':
                self.closed = True
                raise ValueError('fixture refusal')
            self.clients = {k: object() for k in self.names}

        def close(self):
            events.append('close-' + self.names[0])
            self.closed = True
            return True

    class Ledger(Role):
        names = ('reviewer', 'owner')

    class Keys(Role):
        names = ('custody', 'writer')

    class Observers(Role):
        names = ('activation', 'cessation')

        def __init__(self, _binding, _launch, *, broker_pin, gate_image, current):
            assert broker_pin == 'e' * 64 and gate_image == 'sha256:' + 'a' * 64
            super().__init__(_binding, _launch, current=current)

        def prepare(self):
            if fault == 'observer_refused':
                self.closed = True
                raise ValueError('fixture refused')
            super().prepare()

    monkeypatch.setattr(svc, 'ResultWorkerLifecycle', Worker)
    monkeypatch.setattr(svc, 'PrewarmedLedger', Ledger)
    monkeypatch.setattr(svc, 'PrewarmedResultKeys', Keys)
    monkeypatch.setattr(svc, 'PrewarmedResultObservers', Observers)

    def run(_p, _binding, _projection, worker, **kwargs):
        events.append('connected')
        assert _p == p and _binding == b and _projection == projection
        assert kwargs['prewarmed'].clients.keys() == {'reviewer', 'owner'}
        assert kwargs['key_roles'].clients.keys() == {'custody', 'writer'}
        assert kwargs['observers'].clients.keys() == {'activation', 'cessation'}
        return OwnerOutcome('committed', 'e' * 64, b'')

    monkeypatch.setattr(svc, 'run_connected_attempt', run)
    stamp = now if fault == 'stale' else now - timedelta(seconds=3)
    ready = False

    def clock():
        return now if ready else stamp

    if fault in ('keys_refused', 'observer_refused'):
        with pytest.raises(ValueError):
            svc.prepare_result_attempt(
                controller, cast(Any, Gate()), task_id=launch.task_id, broker_pin='e' * 64, clock=clock
            )
        assert 'close-reviewer' in events and 'remove' in events and 'connected' not in events
        return
    attempt = svc.prepare_result_attempt(
        controller, cast(Any, Gate()), task_id=launch.task_id, broker_pin='e' * 64, clock=clock
    )
    ready = True
    assert events.index('reviewer') < events.index('custody')

    def measure():
        nonlocal stable
        events.append('fresh')
        if fault == 'projector_error':
            raise ValueError('fixture failure')
        if fault == 'changed':
            stable = False
        return None if fault == 'missing' else projection

    result = attempt.execute(measure)
    assert result.status == ('committed' if fault == 'none' else 'refused')
    assert events.count('fresh') == 1 and events.index('custody') < events.index('fresh')
    assert events.index('activation') < events.index('fresh')
    if fault != 'none':
        assert 'connected' not in events and events.count('remove') == 1
        assert 'close-reviewer' in events and 'close-custody' in events and 'close-activation' in events
    emitted = capsys.readouterr().out
    if fault == 'projector_error':
        assert 'REMOTE_PREFLIGHT_STAGE_REFUSED=fresh-measurement' in emitted
        assert 'fixture failure' not in emitted
    elif fault in ('missing', 'stale', 'changed'):
        assert 'REMOTE_PREFLIGHT_STAGE_REFUSED=projection-validation' in emitted
    else:
        assert 'REMOTE_PREFLIGHT_STAGE_REFUSED=' not in emitted
    assert attempt.execute(measure).status == 'refused' and events.count('fresh') == 1


@pytest.mark.parametrize('fault', ['none', 'nonce', 'wrong_scope', 'drift', 'refused'])
def test_projection_reader_exact_current_request(current, monkeypatch, fault):  # noqa: F811
    p, _, ledger, prep, review, scope, now, _ = current
    projection = project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None
    calls = []
    c = ResultControllerBinding(p, binding(p), lambda: not (fault == 'drift' and calls))

    def read(project, connection, *, decision):
        assert (project, connection, decision) == (p.project, p.connection_id, scope)
        calls.append(True)
        return {
            'nonce': '2' * 64 if fault == 'nonce' else projection.nonce,
            'state': 'not_qualified' if fault == 'refused' else 'current',
            'wire': encode_projection(
                replace(projection, scope={**scope, 'runtime_identity': '3' * 64})
                if fault == 'wrong_scope'
                else projection
            ).hex(),
        }

    monkeypatch.setattr(svc, 'collect_current_ledger', read)
    assert svc.read_current_projection(c, scope, clock=lambda: now) == (projection if fault == 'none' else None)
    assert len(calls) == 1


def test_refusal_stage_exposes_only_fixed_label_and_propagates_original_exception(capsys):
    failure = ValueError('PRIVATE_PAYLOAD_SENTINEL')
    with pytest.raises(ValueError) as caught:
        with refusal.refusal_stage(refusal.RefusalStage.PRODUCER_POOL_READY):
            raise failure
    assert caught.value is failure
    assert capsys.readouterr().out == 'REMOTE_PREFLIGHT_STAGE_REFUSED=producer-pool-ready\n'
    with pytest.raises(ValueError):
        with refusal.refusal_stage(refusal.RefusalStage.PRODUCER_POOL_READY, enabled=False):
            raise failure
    assert capsys.readouterr().out == ''


def test_timing_stage_uses_fixed_label_only_and_never_masks_failure(capsys):
    from datetime import UTC, datetime, timedelta

    failure = ValueError('PRIVATE_PAYLOAD_SENTINEL')
    times = iter((10.0, 10.125))
    now = datetime(2026, 12, 27, tzinfo=UTC)
    with pytest.raises(ValueError) as caught:
        with refusal.timing_stage(
            refusal.RefusalStage.RUNTIME_DECISION_SIGNERS,
            deadline=now + timedelta(seconds=2),
            monotonic=lambda: next(times),
            clock=lambda: now,
        ):
            raise failure
    assert caught.value is failure
    assert capsys.readouterr().out == (
        'REMOTE_PREFLIGHT_STAGE_TIMING=runtime-decision-signers; status=error; elapsed_ms=125; remaining_ms=2000\n'
    )


def test_timing_stage_does_not_emit_when_disabled(capsys):
    with refusal.timing_stage(refusal.RefusalStage.RUNTIME_DECISION_SIGNERS, enabled=False):
        pass
    assert capsys.readouterr().out == ''
