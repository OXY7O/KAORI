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
