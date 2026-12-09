"""Exercise the real deletion transaction and route on synthetic registrations."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from flask import Blueprint, Flask
from flask_login import LoginManager, UserMixin
from sqlalchemy import column
from sqlalchemy.exc import OperationalError

from app.common import alert_case_source_state
from app.integrations.deletion import DeletionGuard
from app.kubernetes.cluster import deletion, lifecycle_web


class _Operator(UserMixin):
    id = 8


@pytest.fixture
def workspace(monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='test-only')
    LoginManager(app).request_loader(lambda _request: _Operator())
    bp = Blueprint('integrations', __name__)
    bp.add_url_rule('/clusters', 'kubernetes', lambda: '')
    bp.add_url_rule('/clusters/<cluster_id>', 'kubernetes_detail', lambda cluster_id: '')
    bp.add_url_rule('/clusters/<cluster_id>/delete', view_func=lifecycle_web.delete_cluster_response, methods=['POST'])
    app.register_blueprint(bp)

    canonical = object()
    connection = SimpleNamespace(
        integration_instance_id=24, integration_instance=canonical, server='https://cluster.example.invalid'
    )
    cluster = SimpleNamespace(id='c1', name='Cluster', environment='test', kubernetes_connection=connection)
    order = Mock()
    order.guard.return_value = DeletionGuard(blocked=False, reasons=())
    order.reports.update.return_value = 2
    order.schedules.update.return_value = 3
    order.bindings.delete.return_value = 4
    order.cases.return_value = 5

    def model(query_result, **columns):
        query = Mock()
        query.filter.return_value = query_result
        return SimpleNamespace(query=query, **columns)

    monkeypatch.setattr(deletion, 'db', SimpleNamespace(session=order.session))
    monkeypatch.setattr(deletion, 'Report', model(order.reports, cluster_id=column('cluster_id')))
    monkeypatch.setattr(deletion, 'ReportSchedule', model(order.schedules, cluster_id=column('cluster_id')))
    monkeypatch.setattr(
        deletion,
        'IntegrationBinding',
        model(order.bindings, asset_type=column('asset_type'), asset_key=column('asset_key')),
    )
    monkeypatch.setattr(deletion, 'acquire_resource_admission_locks', order.locks)
    monkeypatch.setattr(deletion, 'kubernetes_deletion_guard', order.guard)
    monkeypatch.setattr(alert_case_source_state, 'mark_asset_alert_cases_source_unknown', order.cases)
    monkeypatch.setattr(lifecycle_web, 'get_cluster_by_id', lambda key: cluster if key == 'c1' else None)
    monkeypatch.setattr(lifecycle_web, 'record_operational_activity', order.feedback)
    return SimpleNamespace(client=app.test_client(), cluster=cluster, order=order, canonical=canonical)


def test_success_preserves_retention_and_orders_commit_before_activity(workspace):
    response = workspace.client.post('/clusters/c1/delete')
    order = workspace.order
    assert response.status_code == 302 and response.location == '/clusters'
    assert order.mock_calls[:2] == [
        call.locks('kubernetes-cluster:c1', 'integration:container_orchestrator:24'),
        call.guard(integration_instance_id=24, cluster_id='c1'),
    ]
    assert list(order.reports.update.call_args.args[0].values()) == [None]
    assert list(order.schedules.update.call_args.args[0].values()) == [None]
    order.bindings.delete.assert_called_once_with(synchronize_session=False)
    order.cases.assert_called_once_with(
        domain='kubernetes', asset_key='c1', reason='source_deleted', source_kind='kubernetes'
    )
    assert order.mock_calls[6:-1] == [
        call.session.delete(workspace.cluster),
        call.session.flush(),
        call.session.delete(workspace.canonical),
        call.session.commit(),
    ]
    order.session.rollback.assert_not_called()
    metadata = order.feedback.call_args.kwargs['metadata']
    assert order.feedback.call_args.kwargs['status'] == 'success'
    assert {
        key: metadata[key]
        for key in (
            'detached_reports',
            'detached_schedules',
            'canonical_bindings',
            'canonical_instance_deleted',
            'alert_cases_marked_unknown',
        )
    } == {
        'detached_reports': 2,
        'detached_schedules': 3,
        'canonical_bindings': 4,
        'canonical_instance_deleted': 1,
        'alert_cases_marked_unknown': 5,
    }


def test_dependency_veto_releases_transaction_before_recording_warning(workspace):
    order = workspace.order
    order.guard.return_value = DeletionGuard(
        blocked=True, reasons=('Active dependencies.',), active_jobs=2, active_requests=1
    )
    response = workspace.client.post('/clusters/c1/delete')
    assert response.location == '/clusters/c1#inventory'
    assert order.mock_calls[-2] == call.session.rollback()
    order.session.commit.assert_not_called()
    order.reports.update.assert_not_called()
    order.schedules.update.assert_not_called()
    order.bindings.delete.assert_not_called()
    order.cases.assert_not_called()
    event = order.feedback.call_args.kwargs
    assert event['event_type'] == 'cluster_delete_rejected'
    assert event['metadata']['active_jobs'] == 2
    assert event['metadata']['active_secret_reveal_requests'] == 1


@pytest.mark.parametrize('phase', ['locks', 'flush', 'commit'])
def test_known_db_failure_rolls_back_and_records_sanitized_error(workspace, caplog, phase):
    order = workspace.order
    fail = order.locks if phase == 'locks' else getattr(order.session, phase)
    fail.side_effect = OperationalError('sql-marker', {'raw': 'param-marker'}, OSError('driver-marker'))
    response = workspace.client.post('/clusters/c1/delete')
    assert response.status_code == 302 and response.location == '/clusters'
    order.session.rollback.assert_called_once_with()
    assert order.mock_calls[-2] == call.session.rollback()
    order.feedback.assert_called_once()
    event = order.feedback.call_args.kwargs
    assert event['status'] == 'error' and event['metadata']['reason'] == 'OperationalError'
    output = caplog.text + response.get_data(as_text=True) + repr(event)
    assert all(marker not in output for marker in ('sql-marker', 'param-marker', 'driver-marker'))
    if phase != 'commit':
        order.session.commit.assert_not_called()


@pytest.mark.parametrize('error_type', [RuntimeError, ValueError])
def test_unknown_defect_after_staged_changes_propagates_after_rollback(workspace, error_type):
    order = workspace.order
    order.session.flush.side_effect = error_type('internal defect')
    with pytest.raises(error_type, match='internal defect'):
        workspace.client.post('/clusters/c1/delete')
    order.reports.update.assert_called_once()
    order.session.rollback.assert_called_once_with()
    order.session.commit.assert_not_called()
    order.feedback.assert_not_called()


def test_feedback_error_after_commit_is_not_reported_as_a_delete_failure(workspace):
    order = workspace.order
    fault = OperationalError('audit insert', {}, OSError('audit defect'))
    order.feedback.side_effect = fault
    with pytest.raises(OperationalError) as captured:
        workspace.client.post('/clusters/c1/delete')
    assert captured.value is fault
    order.session.commit.assert_called_once_with()
    order.session.rollback.assert_not_called()
    order.feedback.assert_called_once()
    assert order.feedback.call_args.kwargs['status'] == 'success'


def test_missing_cluster_returns_404_without_starting_a_deletion(workspace):
    assert workspace.client.post('/clusters/missing/delete').status_code == 404
    assert workspace.order.mock_calls == []
