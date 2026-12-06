"""Typed Observability draft and HTTP response failure boundaries."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.observability.alert_source.providers.alertmanager.application import service as alert_service
from app.integrations.observability.alert_source.providers.alertmanager.application.forms import (
    AlertmanagerInstanceForm,
)
from app.integrations.observability.alert_source.providers.alertmanager.exceptions import AlertmanagerConnectionError
from app.integrations.observability.metrics_source.adapters.prometheus_http.client import PrometheusHttpQueryClient
from app.integrations.observability.metrics_source.adapters.prometheus_http.runtime import PrometheusHttpRuntimeService
from app.integrations.observability.metrics_source.application import service as metrics_service
from app.integrations.observability.metrics_source.application.contracts import MetricsSourceConfigurationInput
from app.integrations.observability.metrics_source.exceptions import MetricsQueryError, MetricsSourceConnectionError


@pytest.mark.parametrize('payload', [None, [], 'invalid', 12, True])
def test_metrics_http_rejects_non_object_json(monkeypatch, payload):
    config = SimpleNamespace(endpoint='https://metrics.invalid', auth_type='none', timeout=5, verify_ssl=True)
    client = PrometheusHttpQueryClient(config)
    response = Mock(status_code=200)
    response.json.return_value = payload
    monkeypatch.setattr(client.session, 'get', Mock(return_value=response))
    with pytest.raises(MetricsQueryError, match='non-object JSON'):
        client.query('vector(1)')


@pytest.mark.parametrize('data', [None, [], 'invalid', {'version': 12}, {'version': None}])
def test_metrics_build_info_rejects_malformed_identity(data):
    config = SimpleNamespace(provider_key='prometheus', compatibility_profile_override=None)
    client = Mock()
    client.get_build_info.return_value = {'data': data}
    with pytest.raises(MetricsQueryError, match='malformed'):
        PrometheusHttpRuntimeService(config, client=client)._resolve_compatibility()


def _metrics_configuration():
    return MetricsSourceConfigurationInput(
        name='Fixture metrics',
        description=None,
        provider_key='prometheus',
        endpoint='https://metrics.invalid',
        compatibility_profile_override=None,
        auth_type='none',
        username=None,
        password=None,
        bearer_token=None,
        timeout=5,
        verify_ssl=True,
        enabled=True,
    )


def _alert_configuration():
    return AlertmanagerInstanceForm(
        name='Fixture alerts',
        description=None,
        deployment_type='external_managed',
        endpoint='https://alerts.invalid',
        auth_type='none',
        username=None,
        password=None,
        bearer_token=None,
        timeout=5,
        verify_ssl=True,
        enabled=True,
    )


def test_metrics_draft_handles_typed_failure_without_persistence(monkeypatch):
    provider = Mock()
    provider.execute.side_effect = MetricsSourceConnectionError('fixture-private-marker')
    monkeypatch.setattr(metrics_service, 'get_integration', Mock(return_value=provider))
    monkeypatch.setattr(metrics_service, 'metrics_backend_request_path', Mock(return_value='/api/v1/query'))
    result = metrics_service.test_metrics_source_connection(_metrics_configuration())
    assert result['connected'] is False
    assert 'fixture-private-marker' not in repr(result)
    assert provider.execute.call_args.kwargs == {'persist': False}


def test_metrics_draft_unexpected_defect_is_not_provider_failure(monkeypatch):
    provider = Mock()
    provider.execute.side_effect = LookupError('fixture defect')
    monkeypatch.setattr(metrics_service, 'get_integration', Mock(return_value=provider))
    monkeypatch.setattr(metrics_service, 'metrics_backend_request_path', Mock(return_value='/api/v1/query'))
    with pytest.raises(LookupError, match='fixture defect'):
        metrics_service.test_metrics_source_connection(_metrics_configuration())


def test_alertmanager_draft_handles_typed_failure_without_persistence(monkeypatch):
    client = Mock()
    client.test_connection.side_effect = AlertmanagerConnectionError('fixture-private-marker')
    provider = Mock()
    provider.execute.return_value = client
    monkeypatch.setattr(alert_service, 'get_integration', Mock(return_value=provider))
    result = alert_service.test_alertmanager_form_connection(_alert_configuration())
    assert result['connected'] is False
    assert 'fixture-private-marker' not in repr(result)
    assert provider.execute.call_args.args[0] == 'client.build'
    client.test_connection.assert_called_once_with()


def test_alertmanager_draft_unexpected_defect_is_not_provider_failure(monkeypatch):
    client = Mock()
    client.test_connection.side_effect = LookupError('fixture defect')
    provider = Mock()
    provider.execute.return_value = client
    monkeypatch.setattr(alert_service, 'get_integration', Mock(return_value=provider))
    with pytest.raises(LookupError, match='fixture defect'):
        alert_service.test_alertmanager_form_connection(_alert_configuration())


@pytest.mark.parametrize('payload', [{'data': {}}, {}])
def test_metrics_build_info_missing_version_retains_unknown(payload):
    config = SimpleNamespace(provider_key='prometheus', compatibility_profile_override=None)
    client = Mock()
    client.get_build_info.return_value = payload
    resolution = PrometheusHttpRuntimeService(config, client=client)._resolve_compatibility()
    assert resolution.endpoint_version == 'unknown'


def test_metrics_http_object_payload_is_preserved(monkeypatch):
    config = SimpleNamespace(endpoint='https://metrics.invalid', auth_type='none', timeout=5, verify_ssl=True)
    client = PrometheusHttpQueryClient(config)
    payload = {'status': 'success', 'data': {'resultType': 'vector', 'result': []}}
    response = Mock(status_code=200)
    response.json.return_value = payload
    monkeypatch.setattr(client.session, 'get', Mock(return_value=response))
    assert client.query('vector(1)') == payload
