"""Recovery cannot leave pending storage work when its runtime fences open."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from sqlalchemy.exc import OperationalError

from app.artifact_storage import configuration, runtime_lock, transition_intent
from app.reports.storage import recovery


class _Cancellation(BaseException):
    pass


@pytest.fixture
def apply_fixture(monkeypatch):
    order = Mock()
    order.stage.return_value = {'source': 'configuration'}
    order.history.return_value = (0, [], None, False)
    order.intent.return_value = ('fixture-token', None)
    order.prepared.return_value = {'source': 'legacy'}
    job = SimpleNamespace(payload_json={'configuration_only': True})
    lock_state = SimpleNamespace(active_source='legacy', phase='idle')

    @contextmanager
    def fence(domain='paired', *, exclusive=True):
        order.fence_enter(domain, exclusive=exclusive)
        try:
            yield
        finally:
            order.fence_exit(domain)

    monkeypatch.setattr(recovery, 'db', SimpleNamespace(session=order.session))
    monkeypatch.setattr(runtime_lock, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(runtime_lock, 'storage_runtime_pair_lock', fence)
    monkeypatch.setattr(configuration, 'stage_storage_configuration', order.stage)
    monkeypatch.setattr(recovery, 'storage_runtime_lock', fence)
    monkeypatch.setattr(recovery, 'development_report_storage', lambda: True)
    monkeypatch.setattr(recovery, 'require_recovery_job', Mock(return_value=job))
    monkeypatch.setattr(recovery, '_require_recovery_actor', lambda *_: SimpleNamespace(id=7))
    monkeypatch.setattr(transition_intent, '_locked_state', lambda *_: lock_state)
    monkeypatch.setattr(recovery, '_stage_recovery_history', order.history)
    monkeypatch.setattr(recovery, 'stage_transition_intent', order.intent)
    monkeypatch.setattr(recovery, 'stage_initial_artifact_bindings', order.bindings)
    monkeypatch.setattr(recovery, 'stage_requested_target_readiness', order.readiness)
    monkeypatch.setattr(recovery, '_stage_prepared_selection', order.prepared)
    return order, job


@pytest.mark.parametrize('flow', ['configuration', 'legacy'])
def test_applied_recovery_commits_once_while_runtime_fence_is_held(apply_fixture, flow):
    order, job = apply_fixture
    if flow == 'legacy':
        job.payload_json = {'revision': 'fixture-revision', 'epoch': 3, 'backend': 's3'}
    result = recovery.apply_recovery(1, 'task')
    assert result['source'] == flow
    domain = 'report' if flow == 'legacy' else 'paired'
    assert order.mock_calls[0] == call.fence_enter(domain, exclusive=True)
    assert order.mock_calls[-2:] == [call.session.commit(), call.fence_exit(domain)]
    order.session.commit.assert_called_once_with()
    order.session.rollback.assert_not_called()


@pytest.mark.parametrize('flow', ['configuration', 'legacy'])
@pytest.mark.parametrize('fault', [_Cancellation('canceled'), OperationalError('fixture SQL', {}, OSError('offline'))])
def test_interrupted_staging_releases_pending_work_before_opening_fence(apply_fixture, flow, fault):
    order, job = apply_fixture
    if flow == 'legacy':
        job.payload_json = {'revision': 'fixture-revision', 'epoch': 3, 'backend': 's3'}
        order.readiness.side_effect = fault
        domain = 'report'
    else:
        order.stage.side_effect = fault
        domain = 'paired'
    with pytest.raises(type(fault)) as captured:
        recovery.apply_recovery(1, 'task')
    assert captured.value is fault
    assert order.mock_calls[-2:] == [call.session.rollback(), call.fence_exit(domain)]
    order.session.rollback.assert_called_once_with()
    order.session.commit.assert_not_called()
    order.prepared.assert_not_called()


def test_commit_failure_rolls_back_before_pair_fence_opens(apply_fixture):
    order, _ = apply_fixture
    fault = OperationalError('fixture SQL', {}, OSError('offline'))
    order.session.commit.side_effect = fault
    with pytest.raises(OperationalError) as captured:
        recovery.apply_recovery(1, 'task')
    assert captured.value is fault
    assert order.mock_calls[-3:] == [call.session.commit(), call.session.rollback(), call.fence_exit('paired')]
