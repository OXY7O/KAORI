"""The Metrics Source deletion transaction and its request feedback share a typed contract."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from flask import Blueprint, Flask
from flask_login import LoginManager, UserMixin
from sqlalchemy.exc import OperationalError

from app.integrations.deletion import DeletionBlocked, DeletionGuard
from app.integrations.observability.metrics_source.application import routes, service
from app.integrations.observability.metrics_source.exceptions import MetricsSourceBindingsRemainError

_URL = '/integrations/metrics-sources/instances/7/delete'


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
    integrations = Blueprint('integrations', __name__)
    integrations.add_url_rule('/sources', 'metrics_sources', lambda: '')
    app.register_blueprint(integrations)
    jobs = Blueprint('jobs', __name__)
    jobs.add_url_rule('/jobs', 'executions', lambda: '')
    app.register_blueprint(jobs)

    instance = SimpleNamespace(id=7, name='Source', integration_instance_id=24)
    session, locks, bindings = Mock(), Mock(), Mock()
    guard = Mock(return_value=DeletionGuard(blocked=False, reasons=()))
    feedback = Mock(side_effect=lambda **kwargs: kwargs)
    bindings.query.filter_by.return_value.count.return_value = 0
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(service, 'IntegrationBinding', bindings)
    monkeypatch.setattr(service, 'acquire_resource_admission_locks', locks)
    monkeypatch.setattr(service, 'provider_deletion_guard', guard)
    monkeypatch.setattr(routes, '_instance_or_404', lambda _: instance)
    monkeypatch.setattr(routes, 'record_operational_activity', feedback)
    monkeypatch.setattr(routes, '_render_instance_partial', lambda *_args, **kw: kw['operation_feedback'])
    order = Mock()
    order.attach_mock(session, 'session')
    order.attach_mock(locks, 'locks')
    order.attach_mock(feedback, 'feedback')
    return SimpleNamespace(
        client=app.test_client(),
        instance=instance,
        session=session,
        order=order,
        bindings=bindings,
        guard=guard,
        feedback=feedback,
    )


@pytest.mark.parametrize('htmx', [False, True])
def test_delete_commits_both_identities_before_recording_success(workspace, htmx):
    response = workspace.client.post(_URL, headers={'HX-Request': 'true'} if htmx else {})
    assert workspace.session.delete.call_args_list == [
        call(workspace.instance),
        call(workspace.session.get.return_value),
    ]
    assert workspace.order.mock_calls[0] == call.locks('integration:metrics_source:7', 'integration:metrics_source:24')
    assert workspace.order.mock_calls[-2] == call.session.commit()
    workspace.session.rollback.assert_not_called()
    assert workspace.feedback.call_args.kwargs['event_type'] == 'metrics_source_deleted'
    assert response.status_code == (204 if htmx else 302)
    assert (response.headers['HX-Redirect'] if htmx else response.location) == '/sources'


@pytest.mark.parametrize('reason', ['bindings', 'jobs'])
def test_deletion_guards_roll_back_before_recording_rejection(workspace, reason):
    if reason == 'bindings':
        workspace.bindings.query.filter_by.return_value.count.return_value = 2
    else:
        workspace.guard.return_value = DeletionGuard(blocked=True, reasons=('Active jobs.',), active_jobs=1)
    response = workspace.client.post(_URL, headers={'HX-Request': 'true'})
    assert response.status_code == 200
    assert response.json['event_type'] == 'metrics_source_delete_rejected'
    assert response.json['status'] == ('error' if reason == 'bindings' else 'warning')
    assert workspace.order.mock_calls[-2] == call.session.rollback()
    workspace.session.delete.assert_not_called()
    workspace.session.commit.assert_not_called()


@pytest.mark.parametrize('phase', ['lock', 'commit'])
@pytest.mark.parametrize('htmx', [False, True])
def test_db_failure_rolls_back_without_logging_sql_or_recording_success(workspace, caplog, phase, htmx):
    fault = OperationalError('sql-marker', {'data': 'parameter-marker'}, OSError('driver-marker'))
    if phase == 'lock':
        workspace.order.locks.side_effect = fault
    else:
        workspace.session.commit.side_effect = fault
    response = workspace.client.post(_URL, headers={'HX-Request': 'true'} if htmx else {})
    workspace.session.rollback.assert_called_once_with()
    assert workspace.order.mock_calls[-2] == call.session.rollback()
    workspace.feedback.assert_called_once()
    event = workspace.feedback.call_args.kwargs
    assert event['event_type'] == 'metrics_source_delete_failed'
    assert event['metadata']['reason'] == 'OperationalError'
    output = caplog.text + response.get_data(as_text=True) + repr(event)
    assert all(marker not in output for marker in ('sql-marker', 'parameter-marker', 'driver-marker'))
    assert response.status_code == (200 if htmx else 302)
    if not htmx:
        assert response.location == '/integrations/metrics-sources/instances/7#scope'


@pytest.mark.parametrize('fault_type', [RuntimeError, ValueError])
def test_unexpected_failure_reaches_request_owner_after_rollback(workspace, fault_type):
    workspace.session.delete.side_effect = [None, fault_type('internal defect')]
    with pytest.raises(fault_type, match='internal defect'):
        workspace.client.post(_URL)
    workspace.session.rollback.assert_called_once_with()
    workspace.session.commit.assert_not_called()
    workspace.feedback.assert_not_called()


@pytest.mark.parametrize(
    'reason,error',
    [('bindings', MetricsSourceBindingsRemainError), ('jobs', DeletionBlocked)],
)
def test_service_contract_reports_specific_guard_without_attempting_mutation(workspace, reason, error):
    if reason == 'bindings':
        workspace.bindings.query.filter_by.return_value.count.return_value = 1
    else:
        workspace.guard.return_value = DeletionGuard(blocked=True, reasons=('Active jobs.',))
    with pytest.raises(error):
        service.remove_metrics_source(workspace.instance)
    workspace.session.rollback.assert_called_once_with()
    workspace.session.delete.assert_not_called()


def test_success_feedback_error_is_not_a_deletion_error_or_retry(workspace):
    fault = OperationalError('audit insert', {}, OSError('audit defect'))
    workspace.feedback.side_effect = fault
    with pytest.raises(OperationalError) as captured:
        workspace.client.post(_URL)
    assert captured.value is fault
    workspace.session.commit.assert_called_once_with()
    workspace.session.rollback.assert_not_called()
    workspace.feedback.assert_called_once()
    assert workspace.feedback.call_args.kwargs['event_type'] == 'metrics_source_deleted'
