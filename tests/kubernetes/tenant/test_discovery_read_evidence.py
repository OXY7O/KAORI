"""Tenant discovery requires a complete provider list before displaying Missing."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kubernetes.client.rest import ApiException
from kubernetes.config.config_exception import ConfigException
from urllib3.exceptions import HTTPError

from app.kubernetes.tenant import discovery_reads
from app.kubernetes.tenant import discovery_service as service


@pytest.fixture
def provider(monkeypatch):
    cluster = SimpleNamespace(id='cluster-1', name='Cluster 1')
    tenant = SimpleNamespace(
        id=7, name='Governed Tenant', slug='governed', provider_reference='governed', provider_evidence_json={}
    )
    managed_ns = SimpleNamespace(environment=SimpleNamespace(tenant=tenant), provider_reference='native')
    query = Mock()
    query.join.return_value = query
    query.order_by.return_value = query
    query.all.return_value = [cluster]
    column = Mock()
    monkeypatch.setattr(service, 'Cluster', SimpleNamespace(query=query, name=column, id=column))
    monkeypatch.setattr(service, '_managed_capsule_map', lambda _: {(cluster.id, 'governed'): tenant})
    monkeypatch.setattr(service, '_managed_namespace_map', lambda _: {(cluster.id, 'native'): managed_ns})
    monkeypatch.setattr(service, 'present_user_datetime', lambda _: 'test timestamp')
    client = Mock()
    client.core_api.return_value.list_namespace.return_value = SimpleNamespace(items=[])
    client.custom_objects_api.return_value.list_cluster_custom_object.return_value = {'items': []}
    build = Mock(return_value=client)
    monkeypatch.setattr(service.runtime_adapter, 'build_client', build)
    return (
        build,
        client.core_api.return_value.list_namespace,
        client.custom_objects_api.return_value.list_cluster_custom_object,
    )


def _rows(context):
    return {(row['provider_key'], row['provider_status']) for row in context['tenant_discovery_rows']}


def test_complete_empty_lists_prove_missing_resources(provider):
    context = service.get_tenant_discovery_context()
    assert not context['tenant_discovery_errors']
    assert _rows(context) == {('native_kubernetes', 'Missing'), ('capsule', 'Missing')}


def test_capsule_falls_back_only_on_version_absence(provider):
    _, _, capsule = provider
    capsule.side_effect = [ApiException(status=404), {'items': []}]
    context = service.get_tenant_discovery_context()
    assert ('capsule', 'Missing') in _rows(context)
    assert [call.args[1] for call in capsule.call_args_list] == ['v1beta2', 'v1beta1']
    assert not context['tenant_discovery_errors']


def test_absent_capsule_api_is_not_missing_evidence(provider):
    _, _, capsule = provider
    capsule.side_effect = ApiException(status=404)
    context = service.get_tenant_discovery_context()
    assert _rows(context) == {('native_kubernetes', 'Missing')}
    assert not context['tenant_discovery_errors']
    assert capsule.call_count == 2


@pytest.mark.parametrize('error', [ApiException(status=403, reason='private-marker'), HTTPError('private-marker')])
def test_capsule_provider_failure_does_not_erase_native_evidence(provider, error):
    _, _, capsule = provider
    capsule.side_effect = error
    context = service.get_tenant_discovery_context()
    assert _rows(context) == {('native_kubernetes', 'Missing')}
    assert context['tenant_discovery_errors'][0]['message'] == 'Live Capsule Tenant discovery failed.'
    assert 'private-marker' not in repr(context['tenant_discovery_errors'])
    assert capsule.call_count == 1


@pytest.mark.parametrize('payload', [{}, {'items': [{}]}, {'items': [], 'metadata': {'continue': 'next'}}])
def test_partial_or_malformed_capsule_list_cannot_prove_missing(provider, payload):
    _, _, capsule = provider
    capsule.return_value = payload
    context = service.get_tenant_discovery_context()
    assert _rows(context) == {('native_kubernetes', 'Missing')}
    assert context['tenant_discovery_errors'][0]['message'] == 'Live Capsule Tenant discovery failed.'


@pytest.mark.parametrize(
    'payload',
    [
        SimpleNamespace(items=None),
        SimpleNamespace(items=[None]),
        SimpleNamespace(items=[], metadata=SimpleNamespace(_continue='next')),
    ],
)
def test_partial_or_malformed_namespace_list_cannot_prove_missing(provider, payload):
    _, namespace, capsule = provider
    namespace.return_value = payload
    context = service.get_tenant_discovery_context()
    assert not _rows(context)
    assert context['tenant_discovery_errors'][0]['message'] == 'Live Kubernetes namespace discovery failed.'
    capsule.assert_not_called()


@pytest.mark.parametrize(
    'error', [ConfigException('private-marker'), discovery_reads.KubernetesCredentialUnavailable('private-marker')]
)
def test_configuration_errors_use_bounded_namespace_feedback(provider, error):
    build, _, capsule = provider
    build.side_effect = error
    context = service.get_tenant_discovery_context()
    assert not _rows(context)
    assert context['tenant_discovery_errors'][0]['message'] == 'Live Kubernetes namespace discovery failed.'
    assert 'private-marker' not in repr(context['tenant_discovery_errors'])
    capsule.assert_not_called()


@pytest.mark.parametrize('source', [1, 2])
def test_unexpected_defects_reach_the_request_owner(provider, source):
    provider[source].side_effect = RuntimeError('unexpected defect')
    with pytest.raises(RuntimeError, match='unexpected defect'):
        service.get_tenant_discovery_context()
