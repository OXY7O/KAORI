"""Report payload faults must preserve scope and distinguish source failures."""

from decimal import InvalidOperation
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.integrations.observability.metrics_source.exceptions import MetricsSourceError
from app.kubernetes.analytics.materialization import service as snapshot_service
from app.kubernetes.inventory import overview
from app.reports.catalog import ReportContractError
from app.reports.export.payloads import (
    alerts,
    analytics,
    capacity,
    forecast,
    inventory,
    storage,
    top_consumers,
    utilization,
    workload,
)
from app.reports.storage.errors import ReportStorageUnavailable

_COLLECTORS = (
    (alerts, 'get_report_alerts_anomalies_payload'),
    (analytics, 'get_report_analytics_overview_payload'),
    (capacity, 'get_report_capacity_analysis_payload'),
    (forecast, 'get_report_resource_forecast_payload'),
    (storage, 'get_report_storage_analysis_payload'),
    (top_consumers, 'get_report_top_consumers_payload'),
    (utilization, 'get_report_resource_utilization_payload'),
    (workload, 'get_report_workload_analysis_payload'),
)


@pytest.mark.parametrize(('module', 'name'), _COLLECTORS)
def test_required_scope_contract_remains_explicit(monkeypatch, module, name):
    monkeypatch.setattr(module, 'get_report_selected_cluster', Mock(side_effect=ReportContractError('fixture scope')))
    assert getattr(module, name)(SimpleNamespace())['_error'] == 'fixture scope'


@pytest.mark.parametrize(('module', 'name'), _COLLECTORS)
def test_required_database_error_is_publication_safe(monkeypatch, module, name):
    error = OperationalError('fixture-private-query', {}, RuntimeError('fixture-private-error'))
    monkeypatch.setattr(module, 'get_report_selected_cluster', Mock(side_effect=error))
    payload = getattr(module, name)(SimpleNamespace())
    assert payload['_error'] == 'Committed report evidence could not be read from the database.'
    assert 'fixture-private' not in repr(payload)


@pytest.mark.parametrize(('module', 'name'), _COLLECTORS)
def test_required_implementation_defect_reaches_generation_owner(monkeypatch, module, name):
    monkeypatch.setattr(module, 'get_report_selected_cluster', Mock(side_effect=RuntimeError('fixture defect')))
    with pytest.raises(RuntimeError, match='fixture defect'):
        getattr(module, name)(SimpleNamespace())


@pytest.mark.parametrize('module', [capacity, storage, top_consumers, utilization, workload])
def test_metrics_source_failure_preserves_selected_cluster(monkeypatch, module):
    cluster = SimpleNamespace(id='fixture-cluster', name='Fixture', environment='development', status='connected')
    monkeypatch.setattr(module, 'get_report_selected_cluster', Mock(return_value=cluster))
    monkeypatch.setattr(module, 'MetricsService', Mock(side_effect=MetricsSourceError('fixture source unavailable')))
    name = next(name for owner, name in _COLLECTORS if owner is module)
    payload = getattr(module, name)(SimpleNamespace())
    assert payload['_error'] == 'fixture source unavailable'
    assert payload['cluster']['id'] == 'fixture-cluster'


def test_optional_inventory_database_failure_keeps_unknown_posture(monkeypatch):
    error = OperationalError('fixture-query', {}, RuntimeError('fixture-db'))
    monkeypatch.setattr(overview, 'get_inventory_overview', Mock(side_effect=error))
    payload = analytics._collect_inventory_snapshot(SimpleNamespace(cluster_id='fixture-cluster'))
    assert payload == {'clusters': [], 'health': {}, 'posture': {'status': 'Unknown', 'tone': 'unknown'}}


def test_optional_inventory_defect_is_not_unknown_posture(monkeypatch):
    monkeypatch.setattr(overview, 'get_inventory_overview', Mock(side_effect=RuntimeError('fixture defect')))
    with pytest.raises(RuntimeError, match='fixture defect'):
        analytics._collect_inventory_snapshot(SimpleNamespace(cluster_id='fixture-cluster'))


def test_optional_trends_source_failure_keeps_unavailable_state():
    service = Mock()
    service.get_trends.side_effect = MetricsSourceError('fixture unavailable')
    assert utilization._collect_trends(service, hours=24, step='15m') == {}


def test_optional_trends_defect_is_not_unavailable_state():
    service = Mock()
    service.get_trends.side_effect = RuntimeError('fixture defect')
    with pytest.raises(RuntimeError, match='fixture defect'):
        utilization._collect_trends(service, hours=24, step='15m')


