"""The Alertmanager binding mutation routes distinguish known database failures from request faults."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin
from sqlalchemy.exc import OperationalError

from app.integrations.observability.alert_source.providers.alertmanager.application import bindings, routes, service

_CREATE = '/integrations/alertmanager/instances/7/bindings'
_SELECTOR = f'{_CREATE}/11/selector'


class _User(UserMixin):
    id = 1

    def __init__(self, can_manage: bool) -> None:
        self.can_manage = can_manage

    def has_permission(self, permission_key: str) -> bool:
        return self.can_manage and permission_key == 'integrations.manage'


@pytest.fixture
def workspace(monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='test-only')
    login = LoginManager(app)

    @login.request_loader
    def load_user(request):
        return _User(request.headers.get('X-Test-Role') == 'manager')

    app.register_blueprint(routes.alertmanager_bp)
    instance = SimpleNamespace(id=7, name='Alert source', integration_instance_id=19)
    binding = SimpleNamespace(id=11, integration_instance_id=19)
    session = Mock()
    create = Mock()
    update = Mock()

    def record_activity(**kwargs):
        if kwargs['event_type'].endswith('_failed'):
            session.rollback.assert_called_once_with()
        return {key: value for key, value in kwargs.items() if key != 'instance'}

    activity = Mock(side_effect=record_activity)
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(routes, 'get_alertmanager_instance', lambda _id: instance)
    monkeypatch.setattr(routes, 'get_alertmanager_binding', lambda _id: binding)
    monkeypatch.setattr(routes, 'binding_scope_validation_error', lambda *_args: None)
    monkeypatch.setattr(bindings, 'get_integration', lambda _name: SimpleNamespace(execute=create))
    monkeypatch.setattr(service, 'get_integration', lambda _name: SimpleNamespace(execute=update))
    monkeypatch.setattr(routes, 'record_instance_activity', activity)
    monkeypatch.setattr(routes, '_render_instance_partial', lambda *_args, **kw: kw['operation_feedback'])
    return app.test_client(), create, update, activity, session


@pytest.mark.parametrize('url,index,event', [(_CREATE, 1, 'binding_create'), (_SELECTOR, 2, 'binding_selector_update')])
@pytest.mark.parametrize('htmx', [False, True])
def test_database_failure_rolls_back_before_sanitized_feedback(workspace, url, index, event, htmx, caplog):
    client, _, _, activity, session = workspace
    workspace[index].side_effect = OperationalError('mock sql', {'private': 'private-marker'}, OSError('offline'))
    headers = {'X-Test-Role': 'manager'}
    if htmx:
        headers['HX-Request'] = 'true'
    response = client.post(url, headers=headers)
    workspace[index].assert_called_once()
    session.rollback.assert_called_once_with()
    payload = activity.call_args.kwargs
    assert payload['event_type'] == f'alertmanager_{event}_failed'
    assert payload['status'] == 'error'
    assert payload['metadata']['reason'] == 'OperationalError'
    assert payload['queue_feedback'] is not htmx
    assert 'private-marker' not in repr(payload) + response.get_data(as_text=True) + caplog.text
    if htmx:
        assert response.status_code == 200
        assert response.json['event_type'] == payload['event_type']
    else:
        assert response.status_code == 302
        assert response.location == '/integrations/alertmanager/instances/7#scope'


@pytest.mark.parametrize('url,index', [(_CREATE, 1), (_SELECTOR, 2)])
def test_unexpected_errors_are_not_presented_as_database_failures(workspace, url, index):
    client, _, _, activity, session = workspace
    workspace[index].side_effect = RuntimeError('unexpected fault')
    with pytest.raises(RuntimeError, match='unexpected fault'):
        client.post(url, headers={'X-Test-Role': 'manager', 'HX-Request': 'true'})
    activity.assert_not_called()
    session.rollback.assert_not_called()


@pytest.mark.parametrize('url,index,event', [(_CREATE, 1, 'binding_create'), (_SELECTOR, 2, 'binding_selector_update')])
def test_invalid_input_retains_existing_rejection(workspace, url, index, event):
    client, _, _, activity, session = workspace
    workspace[index].side_effect = ValueError('Invalid binding input.')
    response = client.post(url, headers={'X-Test-Role': 'manager', 'HX-Request': 'true'})
    assert response.status_code == 200
    assert response.json['event_type'] == f'alertmanager_{event}_rejected'
    assert response.json['detail'] == 'Invalid binding input.'
    activity.assert_called_once()
    session.rollback.assert_not_called()


@pytest.mark.parametrize('url,index', [(_CREATE, 1), (_SELECTOR, 2)])
def test_permission_is_checked_before_mutation(workspace, url, index):
    client, _, _, activity, session = workspace
    assert client.post(url, headers={'X-Test-Role': 'viewer'}).status_code == 403
    workspace[index].assert_not_called()
    activity.assert_not_called()
    session.rollback.assert_not_called()


@pytest.mark.parametrize('operation', ['create', 'selector'])
@pytest.mark.parametrize('commit', [True, False])
def test_binding_service_rolls_back_only_owned_transaction(monkeypatch, operation, commit):
    session = Mock()
    failure = OperationalError('mock sql', {}, OSError('offline'))
    execute = Mock(side_effect=failure)
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(bindings, 'get_integration', lambda _name: SimpleNamespace(execute=execute))
    monkeypatch.setattr(service, 'get_integration', lambda _name: SimpleNamespace(execute=execute))
    instance = SimpleNamespace()
    with pytest.raises(OperationalError) as caught:
        if operation == 'create':
            service.add_alertmanager_binding(
                instance=instance, form=routes.parse_alertmanager_binding_form({}), commit=commit
            )
        else:
            service.update_alertmanager_binding_selector(
                instance=instance,
                binding=SimpleNamespace(),
                selector_label='service',
                selector_value='reports',
                commit=commit,
            )
    assert caught.value is failure
    assert execute.call_args.kwargs['commit'] is commit
    if commit:
        session.rollback.assert_called_once_with()
    else:
        session.rollback.assert_not_called()
