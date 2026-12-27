"""Existing receipt-only producer and protected prepared result seam."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.bootstrap.result_transaction_operator import OwnerOutcome
from app.bootstrap.runtime_decision_operator import project_current_decisions
from scripts.devcontainer.result_controller_binding import ResultControllerBinding
from scripts.devcontainer.worker_evidence_launcher import execute_prepared_measurement, main
from tests.integrations.test_runtime_decision_delivery_5562 import current  # noqa: F401
from tests.integrations.test_worker_result_connected_5562 import binding


@pytest.mark.parametrize(
    'fault', ['none', 'project', 'cluster', 'source', 'image', 'checkout', 'connection', 'current', 'cleanup']
)
def test_prepared_measurement_requires_exact_bound_producer(current, fault):  # noqa: F811
    p, _, ledger, prep, review, scope, now, _ = current
    projection = project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None
    b = binding(p)
    other = replace(b, **{fault: 'different'}) if fault in ('project', 'cluster', 'source', 'image', 'checkout') else b
    if fault == 'connection':
        other = replace(b, connection_id=b.connection_id + 1)
    controller = ResultControllerBinding(p, other, lambda: fault not in ('current', 'cleanup'))
    events = []

    def execute(projector):
        events.append('execute')
        assert projector() == projection
        return OwnerOutcome('committed', 'a' * 64, b'')

    def abandon():
        events.append('abandon')
        return fault != 'cleanup'

    attempt = SimpleNamespace(controller=controller, execute=execute, abandon=abandon)

    def prepare():
        events.append('prepare')
        return cast(Any, attempt)

    def produce(actual):
        assert actual.controller == controller
        events.append('produce')
        return projection

    result = execute_prepared_measurement(
        prepare,
        produce,
        project=b.project,
        cluster=b.cluster,
        source=b.source,
        image=b.image,
        checkout=b.checkout,
        connection_id=b.connection_id,
    )
    if fault == 'none':
        assert result.status == 'committed' and events == ['prepare', 'execute', 'produce']
    else:
        assert result.status == ('teardown-unverified' if fault == 'cleanup' else 'refused') and events == [
            'prepare',
            'abandon',
        ]


@pytest.mark.parametrize(
    'measurement,deliver,decisions', [(False, False, False), (True, False, False), (True, True, False)]
)
def test_receipt_only_cli_cannot_prepare_attempt(measurement, deliver, decisions):
    def no_factory():
        raise AssertionError('factory cannot run without paired delivery')

    with pytest.raises(ValueError, match='requires paired delivery'):
        main('fixture', 1, measurement=measurement, deliver=deliver, decisions=decisions, prepare_result=no_factory)


def test_guarded_input_reads_are_independent_and_exact_deadline():
    from datetime import UTC, datetime, timedelta
    from threading import Event

    from scripts.devcontainer.worker_evidence_launcher import _read_guarded_inputs

    ledger_started, observer_started = Event(), Event()
    events = []

    def check_current():
        events.append('current')

    def ledger():
        ledger_started.set()
        assert observer_started.wait(2), 'observer must be independently concurrent'
        return b'fresh-ledger'

    def observer():
        observer_started.set()
        assert ledger_started.wait(2), 'ledger must be independently concurrent'
        return b'fresh-observer'

    deadline = datetime.now(UTC) + timedelta(seconds=5)
    assert _read_guarded_inputs(check_current, ledger, observer, deadline) == (b'fresh-ledger', b'fresh-observer')
    assert events == ['current', 'current']
    with pytest.raises(ValueError):
        _read_guarded_inputs(check_current, ledger, observer, datetime.now(UTC) - timedelta(seconds=1))
    assert events == ['current', 'current']


def test_guarded_input_fault_never_yields_partial_proof():
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer.worker_evidence_launcher import _read_guarded_inputs

    def deny():
        raise ValueError('fresh proof refused')

    with pytest.raises(ValueError):
        _read_guarded_inputs(lambda: None, deny, lambda: b'observer', datetime.now(UTC) + timedelta(seconds=5))


def test_final_projection_and_producer_teardown_overlap_and_gate_result():
    from datetime import UTC, datetime, timedelta
    from threading import Event

    from scripts.devcontainer.worker_evidence_launcher import _final_projection_and_teardown

    read_started, close_started = Event(), Event()

    def read():
        read_started.set()
        assert close_started.wait(1)
        return 'exact freshly authenticated projection'

    def close():
        close_started.set()
        assert read_started.wait(1)
        return True

    assert (
        _final_projection_and_teardown(lambda: True, read, close, datetime.now(UTC) + timedelta(seconds=10))
        == 'exact freshly authenticated projection'
    )


@pytest.mark.parametrize('failure', ('close', 'projection', 'drift', 'expired'))
def test_final_projection_requires_verified_cleanup_and_original_deadline(failure):
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer.worker_evidence_launcher import _final_projection_and_teardown

    closed = []

    def close():
        closed.append(True)
        return failure != 'close'

    def read():
        if failure == 'projection':
            raise ValueError('fixture projection refused')
        return 'projection'

    deadline = datetime.now(UTC) + timedelta(seconds=-1 if failure == 'expired' else 15)
    with pytest.raises(ValueError):
        _final_projection_and_teardown(lambda: failure != 'drift', read, close, deadline)
    assert closed == [True]