def test_inventory_overview_expected_and_unexpected_failures(monkeypatch):
    report = SimpleNamespace(report_type='inventory_overview')
    monkeypatch.setattr(inventory, 'get_report_selected_cluster', Mock())
    collect = Mock(side_effect=OperationalError('fixture-private-query', {}, RuntimeError('fixture-db')))
    monkeypatch.setattr(inventory, '_collect_overview_payload', collect)
    assert inventory.get_report_kubernetes_inventory_payload(report) == {
        '_error': 'Committed report evidence could not be read from the database.'
    }
    collect.side_effect = RuntimeError('fixture defect')
    with pytest.raises(RuntimeError, match='fixture defect'):
        inventory.get_report_kubernetes_inventory_payload(report)


@pytest.mark.parametrize(
    'error',
    [
        OperationalError('fixture-query', {}, RuntimeError('fixture-db')),
        OSError('fixture-io'),
        ReportStorageUnavailable('fixture-storage'),
    ],
)
def test_optional_reporting_summary_expected_failure(monkeypatch, error):
    session = Mock()
    session.scalars.side_effect = error
    monkeypatch.setattr(analytics, 'db', SimpleNamespace(session=session))
    payload = analytics._collect_reporting_summary(SimpleNamespace(cluster_id='fixture-cluster'))
    assert payload['counts'] == {}
    assert payload['notes'] == [
        'Selected-cluster reporting operation evidence was unavailable during payload collection.'
    ]


def test_optional_reporting_summary_defect_reaches_generation_owner(monkeypatch):
    session = Mock()
    session.scalars.side_effect = RuntimeError('fixture defect')
    monkeypatch.setattr(analytics, 'db', SimpleNamespace(session=session))
    with pytest.raises(RuntimeError, match='fixture defect'):
        analytics._collect_reporting_summary(SimpleNamespace(cluster_id='fixture-cluster'))


@pytest.mark.parametrize('error', [ValueError('private-date'), KeyError('private-key'), InvalidOperation('private-value')])
def test_alert_snapshot_decode_failure_is_publication_safe(monkeypatch, error):
    cluster = SimpleNamespace(id='fixture-cluster', name='Fixture', environment='development', status='ready')
    monkeypatch.setattr(alerts, 'get_report_selected_cluster', Mock(return_value=cluster))
    monkeypatch.setattr(snapshot_service, 'read_snapshot', Mock(side_effect=error))
    payload = alerts.get_report_alerts_anomalies_payload(SimpleNamespace(namespace='fixture-namespace'))
    assert payload['_error'] == 'Committed alert evidence could not be decoded.'
    assert payload['cluster']['id'] == 'fixture-cluster'
    assert 'private-' not in repr(payload)


def test_alert_snapshot_missing_preserves_unknown_evidence(monkeypatch):
    cluster = SimpleNamespace(id='fixture-cluster', name='Fixture', environment='development', status='ready')
    monkeypatch.setattr(alerts, 'get_report_selected_cluster', Mock(return_value=cluster))
    read = Mock(return_value=SimpleNamespace(context=None, snapshot=None))
    monkeypatch.setattr(snapshot_service, 'read_snapshot', read)
    payload = alerts.get_report_alerts_anomalies_payload(SimpleNamespace(namespace='fixture-namespace'))
    read.assert_called_once_with(
        cluster_id='fixture-cluster',
        dataset_key='analytics.alerts',
        parameters={'cluster_id': 'fixture-cluster', 'source': 'auto'},
    )
    assert payload['selected_namespace'] == 'fixture-namespace'
    assert payload['committed_evidence_available'] is False
    assert payload['summary']['active_alerts'] is None
    assert payload['summary']['detected_anomalies'] is None
    assert '_error' not in payload


def test_unexpected_alert_presenter_failure_reaches_generation_owner(monkeypatch):
    cluster = SimpleNamespace(id='fixture-cluster', name='Fixture', environment='development', status='ready')
    monkeypatch.setattr(alerts, 'get_report_selected_cluster', Mock(return_value=cluster))
    monkeypatch.setattr(alerts, '_read_committed_context', Mock(return_value=({'source_status': {}}, None)))
    failure = Mock(side_effect=RuntimeError('fixture defect'))
    monkeypatch.setattr(alerts, 'present_alerts_materialized_context', failure)
    with pytest.raises(RuntimeError, match='fixture defect'):
        alerts.get_report_alerts_anomalies_payload(SimpleNamespace(namespace='fixture-namespace'))
