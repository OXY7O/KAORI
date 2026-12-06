"""Fault injection for optional committed forecast evidence; no provider I/O."""

from decimal import InvalidOperation
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.kubernetes.analytics.materialization import service
from app.reports.export.payloads import capacity, forecast, storage, utilization
from app.reports.export.payloads.common import ReportSnapshotReadError


@pytest.fixture(
    params=[capacity, forecast, storage, utilization],
    ids=['capacity', 'forecast', 'storage', 'utilization'],
)
def collector(request):
    module = request.param
    if module is forecast:
        return (
            lambda: forecast._read_committed_context(cluster_id='fixture-cluster', namespace='', history_window='7d'),
            ({}, None),
        )
    return (
        lambda: module._collect_forecast(cluster=SimpleNamespace(id='fixture-cluster'), namespace='', period='7d'),
        {},
    )


@pytest.mark.parametrize(
    'error',
    [
        OperationalError('fixture-query', {}, RuntimeError('fixture-db')),
        ValueError('fixture-invalid-date'),
        KeyError('value'),
        InvalidOperation('fixture-invalid-decimal'),
    ],
    ids=['database', 'date-decode', 'missing-tagged-value', 'decimal-decode'],
)
def test_expected_snapshot_read_failure_is_explicitly_unavailable(monkeypatch, collector, error):
    collect, unavailable = collector
    read = Mock(side_effect=error)
    monkeypatch.setattr(service, 'read_snapshot', read)
    assert collect() == unavailable
    read.assert_called_once_with(
        cluster_id='fixture-cluster',
        dataset_key='analytics.forecast',
        parameters={'cluster_id': 'fixture-cluster', 'history_window': '7d', 'namespace': ''},
    )


@pytest.mark.parametrize('state', ['missing', 'expired', 'blocked', 'invalid', 'pending', 'failed'])
def test_unavailable_snapshot_state_remains_explicit(monkeypatch, collector, state):
    collect, unavailable = collector
    result = service.SnapshotResult(None, None, state, state == 'expired')
    monkeypatch.setattr(service, 'read_snapshot', Mock(return_value=result))
    assert collect() == unavailable


def test_unexpected_snapshot_fault_is_not_optional_evidence(monkeypatch, collector):
    collect, _ = collector
    monkeypatch.setattr(service, 'read_snapshot', Mock(side_effect=RuntimeError('fixture-unexpected-fault')))
    with pytest.raises(ReportSnapshotReadError, match='Committed forecast evidence could not be evaluated') as exc:
        collect()
    assert 'fixture-unexpected-fault' not in str(exc.value)
    assert exc.value.__suppress_context__


@pytest.mark.parametrize('state', ['fresh', 'stale'])
def test_available_snapshot_keeps_committed_forecast(monkeypatch, collector, state):
    collect, unavailable = collector
    payload = {'forecast_payload': {'fixture': 1}}
    result = service.SnapshotResult(payload, None, state, state == 'stale')
    monkeypatch.setattr(service, 'read_snapshot', Mock(return_value=result))
    expected = (payload, None) if isinstance(unavailable, tuple) else payload['forecast_payload']
    assert collect() == expected


def test_forecast_required_payload_error_does_not_expose_unexpected_detail(monkeypatch):
    cluster = SimpleNamespace(id='fixture-cluster', name='Fixture', environment='development', status='ready')
    monkeypatch.setattr(forecast, 'get_report_selected_cluster', Mock(return_value=cluster))
    monkeypatch.setattr(service, 'read_snapshot', Mock(side_effect=RuntimeError('fixture-private-detail')))
    payload = forecast.get_report_resource_forecast_payload(SimpleNamespace(period='7d', namespace=''))
    assert payload['_error'] == 'Committed forecast evidence could not be evaluated.'
    assert payload['cluster']['id'] == 'fixture-cluster'
    assert 'fixture-private-detail' not in repr(payload)
