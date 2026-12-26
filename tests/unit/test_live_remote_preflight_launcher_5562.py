"""Exact live launcher admission, source and one-use enter/close contract."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from scripts.devcontainer import result_live_launcher as live


@pytest.fixture
def deployment():
    return live.LiveResultDeployment(
        'kaori-dev-fresh-vscode-' + 'a' * 16, 2, 'b' * 40, 'sha256:' + 'c' * 64, 'd' * 64, 'sha256:' + 'e' * 64
    )


def test_exact_plan_fingerprint(deployment):
    assert live.decode(deployment.encode()) == deployment
    for changed in (
        replace(deployment, connection_id=3),
        replace(deployment, source='a' * 40),
        replace(deployment, gate_image='sha256:' + 'f' * 64),
        replace(deployment, controller_image='sha256:' + '1' * 64),
    ):
        assert changed.fingerprint != deployment.fingerprint
    with pytest.raises(ValueError):
        live.decode(deployment.encode() + b' ')
    with pytest.raises(ValueError):
        replace(deployment, gate_image='fixture:latest').encode()


@pytest.mark.parametrize('fail', ['none', 'missing_callback', 'pin_drift', 'unknown_commit', 'gate_close'])
def test_live_factory_runs_only_after_delivery_callback_and_closes(monkeypatch, deployment, fail):
    from app.bootstrap.result_transaction_operator import OwnerOutcome
    from scripts.devcontainer import (
        result_controller_attempt,
        result_controller_binding,
        worker_evidence_launcher,
        worker_result_network,
    )

    trace = []
    controller = SimpleNamespace(transport=object(), current=lambda: True)
    monkeypatch.setattr(live, 'read_admitted_plan', lambda *_: deployment)
    monkeypatch.setattr(live, 'qualify_artifacts', lambda *_: trace.append('qualified'))
    pins = iter(['a' * 64, 'b' * 64 if fail == 'pin_drift' else 'a' * 64])
    monkeypatch.setattr(live, 'broker_pin', lambda *_: next(pins))
    monkeypatch.setattr(result_controller_binding, 'prepare_result_controller_binding', lambda *_: controller)
    monkeypatch.setattr(live, 'exact_gate_binding', lambda *_: object())

    class Gate:
        def __init__(self, *_):
            pass

        def __enter__(self):
            trace.append('gate-open')
            return self

        def __exit__(self, *_):
            trace.append('gate-close')
            if fail == 'gate_close':
                raise ValueError

    monkeypatch.setattr(worker_result_network, 'ResultNetworkGate', Gate)

    def prepare(*args, **kw):
        trace.append('attempt')
        assert kw['broker_pin'] == 'a' * 64
        return object()

    monkeypatch.setattr(result_controller_attempt, 'prepare_result_attempt', prepare)

    def deliver(*_, **kw):
        trace.append('registry-ready')
        if fail != 'missing_callback':
            kw['prepare_result']()
        return OwnerOutcome('commit-unknown' if fail == 'unknown_commit' else 'committed')

    monkeypatch.setattr(worker_evidence_launcher, 'main', deliver)
    if fail in ('missing_callback', 'pin_drift', 'gate_close'):
        with pytest.raises(ValueError):
            live.run(deployment.project, deployment.connection_id)
    else:
        assert live.run(deployment.project, deployment.connection_id) == (fail == 'none')
    if fail in ('none', 'unknown_commit', 'gate_close'):
        assert trace == ['qualified', 'registry-ready', 'gate-open', 'attempt', 'gate-close']
    else:
        assert trace == ['qualified', 'registry-ready']
