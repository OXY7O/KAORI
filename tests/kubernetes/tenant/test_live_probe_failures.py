"""Only known Kubernetes probe failures count as provider unreachability."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kubernetes.client.rest import ApiException
from kubernetes.config.config_exception import ConfigException
from urllib3.exceptions import ReadTimeoutError

from app.integrations.orchestration.container_orchestrator.adapters.kubernetes_api import validation
from app.kubernetes.cluster import service as cluster_service
from app.kubernetes.tenant import live_connection


def _mock_version_client():
    client = Mock()
    client.version_api.return_value.get_code.return_value = SimpleNamespace(
        git_version='v1.33.0', platform='linux/amd64'
    )
    return client


def test_runtime_probe_keeps_lightweight_success_contract(monkeypatch):
    client = _mock_version_client()
    monkeypatch.setattr(validation, 'KubernetesClient', Mock(return_value=client))
    result = validation.test_cluster_runtime_health('test-only')
    assert result['success'] is True
    assert result['version'] == 'v1.33.0'
    assert result['request_path'] == '/version'
    client.connect.assert_not_called()


@pytest.mark.parametrize(
    'error,code',
    [
        (ApiException(status=403, reason='Forbidden private-marker'), 'authentication_failed'),
        (ReadTimeoutError(None, '/version', 'timed out private-marker'), 'connection_timeout'),
        (ConfigException('private-marker'), 'connection_failed'),
    ],
)
def test_expected_runtime_errors_keep_safe_diagnostics(monkeypatch, caplog, error, code):
    client = _mock_version_client()
    client.version_api.return_value.get_code.side_effect = error
    monkeypatch.setattr(validation, 'KubernetesClient', Mock(return_value=client))
    result = validation.test_cluster_runtime_health('test-only', endpoint='https://cluster.example.invalid')
    assert result['success'] is False
    assert result['failure_code'] == code
    assert result['request_path'] == '/version'
    assert 'private-marker' not in repr(result) + caplog.text


def test_unexpected_probe_failure_does_not_persist_disconnected_health(monkeypatch):
    client = _mock_version_client()
    client.version_api.return_value.get_code.side_effect = RuntimeError('internal defect')
    cluster = SimpleNamespace(last_check='prior', status='connected')
    connection = SimpleNamespace(
        kubeconfig='test-only', server='https://cluster.example.invalid', verify_ssl=True, allow_weak_tls=False
    )
    commit = Mock()
    synchronize = Mock()
    monkeypatch.setattr(validation, 'KubernetesClient', Mock(return_value=client))
    monkeypatch.setattr(cluster_service, 'connection_for_cluster', lambda _: connection)
    monkeypatch.setattr(cluster_service, '_sync_kubernetes_runtime', synchronize)
    monkeypatch.setattr(cluster_service, 'db', SimpleNamespace(session=SimpleNamespace(commit=commit)))
    with pytest.raises(RuntimeError, match='internal defect'):
        cluster_service.refresh_cluster_runtime_health(cluster)
    assert (cluster.status, cluster.last_check) == ('connected', 'prior')
    synchronize.assert_not_called()
    commit.assert_not_called()


@pytest.fixture
def tenant_probe(monkeypatch):
    clusters = [
        SimpleNamespace(
            id=i,
            name=f'Cluster {i}',
            environment='test',
            kubernetes_connection=SimpleNamespace(detected_version='prior'),
        )
        for i in (1, 2)
    ]
    query = Mock()
    query.join.return_value = query
    query.order_by.return_value = query
    query.all.return_value = clusters
    column = Mock()
    monkeypatch.setattr(live_connection, 'Cluster', SimpleNamespace(query=query, id=column, name=column))
    monkeypatch.setattr(live_connection, 'present_user_datetime', lambda _: 'test timestamp')
    first = _mock_version_client()
    second = _mock_version_client()
    monkeypatch.setattr(live_connection.runtime_adapter, 'build_client', Mock(side_effect=[first, second]))
    return first.version_api.return_value.get_code, second.version_api.return_value.get_code


def test_tenant_known_failure_preserves_reachable_peer_and_bounded_message(tenant_probe):
    first, second = tenant_probe
    first.side_effect = ApiException(status=503, reason='private-marker')
    result = live_connection.get_live_tenant_connection_context()['tenant_live_connection']
    assert result['status'] == 'Partial'
    assert result['scope_label'] == '1 / 2 Clusters'
    assert [row['reachable'] for row in result['rows']] == [False, True]
    assert [row['version'] for row in result['rows']] == ['prior', 'v1.33.0']
    assert 'private-marker' not in repr(result)
    first.assert_called_once_with(_request_timeout=3)
    second.assert_called_once_with(_request_timeout=3)


def test_tenant_unexpected_failure_is_not_counted_as_provider_unreachability(tenant_probe):
    first, _ = tenant_probe
    first.side_effect = RuntimeError('internal defect')
    with pytest.raises(RuntimeError, match='internal defect'):
        live_connection.get_live_tenant_connection_context()
