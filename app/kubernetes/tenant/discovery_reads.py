"""Read-only provider evidence for the Kubernetes Tenant Discovery workspace."""

from __future__ import annotations

from json import JSONDecodeError
from typing import Any

from kubernetes.client.rest import ApiException
from kubernetes.config.config_exception import ConfigException
from urllib3.exceptions import HTTPError
from yaml import YAMLError

from app.integrations.orchestration.container_orchestrator.adapters.kubernetes_api.adapter import (
    KubernetesCredentialUnavailable,
    runtime_adapter,
)
from app.integrations.orchestration.container_orchestrator.adapters.kubernetes_api.client import KubernetesClient
from app.models import Cluster

CAPSULE_GROUP = 'capsule.clastix.io'
CAPSULE_VERSIONS = ('v1beta2', 'v1beta1')


class TenantDiscoveryResponseError(ValueError):
    """A provider list cannot establish whether committed resources are present."""


def _namespace_items(client) -> list[Any]:
    result = client.core_api().list_namespace(_request_timeout=5)
    items = getattr(result, 'items', None)
    if not isinstance(items, list) or getattr(getattr(result, 'metadata', None), '_continue', None):
        raise TenantDiscoveryResponseError('Kubernetes returned incomplete Namespace discovery evidence.')
    for item in items:
        name = getattr(getattr(item, 'metadata', None), 'name', None)
        if not isinstance(name, str) or not name.strip():
            raise TenantDiscoveryResponseError('Kubernetes returned incomplete Namespace discovery evidence.')
    return items


def _capsule_items(client) -> tuple[str | None, list[dict[str, Any]]]:
    api = client.custom_objects_api()
    for version in CAPSULE_VERSIONS:
        try:
            payload = api.list_cluster_custom_object(
                CAPSULE_GROUP,
                version,
                'tenants',
                _request_timeout=5,
            )
        except ApiException as exc:
            if exc.status == 404:
                continue
            raise
        items = payload.get('items') if isinstance(payload, dict) else None
        list_metadata = payload.get('metadata') if isinstance(payload, dict) else None
        if (
            not isinstance(items, list)
            or (list_metadata is not None and not isinstance(list_metadata, dict))
            or (isinstance(list_metadata, dict) and list_metadata.get('continue'))
        ):
            raise TenantDiscoveryResponseError('Capsule returned incomplete Tenant discovery evidence.')
        for item in items:
            metadata = item.get('metadata') if isinstance(item, dict) else None
            name = metadata.get('name') if isinstance(metadata, dict) else None
            if not isinstance(name, str) or not name.strip():
                raise TenantDiscoveryResponseError('Capsule returned incomplete Tenant discovery evidence.')
        return version, items
    return None, []


def read_namespace_evidence(cluster: Cluster) -> tuple[KubernetesClient, list[Any]] | None:
    try:
        client = runtime_adapter.build_client(cluster)
        return client, _namespace_items(client)
    except (
        ApiException,
        ConfigException,
        HTTPError,
        JSONDecodeError,
        KubernetesCredentialUnavailable,
        OSError,
        TenantDiscoveryResponseError,
        YAMLError,
    ):
        return None


def read_capsule_evidence(client: KubernetesClient) -> tuple[str | None, list[dict[str, Any]]] | None:
    try:
        return _capsule_items(client)
    except (
        ApiException,
        ConfigException,
        HTTPError,
        JSONDecodeError,
        OSError,
        TenantDiscoveryResponseError,
        YAMLError,
    ):
        return None
