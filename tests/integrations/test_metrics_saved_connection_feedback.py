"""The stored Metrics Source probe distinguishes provider, database, and request errors."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin
from sqlalchemy.exc import OperationalError

from app.integrations.observability.metrics_source.application import routes

_URL = '/integrations/metrics-sources/instances/7/test'


class _Manager(UserMixin):
    id = 1

    def has_permission(self, key: str) -> bool:
        return key == 'integrations.manage'


@pytest.fixture
def workspace(monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='test-only')
    login = LoginManager(app)
    login.request_loader(lambda _request: _Manager())
    app.register_blueprint(routes.metrics_bp)
    instance = SimpleNamespace(
        id=7, name='Source', provider_key='prometheus', endpoint='https://source.example.invalid'
    )
    probe = Mock(return_value={'endpoint_product': 'prometheus', 'endpoint_version': '3.0'})
    rollback = Mock()

    def record(**kwargs):
        if kwargs['metadata'].get('failure_stage') == 'persistence':
            rollback.assert_called_once_with()
        return kwargs

    feedback = Mock(side_effect=record)
    monkeypatch.setattr(routes, '_instance_or_404', lambda _: instance)
    monkeypatch.setattr(routes, 'provider_definition', lambda _: SimpleNamespace(label='Prometheus'))
    monkeypatch.setattr(routes, 'test_and_persist_metrics_source', probe)
    monkeypatch.setattr(routes, 'rollback_metrics_source_transaction', rollback)
    monkeypatch.setattr(routes, 'record_operational_activity', feedback)
    monkeypatch.setattr(routes, '_render_instance_partial', lambda *_args, **kw: kw['operation_feedback'])
    return app.test_client(), probe, rollback, feedback


@pytest.mark.parametrize('htmx', [False, True])
def test_saved_connection_success_keeps_existing_response(workspace, htmx):
    client, probe, rollback, feedback = workspace
    response = client.post(_URL, headers={'HX-Request': 'true'} if htmx else {})
    probe.assert_called_once()
    rollback.assert_not_called()
    assert feedback.call_args.kwargs['event_type'] == 'metrics_source_connection_test'
    if htmx:
        assert response.status_code == 200
        assert response.json['status'] == 'success'
    else:
        assert response.status_code == 302
        assert response.location == '/integrations/metrics-sources/instances/7#validation'


@pytest.mark.parametrize(
    'fault,diagnostic',
    [
        (routes.MetricsSourceAuthenticationError, 'rejected authentication'),
        (routes.MetricsSourceConnectionError, 'reachability'),
        (routes.MetricsQueryError, 'usable Metrics Source query results'),
    ],
)
def test_known_provider_failures_do_not_echo_raw_errors(workspace, fault, diagnostic):
    client, probe, rollback, _ = workspace
    probe.side_effect = fault('provider-marker')
    response = client.post(_URL, headers={'HX-Request': 'true'})
    assert response.json['event_type'] == 'metrics_source_connection_test_failed'
    assert diagnostic in response.json['detail']
    assert 'provider-marker' not in response.get_data(as_text=True)
    rollback.assert_not_called()


def test_persistence_failure_rolls_back_and_is_not_a_connection_failure(workspace, caplog):
    client, probe, rollback, _ = workspace
    probe.side_effect = OperationalError('sql statement', {'data': 'sql-marker'}, OSError('offline'))
    response = client.post(_URL, headers={'HX-Request': 'true'})
    rollback.assert_called_once_with()
    assert response.json['metadata']['failure_stage'] == 'persistence'
    assert 'test result could not be saved' in response.json['title']
    assert 'sql-marker' not in response.get_data(as_text=True) + caplog.text


def test_unexpected_probe_failure_reaches_request_owner(workspace):
    client, probe, rollback, feedback = workspace
    probe.side_effect = RuntimeError('internal defect')
    with pytest.raises(RuntimeError, match='internal defect'):
        client.post(_URL)
    feedback.assert_not_called()
    rollback.assert_not_called()


@pytest.mark.parametrize(
    'fault', [routes.MetricsQueryError('feedback defect'), OperationalError('sql', {}, OSError('feedback defect'))]
)
def test_success_feedback_failure_cannot_be_reclassified_as_a_probe_failure(workspace, fault):
    client, probe, rollback, feedback = workspace
    feedback.side_effect = fault
    with pytest.raises(type(fault)) as captured:
        client.post(_URL)
    assert captured.value is fault
    probe.assert_called_once()
    feedback.assert_called_once()
    assert feedback.call_args.kwargs['event_type'] == 'metrics_source_connection_test'
    rollback.assert_not_called()
