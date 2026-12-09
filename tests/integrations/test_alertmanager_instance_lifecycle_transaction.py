"""Registration and removal are atomic and report only expected lifecycle failures."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from flask import Blueprint, Flask
from flask_login import LoginManager, UserMixin
from sqlalchemy.exc import OperationalError

from app.integrations.deletion import DeletionGuard
from app.integrations.observability.alert_source.providers.alertmanager.application import (
    registration_web,
    routes,
    service,
)

_BASE = '/integrations/alertmanager/instances'
_CREATE = f'{_BASE}/new?cluster_id=c1'
_DELETE = f'{_BASE}/7/delete'


class _Manager(UserMixin):
    id = 1

    def has_permission(self, key: str) -> bool:
        return key == 'integrations.manage'


class _Cancellation(BaseException):
    pass


@pytest.fixture
def workspace(monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='test-only')
    LoginManager(app).request_loader(lambda _request: _Manager())
    app.register_blueprint(routes.alertmanager_bp)
    integrations = Blueprint('integrations', __name__)
    integrations.add_url_rule('/sources', 'alertmanager', lambda: '')
    app.register_blueprint(integrations)

    instance = SimpleNamespace(id=7, name='Source', integration_instance_id=24)
    order = Mock()
    order.save.return_value = instance
    order.bindings.return_value = []
    order.guard.return_value = DeletionGuard(blocked=False, reasons=())
    order.feedback.side_effect = lambda **kwargs: {key: value for key, value in kwargs.items() if key != 'instance'}
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=order.session))
    monkeypatch.setattr(service, 'acquire_resource_admission_locks', order.locks)
    monkeypatch.setattr(service, 'get_alertmanager_bindings', order.bindings)
    monkeypatch.setattr(service, 'provider_deletion_guard', order.guard)
    monkeypatch.setattr(service, 'save_alertmanager_instance', order.save)
    monkeypatch.setattr(service, 'create_or_update_binding', order.bind)
    monkeypatch.setattr(routes, 'get_alertmanager_instance', lambda _: instance)
    monkeypatch.setattr(routes, 'record_instance_activity', order.feedback)
    monkeypatch.setattr(routes, '_render_instance_partial', lambda *_args, **kw: kw['operation_feedback'])
    monkeypatch.setattr(registration_web, 'record_instance_activity', order.feedback)
    monkeypatch.setattr(registration_web, 'get_cluster_by_id', lambda _: SimpleNamespace(id='c1', name='Cluster'))
    monkeypatch.setattr(registration_web, 'parse_alertmanager_instance_form', lambda _: SimpleNamespace(name='Source'))
    monkeypatch.setattr(registration_web, 'verify_registration_proof', lambda **_: (True, None))
    monkeypatch.setattr(registration_web, 'test_alertmanager_form_connection', lambda _: {'connected': True})
    monkeypatch.setattr(registration_web, 'build_instance_context', lambda: {})
    monkeypatch.setattr(registration_web, 'get_navigation_notification_context', lambda **_: {})
    monkeypatch.setattr(registration_web, 'render_template', lambda *_args, **kw: kw['operation_feedback'])
    return SimpleNamespace(client=app.test_client(), instance=instance, order=order)


@pytest.mark.parametrize('htmx', [False, True])
def test_registration_commits_source_and_binding_together_before_feedback(workspace, htmx):
    response = workspace.client.post(_CREATE, headers={'HX-Request': 'true'} if htmx else {})
    order = workspace.order
    assert order.save.call_args.kwargs['commit'] is False
    binding_call = order.bind.call_args.kwargs
    assert binding_call['instance'] is workspace.instance
    assert binding_call['commit'] is False
    assert binding_call['form'].scope_key == 'c1'
    assert order.mock_calls[-2] == call.session.commit()
    order.session.commit.assert_called_once_with()
    order.session.rollback.assert_not_called()
    assert order.feedback.call_args.kwargs['event_type'] == 'alertmanager_instance_created'
    assert response.status_code == (204 if htmx else 302)
    assert (response.headers['HX-Redirect'] if htmx else response.location) == f'{_BASE}/7'


@pytest.mark.parametrize('error_type', [RuntimeError, _Cancellation])
def test_registration_rolls_back_after_staged_source_when_binding_aborts(workspace, error_type):
    order = workspace.order
    order.bind.side_effect = error_type('binding aborted')
    with pytest.raises(error_type, match='binding aborted'):
        workspace.client.post(_CREATE)
    order.save.assert_called_once()
    order.session.rollback.assert_called_once_with()
    order.session.commit.assert_not_called()
    order.feedback.assert_not_called()


@pytest.mark.parametrize('phase', ['bindings', 'active_jobs'])
def test_delete_veto_checks_canonical_admission_lock_before_guards_and_rolls_back(workspace, phase):
    order = workspace.order
    if phase == 'bindings':
        order.bindings.return_value = [object()]
    else:
        order.guard.return_value = DeletionGuard(blocked=True, reasons=('Active jobs.',), active_jobs=2)
    response = workspace.client.post(_DELETE, headers={'HX-Request': 'true'})
    assert response.status_code == 200
    assert response.json['event_type'] == 'alertmanager_instance_delete_rejected'
    assert order.mock_calls[:2] == [
        call.locks('integration:alertmanager:7', 'integration:alert_source:24'),
        call.bindings(7),
    ]
    assert order.mock_calls[-2] == call.session.rollback()
    order.session.delete.assert_not_called()
    order.session.commit.assert_not_called()


@pytest.mark.parametrize('url,step', [(_CREATE, 'commit'), (_DELETE, 'locks'), (_DELETE, 'commit')])
def test_known_db_failure_rolls_back_before_sanitized_feedback(workspace, caplog, url, step):
    order = workspace.order
    target = order.locks if step == 'locks' else order.session.commit
    target.side_effect = OperationalError('sql-marker', {'value': 'param-marker'}, OSError('driver-marker'))
    response = workspace.client.post(url, headers={'HX-Request': 'true'})
    assert response.status_code == 200
    assert response.json['event_type'].endswith('_failed')
    assert order.mock_calls[-2] == call.session.rollback()
    order.session.rollback.assert_called_once_with()
    event = order.feedback.call_args.kwargs
    assert event['metadata']['reason'] == 'OperationalError'
    text = caplog.text + repr(event) + response.get_data(as_text=True)
    assert all(marker not in text for marker in ('sql-marker', 'param-marker', 'driver-marker'))


def test_unrelated_delete_value_error_is_not_a_binding_veto(workspace):
    order = workspace.order
    order.session.delete.side_effect = [None, ValueError('internal defect')]
    with pytest.raises(ValueError, match='internal defect'):
        workspace.client.post(_DELETE)
    order.session.rollback.assert_called_once_with()
    order.session.commit.assert_not_called()
    order.feedback.assert_not_called()


def test_delete_success_removes_both_identities_in_one_commit(workspace):
    order = workspace.order
    response = workspace.client.post(_DELETE, headers={'HX-Request': 'true'})
    assert response.status_code == 204 and response.headers['HX-Redirect'] == '/sources'
    assert order.session.delete.call_args_list == [call(workspace.instance), call(order.session.get.return_value)]
    assert order.mock_calls[-2] == call.session.commit()
    order.session.rollback.assert_not_called()
    assert order.feedback.call_args.kwargs['event_type'] == 'alertmanager_instance_deleted'


@pytest.mark.parametrize('url', [_CREATE, _DELETE])
def test_feedback_after_commit_cannot_replay_a_registry_mutation(workspace, url):
    order = workspace.order
    fault = OperationalError('audit statement', {}, OSError('audit unavailable'))
    order.feedback.side_effect = fault
    with pytest.raises(OperationalError) as caught:
        workspace.client.post(url)
    assert caught.value is fault
    order.session.commit.assert_called_once_with()
    order.session.rollback.assert_not_called()
    order.feedback.assert_called_once()
