from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.kubernetes.analytics.alerts import sources


@pytest.fixture()
def cluster():
    return SimpleNamespace(id='cluster-alert-validation')


def test_alertmanager_valid_empty_list_is_a_real_success(monkeypatch, cluster) -> None:
    monkeypatch.setattr(
        sources,
        'get_alertmanager_alerts',
        lambda **_kwargs: {'connected': True, 'alerts': [], 'error': None},
    )
    monkeypatch.setattr(
        sources,
        'get_alertmanager_status',
        lambda **_kwargs: {'configured': True, 'label': 'Connected'},
    )
    alerts, status = sources.load_alertmanager_alerts(cluster=cluster)
    assert alerts == []
    assert status['connected'] is True
    assert status['error'] is None


@pytest.mark.parametrize(
    'invalid',
    [
        {'connected': True},
        {'connected': True, 'alerts': None},
        {'connected': True, 'alerts': {}},
        {'connected': True, 'alerts': [], 'error': 'query failed'},
        {'connected': True, 'alerts': [{'labels': {'alertname': 'Healthy'}}, 'bad item']},
        {'connected': True, 'alerts': [{'labels': {}}]},
        ['not a provider mapping'],
    ],
)
def test_alertmanager_malformed_payload_is_not_observed_zero(monkeypatch, cluster, invalid) -> None:
    monkeypatch.setattr(sources, 'get_alertmanager_alerts', lambda **_kwargs: invalid)
    monkeypatch.setattr(
        sources,
        'get_alertmanager_status',
        lambda **_kwargs: {'configured': True, 'label': 'Connected'},
    )
    alerts, status = sources.load_alertmanager_alerts(cluster=cluster)
    assert alerts == []
    assert status['connected'] is False
    assert status['resolved_source'] == 'none'
    assert status['failure_kind'] == 'invalid_evidence'
    assert 'Alert counts are unknown.' in status['error']


@pytest.fixture()
def metrics_query(monkeypatch):
    query = SimpleNamespace(response={})
    monkeypatch.setattr(sources, 'resolve_instance_for_cluster', lambda _id: object())
    monkeypatch.setattr(
        sources,
        'MetricsService',
        lambda _cluster: SimpleNamespace(instant_query=lambda _promql: query.response),
    )
    return query


def test_metrics_source_valid_empty_vector_is_success(cluster, metrics_query) -> None:
    metrics_query.response = {
        'status': 'success',
        'data': {'resultType': 'vector', 'result': []},
    }
    alerts, status = sources.load_metrics_source_alerts(cluster=cluster)
    assert alerts == []
    assert status['connected'] is True


@pytest.mark.parametrize(
    'invalid',
    [
        {},
        {'status': 'error', 'data': {'result': []}},
        {'data': {}},
        {'data': {'result': None}},
        {'data': {'result': {}}},
        {'data': {'resultType': 'matrix', 'result': []}},
        {'data': {'result': [{'metric': {'alertname': 'A'}}]}},
        {'data': {'result': [{'metric': {'alertname': 'A'}, 'value': [0, '1']}, {'metric': None}]}},
    ],
)
def test_metrics_source_malformed_payload_is_not_observed_zero(cluster, metrics_query, invalid) -> None:
    metrics_query.response = invalid
    alerts, status = sources.load_metrics_source_alerts(cluster=cluster)
    assert alerts == []
    assert status['connected'] is False
    assert status['resolved_source'] == 'none'
    assert status['failure_kind'] == 'invalid_evidence'
    assert 'Alert counts are unknown.' in status['error']


def test_malformed_alertmanager_triggers_existing_metrics_fallback(monkeypatch, cluster, metrics_query) -> None:
    monkeypatch.setattr(
        sources,
        'get_alertmanager_alerts',
        lambda **_kwargs: {'connected': True, 'alerts': 'not an alert list'},
    )
    metrics_query.response = {'data': {'result': []}}
    alerts, status = sources.load_alerts_by_source(cluster=cluster, source='auto')
    assert alerts == []
    assert status['connected'] is True
    assert status['resolved_source'] == 'metrics_source'
    assert status['fallback_used'] is True
    assert status['selected_source'] == 'auto'


def test_both_sources_malformed_report_unknown_not_connected(monkeypatch, cluster, metrics_query) -> None:
    monkeypatch.setattr(sources, 'get_alertmanager_alerts', lambda **_kwargs: {'connected': True})
    metrics_query.response = {'data': {'result': None}}
    alerts, status = sources.load_alerts_by_source(cluster=cluster, source='auto')
    assert alerts == []
    assert status['connected'] is False
    assert status['resolved_source'] == 'none'
    assert status['error'] == 'Alert data is unavailable because no source produced usable alert evidence.'


@pytest.mark.parametrize('source', ['alertmanager', 'metrics_source'])
def test_unexpected_normalization_error_is_contained_without_raw_evidence(
    monkeypatch, caplog, cluster, metrics_query, source
):
    monkeypatch.setattr(
        sources, 'get_alertmanager_alerts', lambda **_: {'connected': True, 'alerts': [{'labels': {'alertname': 'A'}}]}
    )
    metrics_query.response = {'data': {'result': [{'metric': {'alertname': 'A'}, 'value': [0, '1']}]}}
    matcher = 'normalize_alertmanager_item' if source == 'alertmanager' else 'normalize_metrics_source_alert'

    def broken(_item):
        raise RuntimeError('secret-marker')

    monkeypatch.setattr(sources, matcher, broken)
    rows, status = sources.load_alerts_by_source(cluster=cluster, source=source)
    assert rows == []
    assert status['connected'] is False
    assert status['failure_kind'] == 'internal_error'
    assert 'failed internally' in status['error']
    assert 'secret-marker' not in repr(status) + caplog.text


def test_expected_metrics_transport_failure_keeps_connection_guidance(monkeypatch, caplog, cluster, metrics_query):
    def unavailable(_query):
        raise sources.MetricsSourceError('connection timeout secret-marker')

    monkeypatch.setattr(sources, 'MetricsService', lambda _: SimpleNamespace(instant_query=unavailable))
    rows, status = sources.load_metrics_source_alerts(cluster=cluster)
    assert rows == []
    assert status['connected'] is False
    assert 'failure_kind' not in status
    assert status['label'] == 'Metrics Source Unavailable'
    assert 'temporarily unreachable' in status['error']
    assert 'secret-marker' not in repr(status) + caplog.text
