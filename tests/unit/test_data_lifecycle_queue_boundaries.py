"""Manual lifecycle job admission is independent of feedback."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from kombu.exceptions import OperationalError

from app.platform_operations.data_lifecycle import service


@pytest.fixture
def enqueue_scope(monkeypatch):
    policy = SimpleNamespace(enabled=True, retention_days=30, archive_retention_days=180)
    session = Mock()
    domain = SimpleNamespace(cleanup_supported=True, build_policy=lambda: policy)
    queue = Mock(return_value=(SimpleNamespace(id=29, celery_task_id='canonical-job'), True))
    feedback = Mock(side_effect=lambda **kwargs: kwargs)
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(service, 'get_archive_domain', Mock(return_value=domain))
    monkeypatch.setattr(service, 'get_policy', Mock(return_value=policy))
    monkeypatch.setattr(service, 'enqueue_canonical_job', queue)
    monkeypatch.setattr(service, 'record_operational_activity', feedback)
    monkeypatch.setattr(service, 'url_for', lambda *args, **kwargs: '/data-lifecycle')
    with Flask(__name__).app_context():
        yield policy, session, queue, feedback


def _enqueue():
    return service.queue_lifecycle_execution(domain_name='job_execution', mode='archive_only', user_id=7)


@pytest.mark.parametrize('created', [True, False])
def test_success_feedback_cannot_report_a_queued_or_attached_job_as_failed(enqueue_scope, created):
    _, session, queue, feedback = enqueue_scope
    queue.return_value = SimpleNamespace(id=29, celery_task_id='canonical-job'), created
    error = RuntimeError('feedback failed')
    feedback.side_effect = [error, {'status': 'false failure'}]
    with pytest.raises(RuntimeError) as raised:
        _enqueue()
    assert raised.value is error
    queue.assert_called_once()
    session.rollback.assert_not_called()
    feedback.assert_called_once()
    assert feedback.call_args.kwargs['event_type'] == 'data_lifecycle_execution_requested'
    assert feedback.call_args.kwargs['metadata']['created'] is created


def test_policy_warning_feedback_failure_does_not_change_the_outcome(enqueue_scope):
    policy, session, queue, feedback = enqueue_scope
    policy.enabled = False
    error = RuntimeError('feedback failed')
    feedback.side_effect = [error, {'status': 'false failure'}]
    with pytest.raises(RuntimeError) as raised:
        _enqueue()
    assert raised.value is error
    session.rollback.assert_not_called()
    queue.assert_not_called()
    feedback.assert_called_once()
    assert feedback.call_args.kwargs['event_type'] == 'data_lifecycle_execution_rejected'


def test_dispatch_error_is_unconfirmed_without_retry_or_raw_data(enqueue_scope, caplog):
    _, session, queue, feedback = enqueue_scope
    queue.side_effect = OperationalError('private-broker-details')

    def check_feedback(**kwargs):
        session.rollback.assert_called_once_with()
        assert kwargs['event_type'] == 'data_lifecycle_execution_queue_failed'
        assert kwargs['status'] == 'error'
        assert 'not confirmed' in kwargs['title']
        assert 'Jobs & Executions' in kwargs['detail']
        return kwargs

    feedback.side_effect = check_feedback
    assert _enqueue()['metadata']['error_type'] == 'OperationalError'
    queue.assert_called_once()
    feedback.assert_called_once()
    assert 'private-broker-details' not in caplog.text


@pytest.mark.parametrize('error', [TypeError('unexpected'), CancelledError('interrupted')])
def test_interruption_or_defect_releases_session_without_guessing_dispatch_result(enqueue_scope, error):
    _, session, queue, feedback = enqueue_scope
    queue.side_effect = error
    with pytest.raises(type(error)) as raised:
        _enqueue()
    assert raised.value is error
    session.rollback.assert_called_once_with()
    queue.assert_called_once()
    feedback.assert_not_called()
