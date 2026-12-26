"""Exact local inventory provider selection and immutable native KV v2 operation."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import defer, load_only, noload

from app.common.kubespray_inventory_contracts import (
    InventoryProviderHandle,
    canonical_bytes,
    digest,
    inventory_store_path,
)
from app.common.local_provider_policy import require_local_inventory_provider_scope as _require_local_provider_scope
from app.common.secret_provider_contracts import SecretProviderError
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
    _verify_inspection_authority,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.vault.client import VaultClient
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
from app.models.vault import VaultInstance


def _qualified_transport(
    provider_id: int, *, cluster_id: str, mount: str, metadata_only: bool = False,
) -> tuple[str, KV2HTTPTransport]:
    if metadata_only:
        identity = db.session.get(IntegrationInstance, provider_id, populate_existing=True, options=(load_only(
            IntegrationInstance.id, IntegrationInstance.integration_type, IntegrationInstance.enabled,
            IntegrationInstance.lifecycle_status, IntegrationInstance.provider_key, IntegrationInstance.adapter_key,
            raiseload=True,
        ),))
    else:
        identity = db.session.get(IntegrationInstance, provider_id, populate_existing=True)
    if (
        identity is None
        or identity.integration_type != 'secrets_pki'
        or not identity.enabled
        or identity.lifecycle_status != 'active'
    ):
        raise SecretProviderError('The exact registered provider is not active.')
    if identity.provider_key == 'openbao' and identity.adapter_key == 'openbao_http_v1':
        query = OpenBaoInstance.query
        if metadata_only:
            query = query.options(
                noload(OpenBaoInstance.integration_instance),
                load_only(OpenBaoInstance.id, OpenBaoInstance.integration_instance_id, OpenBaoInstance.cluster_id,
                          OpenBaoInstance.ownership, OpenBaoInstance.endpoint, raiseload=True),
            )
        else:
            query = query.options(defer(OpenBaoInstance.secret_id))
        row = query.filter_by(integration_instance_id=identity.id).populate_existing().one_or_none()
        if row is None or row.cluster_id != cluster_id:
            raise SecretProviderError('OpenBao cluster identity does not match.')
        if row.ownership == 'internal' and (
            os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER') != 'openbao'
            or os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT') != row.endpoint
            or row.endpoint != 'https://secret-store:8200'
        ):
            raise SecretProviderError('Internal OpenBao deployment ownership changed.')
        provider, endpoint, namespace = OpenBaoClient, row.endpoint, ''
    elif not metadata_only and identity.provider_key == 'vault' and identity.adapter_key == 'vault_http_v1':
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
        policy=KV2TransportPolicy(
            provider_label=provider.provider_label,
            allowed_origins_env=provider.allowed_origins_env,
            ca_bundle_env=provider.ca_bundle_env,
        ),
        namespace=namespace,
    )
    if transport.endpoint != endpoint:
        raise SecretProviderError('Provider origin is not canonical.')
    return identity.provider_key, transport


def resolve_inventory_provider(
    provider_id: int, *, cluster_id: str, mount: str, metadata_only: bool = False,
) -> InventoryProviderHandle:
    _require_local_provider_scope(provider_id, cluster_id=cluster_id, mount=mount)
    provider_key, transport = (
        _qualified_transport(provider_id, cluster_id=cluster_id, mount=mount, metadata_only=True)
        if metadata_only else _qualified_transport(provider_id, cluster_id=cluster_id, mount=mount)
    )

    def observe(connection_id: int, fingerprint: str, document: dict[str, Any], *, token: str, publish: bool) -> None:
        if metadata_only:
            raise SecretProviderError('Inventory receiver cannot contact the provider.')
        _require_local_provider_scope(provider_id, cluster_id=cluster_id, mount=mount)
        if (
            type(connection_id) is not int
            or connection_id < 1
            or not isinstance(document, dict)
            or set(document) != {'schema', 'provider_id', 'provider_key', 'cluster_id', 'mount', 'inventory'}
            or document.get('schema') != 'kaori.provider.inventory_config.v1'
            or not isinstance(document.get('inventory'), dict)
            or document['inventory'].get('connection_id') != connection_id
            or document['inventory'].get('execution_authorized') is not False
            or document.get('provider_id') != provider_id
            or document.get('provider_key') != provider_key
            or document.get('cluster_id') != cluster_id
            or document.get('mount') != mount
            or not isinstance(fingerprint, str)
            or digest(document) != fingerprint
            or not isinstance(token, str)
            or not 1 <= len(token) <= 4096
            or not token.isascii()
            or any(not 33 <= ord(char) <= 126 for char in token)
        ):
            raise SecretProviderError('Inventory store reference does not match the qualified provider.')
        path = inventory_store_path(mount, connection_id, fingerprint)
        _cluster(transport, provider_key, cluster_id)
        _verify_inspection_authority(transport, token, max_ttl=3600)
        _verify_or_publish(transport, path, document, fingerprint, token=token, publish=publish)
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


def _verify_or_publish(
    transport: KV2HTTPTransport,
    path: str,
    expected: dict[str, Any],
    fingerprint: str,
    *,
    token: str,
    publish: bool,
    before_write: Callable[[], None] | None = None,
) -> None:
    if digest(expected) != fingerprint:
        raise SecretProviderError('Inventory store reference does not match the exact document.')
    status, body = transport._request(path, token=token)
    if status == 404 and publish:
        if before_write is not None:
            before_write()
        # CAS zero only admits a never-created path, including after a soft
        # deletion. A collision or concurrent write is never overwritten.
        status, written = transport._request(
            path, method='POST', token=token, payload={'options': {'cas': 0}, 'data': {'document': expected}}
        )
        native = written.get('data')
        if (
            status != 200
            or not isinstance(native, dict)
            or type(native.get('version')) is not int
            or native['version'] != 1
        ):
            raise SecretProviderError('Immutable inventory publication was not confirmed; review the exact path.')
        status, body = transport._request(path, token=token)
    if status != 200 or not _exact_readback(body, expected):
        raise SecretProviderError('Exact inventory version readback is unavailable or mismatched.')
