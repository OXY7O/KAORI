"""Exact local inventory provider selection and immutable native KV v2 operation."""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy.orm import defer

from app.common.secret_provider_contracts import SecretProviderError
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.inventory_document import canonical_bytes, digest
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference, stored_document
from app.infrastructure_automation.provider_operations import InventoryProviderHandle
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
    _verify_inspection_authority,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.vault.client import VaultClient
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
from app.models.vault import VaultInstance


def resolve_inventory_provider(provider_id: int, *, cluster_id: str, mount: str) -> InventoryProviderHandle:
    identity = db.session.get(IntegrationInstance, provider_id, populate_existing=True)
    if (
        identity is None
        or identity.integration_type != 'secrets_pki'
        or not identity.enabled
        or identity.lifecycle_status != 'active'
    ):
        raise SecretProviderError('The exact registered provider is not active.')
    if identity.provider_key == 'openbao' and identity.adapter_key == 'openbao_http_v1':
        row = (
            OpenBaoInstance.query.options(defer(OpenBaoInstance.secret_id))
            .filter_by(integration_instance_id=identity.id)
            .populate_existing()
            .one_or_none()
        )
        if row is None or row.cluster_id != cluster_id:
            raise SecretProviderError('OpenBao cluster identity does not match.')
        if row.ownership == 'internal' and (
            os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER') != 'openbao'
            or os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT') != row.endpoint
            or row.endpoint != 'https://secret-store:8200'
        ):
            raise SecretProviderError('Internal OpenBao deployment ownership changed.')
        provider, endpoint, namespace = OpenBaoClient, row.endpoint, ''
    elif identity.provider_key == 'vault' and identity.adapter_key == 'vault_http_v1':
        vault = (
            VaultInstance.query.options(defer(VaultInstance.secret_id))
            .filter_by(integration_instance_id=identity.id)
            .populate_existing()
            .one_or_none()
        )
        if vault is None or not vault.verify_ssl or mount not in (vault.kv2_mounts or ()) or vault.namespace:
            raise SecretProviderError('An approved root-namespace Vault KV v2 mount is required.')
        provider, endpoint, namespace = VaultClient, vault.endpoint, ''
    else:
        raise SecretProviderError('No supported exact provider; fallback is forbidden.')
    if not os.getenv(provider.ca_bundle_env, '').strip():
        raise SecretProviderError('Explicit provider-specific CA trust is required.')
    transport = KV2HTTPTransport(
        endpoint=endpoint,
        provider_label=provider.provider_label,
        allowed_origins_env=provider.allowed_origins_env,
        ca_bundle_env=provider.ca_bundle_env,
        namespace=namespace,
    )
    if transport.endpoint != endpoint:
        raise SecretProviderError('Provider origin is not canonical.')
    provider_key = identity.provider_key

    def observe(
        reference: InventoryStoreReference, inventory: dict[str, Any], *, token: str, publish: bool
    ) -> None:
        if (
            reference.provider_id != provider_id
            or reference.provider_key != provider_key
            or reference.cluster_id != cluster_id
            or reference.mount != mount
        ):
            raise SecretProviderError('Inventory store reference does not match the qualified provider.')
        _cluster(transport, provider_key, cluster_id)
        _verify_inspection_authority(transport, token, max_ttl=3600)
        verify_or_publish(transport, reference, inventory, token=token, publish=publish)
        _cluster(transport, provider_key, cluster_id)
        _verify_inspection_authority(transport, token, max_ttl=3600)

    return InventoryProviderHandle(provider_key=provider_key, endpoint=transport.endpoint, observe=observe)


def _cluster(transport: KV2HTTPTransport, provider_key: str, cluster_id: str) -> None:
    if provider_key == 'openbao':
        _require_current_cluster(transport, cluster_id=cluster_id)
        return
    status, data = transport._request('/v1/sys/health')
    if (
        status != 200
        or data.get('initialized') is not True
        or data.get('sealed') is not False
        or data.get('standby') is not False
        or data.get('performance_standby', False) is not False
        or data.get('cluster_id') != cluster_id
    ):
        raise SecretProviderError('Vault active cluster identity is unqualified.')


def _exact_readback(body: dict[str, Any], expected: dict[str, Any]) -> bool:
    outer = body.get('data')
    if not isinstance(outer, dict):
        return False
    metadata, data = outer.get('metadata'), outer.get('data')
    return (
        isinstance(metadata, dict)
        and type(metadata.get('version')) is int
        and metadata['version'] == 1
        and metadata.get('destroyed') is False
        and metadata.get('deletion_time') == ''
        and isinstance(data, dict)
        and set(data) == {'document'}
        and isinstance(data['document'], dict)
        and canonical_bytes(data['document']) == canonical_bytes(expected)
    )


def verify_or_publish(
    transport: KV2HTTPTransport,
    reference: InventoryStoreReference,
    inventory: dict[str, Any],
    *,
    token: str,
    publish: bool,
) -> None:
    expected = stored_document(reference, inventory)
    if digest(expected) != reference.fingerprint:
        raise SecretProviderError('Inventory store reference does not match the exact document.')
    status, body = transport._request(reference.path, token=token)
    if status == 404 and publish:
        # CAS zero only admits a never-created path, including after a soft
        # deletion. A collision or concurrent write is never overwritten.
        status, written = transport._request(
            reference.path, method='POST', token=token, payload={'options': {'cas': 0}, 'data': {'document': expected}}
        )
        native = written.get('data')
        if (
            status != 200
            or not isinstance(native, dict)
            or type(native.get('version')) is not int
            or native['version'] != 1
        ):
            raise SecretProviderError('Immutable inventory publication was not confirmed; review the exact path.')
        status, body = transport._request(reference.path, token=token)
    if status != 200 or not _exact_readback(body, expected):
        raise SecretProviderError('Exact inventory version readback is unavailable or mismatched.')
