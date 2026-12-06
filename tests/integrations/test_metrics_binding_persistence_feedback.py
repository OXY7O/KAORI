"""Metrics binding persistence reports only qualified failure details."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin
from sqlalchemy.exc import OperationalError

from app.integrations import binding_service
from app.integrations.observability.metrics_source.application import binding_web, routes

_CREATE = '/integrations/metrics-sources/instances/7/bindings'
_SELECTOR = f'{_CREATE}/11/selector'
_ENDPOINTS = [(_CREATE, 'create'), (_SELECTOR, 'selector_update')]


class _Manager(UserMixin):
    id = 1

    def has_permission(self, permission_key: str) -> bool:
        return permission_key == 'integrations.manage'


@pytest.fixture
def workspace(monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='test-only')
    login = LoginManager(app)
    login.request_loader(lambda _request: _Manager())
    app.register_blueprint(routes.metrics_bp)
    instance = SimpleNamespace(id=7, name='Metrics source')
    binding = SimpleNamespace(id=11)
    service = {'create': Mock(), 'selector_update': Mock()}
    rollback = Mock()

    def record_activity(**kwargs):
        rollback.assert_called_once_with()
        return kwargs

    activity = Mock(side_effect=record_activity)
    monkeypatch.setattr(binding_web, '_instance_or_404', lambda _id: instance)
    monkeypatch.setattr(binding_web, 'get_metrics_binding', lambda *_: binding)
    monkeypatch.setattr(binding_web, 'get_consumer_asset_definition', lambda _: SimpleNamespace(label='Cluster'))
    monkeypatch.setattr(binding_web, 'resolve_consumer_asset', lambda *_: SimpleNamespace(name='Cluster'))
    monkeypatch.setattr(binding_web, 'create_metrics_binding', service['create'])
    monkeypatch.setattr(binding_web, 'update_metrics_binding_selector', service['selector_update'])
    monkeypatch.setattr(binding_web, 'rollback_metrics_source_transaction', rollback)
    monkeypatch.setattr(binding_web, 'record_operational_activity', activity)
    monkeypatch.setattr(binding_web, '_render_instance_partial', lambda *_args, **kw: kw['operation_feedback'])
    return app.test_client(), service, rollback, activity


@pytest.mark.parametrize('url,operation', _ENDPOINTS)
@pytest.mark.parametrize('htmx', [False, True])
def test_sqlalchemy_failure_rolls_back_before_safe_feedback(workspace, url, operation, htmx, caplog):
    client, service, rollback, activity = workspace
    service[operation].side_effect = OperationalError('statement', {'private': 'private-marker'}, OSError('offline'))
    response = client.post(url, headers={'HX-Request': 'true'} if htmx else {})
    service[operation].assert_called_once()
    rollback.assert_called_once_with()
    payload = activity.call_args.kwargs
    assert payload['event_type'] == f'metrics_binding_{operation}_failed'
    assert payload['metadata']['reason'] == 'OperationalError'
    assert payload['queue_feedback'] is not htmx
    assert 'private-marker' not in repr(payload) + response.get_data(as_text=True) + caplog.text
    if htmx:
        assert response.status_code == 200
        assert response.json['event_type'] == payload['event_type']
    else:
        assert response.status_code == 302
        assert response.location == '/integrations/metrics-sources/instances/7#scope'


@pytest.mark.parametrize('url,operation', _ENDPOINTS)
def test_invalid_input_rolls_back_before_rejection_activity(workspace, url, operation):
    client, service, rollback, _ = workspace
    service[operation].side_effect = ValueError('Invalid binding.')
    response = client.post(url, headers={'HX-Request': 'true'})
    assert response.json['event_type'] == f'metrics_binding_{operation}_rejected'
    assert response.json['detail'] == 'Invalid binding.'
    rollback.assert_called_once_with()


@pytest.mark.parametrize('url,operation', _ENDPOINTS)
def test_unexpected_defect_reaches_request_owner_without_database_feedback(workspace, url, operation):
    client, service, _, activity = workspace
    service[operation].side_effect = RuntimeError('unexpected')
    with pytest.raises(RuntimeError, match='unexpected'):
        client.post(url)
    activity.assert_not_called()


@pytest.mark.parametrize('error_type', [None, ValueError, RuntimeError, CancelledError])
def test_shared_binding_service_rolls_back_only_when_adapter_does_not_complete(monkeypatch, error_type):
    source = object()
    asset = object()
    binding = object()
    rollback = Mock()
    execute = Mock(return_value=binding)
    adapter = SimpleNamespace(operations={'binding.create'}, execute=execute)
    monkeypatch.setattr(binding_service, 'db', SimpleNamespace(session=SimpleNamespace(rollback=rollback)))
    monkeypatch.setattr(binding_service, 'get_integration', lambda _: adapter)
    monkeypatch.setattr(binding_service, 'get_integration_record', lambda *_: source)
    spec = binding_service.SourceBindingSpec('kubernetes_cluster', 'cluster')

    if error_type is None:
        result = binding_service.create_source_binding(
            'metrics_source', integration_instance_id=7, spec=spec, asset=asset
        )
        assert (result.source, result.asset, result.binding) == (source, asset, binding)
        rollback.assert_not_called()
    else:
        error = error_type('adapter did not finish')
        execute.side_effect = error
        with pytest.raises(error_type) as caught:
            binding_service.create_source_binding('metrics_source', integration_instance_id=7, spec=spec, asset=asset)
        assert caught.value is error
        rollback.assert_called_once_with()
    execute.assert_called_once()
