"""Provider queue outcomes are independent of request feedback."""

from asyncio import CancelledError
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from redis.exceptions import RedisError

from app.extensions.db import db
from app.integrations.observability.alert_source.providers.alertmanager.application import routes as alertmanager_routes
from app.integrations.observability.metrics_source.application import binding_web as metrics_bindings
from app.integrations.observability.metrics_source.application import routes as metrics_routes


@pytest.fixture(
    params=[
        (alertmanager_routes, 'refresh_runtime', 'enqueue_runtime_health_refresh', (17,), 'runtime_refresh_job'),
        (alertmanager_routes, 'validate_instance', 'enqueue_instance_validation', (17,), 'validation_job'),
        (alertmanager_routes, 'validate_binding', 'enqueue_binding_validation', (17, 29), 'binding_validation_job'),
        (metrics_routes, 'refresh_runtime', 'enqueue_runtime_health_refresh', (17,), 'runtime_refresh_job'),
        (metrics_routes, 'instance_validate', 'enqueue_instance_validation', (17,), 'validation_job'),
        (
            metrics_bindings,
            'validate_instance_binding',
            'enqueue_binding_validation',
            (17, 29),
            'binding_validation_job',
        ),
    ],
)
def queue_route(request, monkeypatch):
    routes, route, submit, ids, context_key = request.param
    handler = unwrap(getattr(routes, route))
    instance = SimpleNamespace(id=17, name='Example', integration_instance_id=31)
    binding = SimpleNamespace(id=29, integration_instance_id=31)
    submit_job = Mock(return_value=({'task_id': 'existing-job'}, True))
    feedback = Mock(side_effect=lambda **kwargs: kwargs)
    render = Mock(side_effect=lambda *args, **kwargs: kwargs)
    rollback = Mock()
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=7))
    if routes is alertmanager_routes:
        monkeypatch.setattr(routes, 'get_alertmanager_instance', Mock(return_value=instance))
        monkeypatch.setattr(routes, 'get_alertmanager_binding', Mock(return_value=binding))
        monkeypatch.setattr(routes, 'record_instance_activity', feedback)
    else:
        monkeypatch.setattr(routes, '_instance_or_404', Mock(return_value=instance))
        if routes is metrics_bindings:
            monkeypatch.setattr(routes, 'get_metrics_binding', Mock(return_value=binding))
        monkeypatch.setattr(routes, 'record_operational_activity', feedback)
        monkeypatch.setattr(routes, 'url_for', lambda *args, **kwargs: '/integration/example')
    monkeypatch.setattr(routes, submit, submit_job)
    monkeypatch.setattr(routes, 'is_htmx_request', lambda: True)
    monkeypatch.setattr(routes, '_render_instance_partial', render)
    monkeypatch.setattr(db.session, 'rollback', rollback)
    with Flask(__name__).test_request_context():
        yield lambda: handler(*ids), submit_job, feedback, render, rollback, context_key


@pytest.mark.parametrize('created', [True, False])
def test_notification_failure_does_not_report_a_queued_or_attached_job_as_failed(queue_route, created):
    run, submit, feedback, render, rollback, _ = queue_route
    submit.return_value = {'task_id': 'existing-job'}, created
    error = RuntimeError('notification failure')
    feedback.side_effect = [error, {'status': 'false failure'}]
    with pytest.raises(RuntimeError) as raised:
        run()
    assert raised.value is error
    submit.assert_called_once()
    feedback.assert_called_once()
    assert feedback.call_args.kwargs['metadata']['task_id'] == 'existing-job'
    render.assert_not_called()
    rollback.assert_not_called()


def test_uncertain_queue_response_is_sanitized_and_never_retries(queue_route, caplog):
    run, submit, feedback, _render, rollback, context_key = queue_route
    submit.side_effect = RedisError('private-broker-endpoint')

    def check_feedback(**kwargs):
        rollback.assert_called_once_with()
        assert kwargs['status'] == 'error'
        assert kwargs['event_type'].endswith('_enqueue_failed')
        assert 'not confirmed' in kwargs['title']
        assert 'Jobs & Executions' in kwargs['detail']
        assert kwargs['metadata']['reason'] == 'RedisError'
        assert 'private-broker-endpoint' not in repr(kwargs)
        return kwargs

    feedback.side_effect = check_feedback
    assert run()[context_key] is None
    submit.assert_called_once()
    feedback.assert_called_once()
    assert 'private-broker-endpoint' not in caplog.text


@pytest.mark.parametrize('error', [TypeError('unexpected'), CancelledError('interrupted')])
def test_interruption_or_defect_rolls_back_without_false_feedback(queue_route, error):
    run, submit, feedback, render, rollback, _ = queue_route
    submit.side_effect = error
    with pytest.raises(type(error)) as raised:
        run()
    assert raised.value is error
    submit.assert_called_once()
    rollback.assert_called_once_with()
    feedback.assert_not_called()
    render.assert_not_called()


def test_existing_job_snapshot_is_returned_to_htmx_without_retry(queue_route):
    run, submit, feedback, render, rollback, context_key = queue_route
    snapshot = {'task_id': 'existing-job'}
    submit.return_value = snapshot, False
    assert run()[context_key] is snapshot
    assert submit.call_args.kwargs['integration_instance_id'] == 31
    assert submit.call_args.kwargs['requested_by_user_id'] == 7
    if context_key == 'binding_validation_job':
        assert submit.call_args.kwargs['binding_id'] == 29
    assert feedback.call_args.kwargs['status'] == 'warning'
    assert feedback.call_args.kwargs['event_type'].endswith('_already_running')
    submit.assert_called_once()
    render.assert_called_once()
    rollback.assert_not_called()
