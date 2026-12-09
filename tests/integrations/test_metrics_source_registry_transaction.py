"""Test registry write atomicity and edit feedback without an external database."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin
from sqlalchemy.exc import OperationalError

from app.integrations.observability.metrics_source.application import edit_web, registration_web, routes, service
from app.integrations.observability.metrics_source.application.contracts import MetricsSourceConfigurationInput
from app.integrations.observability.metrics_source.exceptions import MetricsSourceError

_URL = '/integrations/metrics-sources/instances/7/edit'


class _Manager(UserMixin):
    id = 1

    def has_permission(self, key: str) -> bool:
        return key == 'integrations.manage'


class _Cancellation(BaseException):
    pass


@pytest.fixture
def workspace(monkeypatch):
    config = MetricsSourceConfigurationInput(
        name='Updated',
        description=None,
        provider_key='prometheus',
        endpoint='https://source.example.invalid',
        compatibility_profile_override=None,
        auth_type='none',
        username=None,
        password=None,
        bearer_token=None,
        timeout=5,
        verify_ssl=True,
        enabled=True,
    )
    source = SimpleNamespace(id=7, name='Existing', provider_key='prometheus')
    provider = SimpleNamespace(key='prometheus', adapter_key='prometheus', label='Prometheus', icon='chart-spline')
    order = Mock()
    order.canonical.return_value = SimpleNamespace(id=24)
    order.feedback.side_effect = lambda **kwargs: kwargs
    model = Mock(side_effect=lambda: SimpleNamespace())
    model.query.join.return_value.filter.return_value.first.return_value = None
    monkeypatch.setattr(service, 'MetricsSource', model)
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=order.session))
    monkeypatch.setattr(service, 'provider_definition', lambda _: provider)
    monkeypatch.setattr(service, 'ensure_canonical_instance', order.canonical)
    monkeypatch.setattr(service, '_apply_metrics_source_contract', Mock())
    monkeypatch.setattr(service, '_apply_auth_contract', Mock())
    monkeypatch.setattr(service, '_reset_provider_evidence', Mock())
    monkeypatch.setattr(service, '_bind_initial_cluster', order.bind)
    monkeypatch.setattr(service, 'invalidate_bindings', order.invalidate)

    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='test-only')
    LoginManager(app).request_loader(lambda _request: _Manager())
    app.register_blueprint(routes.metrics_bp)
    monkeypatch.setattr(edit_web, 'get_instance', lambda _: source)
    monkeypatch.setattr(edit_web, 'provider_definition', lambda _: provider)
    monkeypatch.setattr(
        edit_web,
        'MetricsSourceForm',
        lambda **_: SimpleNamespace(validate_on_submit=lambda: True, to_configuration_input=lambda: config),
    )
    monkeypatch.setattr(edit_web, 'record_operational_activity', order.feedback)
    monkeypatch.setattr(edit_web, 'build_instance_context', lambda _: {})
    monkeypatch.setattr(edit_web, 'get_navigation_notification_context', lambda **_: {})
    monkeypatch.setattr(edit_web, 'render_template', lambda *_args, **kw: kw['operation_feedback'])
    monkeypatch.setattr(registration_web, '_apply_provider_contract', Mock())
    monkeypatch.setattr(registration_web, '_registration_url', lambda *_args, **_kw: '/synthetic-registration')
    monkeypatch.setattr(registration_web, 'verify_registration_proof', lambda **_: (True, None))
    monkeypatch.setattr(registration_web, 'test_metrics_source_connection', lambda _: {'connected': True})
    monkeypatch.setattr(registration_web, 'record_operational_activity', order.feedback)

    @app.post('/synthetic-registration')
    def register():
        form = SimpleNamespace(
            name=SimpleNamespace(data='Updated'),
            validate_on_submit=lambda: True,
            to_configuration_input=lambda: config,
        )
        result, feedback = registration_web._register_submitted_source(
            form=form, cluster_id='c1', provider=provider, initial_cluster=SimpleNamespace(id='c1')
        )
        return result if result is not None else feedback

    return SimpleNamespace(order=order, source=source, config=config, client=app.test_client())


def test_create_flushes_identity_and_binds_before_the_single_commit(workspace):
    cluster = SimpleNamespace(id='c1')
    instance = service.save_metrics_source(workspace.config, initial_cluster=cluster)
    order = workspace.order
    order.session.add.assert_called_once_with(instance)
    order.bind.assert_called_once_with(order.canonical.return_value, instance, cluster)
    assert order.mock_calls[-2:] == [call.bind(order.canonical.return_value, instance, cluster), call.session.commit()]
    order.session.commit.assert_called_once_with()
    order.session.rollback.assert_not_called()


@pytest.mark.parametrize('error_type', [MetricsSourceError, RuntimeError, _Cancellation])
def test_create_rolls_back_staged_source_if_binding_is_not_complete(workspace, error_type):
    order = workspace.order
    order.bind.side_effect = error_type('binding incomplete')
    with pytest.raises(error_type, match='binding incomplete'):
        service.save_metrics_source(workspace.config, initial_cluster=SimpleNamespace(id='c1'))
    order.session.flush.assert_called_once_with()
    order.session.rollback.assert_called_once_with()
    order.session.commit.assert_not_called()


@pytest.mark.parametrize('phase', ['flush', 'invalidate', 'commit'])
def test_database_edit_failure_rolls_back_before_feedback_and_does_not_expose_parameters(workspace, caplog, phase):
    order = workspace.order
    fail = order.invalidate if phase == 'invalidate' else getattr(order.session, phase)
    fail.side_effect = OperationalError('sql-marker', {'data': 'parameter-marker'}, OSError('driver-marker'))
    response = workspace.client.post(_URL, headers={'HX-Request': 'true'})
    assert response.status_code == 200
    assert response.json['event_type'] == 'metrics_source_update_failed'
    assert response.json['metadata']['reason'] == 'OperationalError'
    assert response.json['message'] == 'KAORI could not update Existing.'
    assert order.mock_calls[-2] == call.session.rollback()
    order.session.rollback.assert_called_once_with()
    text = response.get_data(as_text=True) + caplog.text + repr(order.feedback.call_args.kwargs)
    assert all(marker not in text for marker in ('sql-marker', 'parameter-marker', 'driver-marker'))
    if phase != 'commit':
        order.session.commit.assert_not_called()


@pytest.mark.parametrize('phase', ['flush', 'binding'])
def test_database_registration_failure_rolls_back_before_sanitized_feedback(workspace, caplog, phase):
    order = workspace.order
    fail = order.session.flush if phase == 'flush' else order.bind
    fail.side_effect = OperationalError('sql-marker', {'data': 'parameter-marker'}, OSError('driver-marker'))
    response = workspace.client.post('/synthetic-registration', headers={'HX-Request': 'true'})
    assert response.status_code == 200
    assert response.json['event_type'] == 'metrics_source_create_failed'
    assert response.json['metadata']['reason'] == 'OperationalError'
    assert order.mock_calls[-2] == call.session.rollback()
    order.session.rollback.assert_called_once_with()
    order.session.commit.assert_not_called()
    text = response.get_data(as_text=True) + caplog.text + repr(order.feedback.call_args.kwargs)
    assert all(marker not in text for marker in ('sql-marker', 'parameter-marker', 'driver-marker'))
