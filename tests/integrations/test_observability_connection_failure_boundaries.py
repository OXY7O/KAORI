"""Typed Observability draft and HTTP response failure boundaries."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.integrations.observability.alert_source.providers.alertmanager import runtime as alert_runtime
from app.integrations.observability.alert_source.providers.alertmanager.application import service as alert_service
from app.integrations.observability.alert_source.providers.alertmanager.application.forms import (
    AlertmanagerInstanceForm,
)
from app.integrations.observability.alert_source.providers.alertmanager.exceptions import (
    AlertmanagerAuthError,
    AlertmanagerConnectionError,
    AlertmanagerResponseError,
)
from app.integrations.observability.metrics_source.adapters.prometheus_http import runtime as metrics_runtime
from app.integrations.observability.metrics_source.adapters.prometheus_http.client import PrometheusHttpQueryClient
from app.integrations.observability.metrics_source.adapters.prometheus_http.runtime import PrometheusHttpRuntimeService
from app.integrations.observability.metrics_source.application import service as metrics_service
from app.integrations.observability.metrics_source.application.contracts import MetricsSourceConfigurationInput
from app.integrations.observability.metrics_source.exceptions import (
    MetricsQueryError,
    MetricsSourceAuthenticationError,
    MetricsSourceConnectionError,
)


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


@pytest.mark.parametrize('error_type', [AlertmanagerConnectionError, AlertmanagerAuthError, AlertmanagerResponseError])
def test_alertmanager_runtime_persists_bounded_provider_failure(monkeypatch, error_type):
    instance = SimpleNamespace(endpoint='https://alerts.invalid', timeout=5)
    error = error_type('fixture-private-marker')
    client = Mock()
    client.test_connection.side_effect = error
    monkeypatch.setattr(alert_runtime, 'build_client', Mock(return_value=client))
    mark = Mock()
    monkeypatch.setattr(alert_runtime, 'mark_status', mark)
    with pytest.raises(error_type) as caught:
        alert_runtime.refresh_instance_health(instance)
    assert caught.value is error
    mark.assert_called_once()
    assert mark.call_args.args == (instance,)
    assert mark.call_args.kwargs['status'] == 'disconnected'
    assert mark.call_args.kwargs['commit'] is True
    assert mark.call_args.kwargs['response_time_ms'] is None
    assert 'fixture-private-marker' not in mark.call_args.kwargs['error']


def test_alertmanager_runtime_unexpected_defect_does_not_mark_disconnected(monkeypatch):
    instance = SimpleNamespace(endpoint='https://alerts.invalid', timeout=5)
    client = Mock()
    client.test_connection.side_effect = RuntimeError('fixture defect')
    monkeypatch.setattr(alert_runtime, 'build_client', Mock(return_value=client))
    mark = Mock()
    monkeypatch.setattr(alert_runtime, 'mark_status', mark)
    with pytest.raises(RuntimeError, match='fixture defect'):
        alert_runtime.refresh_instance_health(instance)
    mark.assert_not_called()


@pytest.mark.parametrize('readiness', [None, 'ready'])
def test_alertmanager_runtime_success_preserves_capability_readiness(monkeypatch, readiness):
    instance = SimpleNamespace(detected_version='unknown', readiness_status=readiness, validation_message='existing')
    client = Mock()
    result = {'version': '0.28.0', 'response_time_ms': 12}
    client.test_connection.return_value = result
    monkeypatch.setattr(alert_runtime, 'build_client', Mock(return_value=client))
    mark = Mock()
    monkeypatch.setattr(alert_runtime, 'mark_status', mark)
    session = Mock()
    monkeypatch.setattr(alert_runtime, 'db', SimpleNamespace(session=session))
    assert alert_runtime.refresh_instance_health(instance) == result
    assert instance.detected_version == '0.28.0'
    assert instance.readiness_status == (readiness or 'validation_required')
    if readiness:
        assert instance.validation_message == 'existing'
    mark.assert_called_once_with(instance, status='connected', error=None, response_time_ms=12, commit=False)
    session.commit.assert_called_once_with()


@pytest.mark.parametrize(
    'error_type', [MetricsSourceConnectionError, MetricsSourceAuthenticationError, MetricsQueryError]
)
def test_metrics_runtime_records_only_bounded_provider_failure(monkeypatch, error_type):
    instance = SimpleNamespace(last_status='connected', last_error=None)
    error = error_type('fixture-private-provider-detail')
    client = Mock()
    client.query.side_effect = error
    session = Mock()
    monkeypatch.setattr(metrics_runtime, 'db', SimpleNamespace(session=session))

    with pytest.raises(error_type) as caught:
        PrometheusHttpRuntimeService(instance, client=client).refresh_health()

    assert caught.value is error
    assert instance.last_status == 'disconnected'
    assert instance.last_response_time_ms is None
    assert 'fixture-private' not in instance.last_error
    session.rollback.assert_called_once_with()
    session.commit.assert_called_once_with()


def test_metrics_runtime_unexpected_defect_does_not_record_disconnection(monkeypatch):
    instance = SimpleNamespace(last_status='connected', last_error=None)
    client = Mock()
    client.query.side_effect = RuntimeError('fixture defect')
    session = Mock()
    monkeypatch.setattr(metrics_runtime, 'db', SimpleNamespace(session=session))

    with pytest.raises(RuntimeError, match='fixture defect'):
        PrometheusHttpRuntimeService(instance, client=client).refresh_health()

    assert instance.last_status == 'connected'
    assert instance.last_error is None
    session.commit.assert_not_called()


@pytest.mark.parametrize('fail_commit', [False, True])
def test_metrics_runtime_preserves_validation_and_rolls_back_commit_failure(monkeypatch, fail_commit):
    instance = SimpleNamespace(
        last_status='connected',
        last_error=None,
        last_validated_at=object(),
        capability_profile='existing capability',
        readiness_status='ready',
        validation_message='existing evidence',
    )
    client = Mock()
    client.query.return_value = {'status': 'success'}
    runtime = PrometheusHttpRuntimeService(instance, client=client)
    monkeypatch.setattr(
        runtime,
        '_resolve_compatibility',
        lambda: SimpleNamespace(
            endpoint_compatibility=SimpleNamespace(readiness='ready'),
        ),
    )
    monkeypatch.setattr(runtime, '_store_identity', Mock())
    monkeypatch.setattr(runtime, '_result_payload', Mock(return_value={'last_status': 'connected'}))
    session = Mock()
    monkeypatch.setattr(metrics_runtime, 'db', SimpleNamespace(session=session))

    if fail_commit:
        error = OperationalError('fixture statement', {}, RuntimeError('fixture database failure'))
        session.commit.side_effect = error
        with pytest.raises(OperationalError) as caught:
            runtime.refresh_health()
        assert caught.value is error
        session.rollback.assert_called_once_with()
    else:
        assert runtime.refresh_health() == {'last_status': 'connected'}
        session.rollback.assert_not_called()

    session.commit.assert_called_once_with()
    assert instance.last_error is None
    assert instance.last_status == 'connected'
    assert instance.capability_profile == 'existing capability'
    assert instance.readiness_status == 'ready'
    assert instance.validation_message == 'existing evidence'


def test_metrics_runtime_rolls_back_failed_disconnection_record(monkeypatch):
    instance = SimpleNamespace(last_status='connected', last_error=None)
    client = Mock()
    client.query.side_effect = MetricsSourceConnectionError('private provider detail')
    session = Mock()
    error = OperationalError('fixture statement', {}, RuntimeError('fixture database failure'))
    session.commit.side_effect = error
    monkeypatch.setattr(metrics_runtime, 'db', SimpleNamespace(session=session))

    with pytest.raises(OperationalError) as caught:
        PrometheusHttpRuntimeService(instance, client=client).refresh_health()

    assert caught.value is error
    assert session.rollback.call_count == 2
    session.commit.assert_called_once_with()
