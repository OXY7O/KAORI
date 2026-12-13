"""Local OpenBao registration and connection evidence; no credential consumption."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from flask import current_app, has_app_context
from sqlalchemy.orm import defer

from app.common.local_provider_policy import local_provider_enabled as local_provider_enabled
from app.common.pagination import paginate_query
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
    SecretProviderError,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_transport import (
    validate_auth_mount,
    validate_secret_endpoint,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    ExternalOpenBaoClient,
    OpenBaoClient,
    _verify_inspection_authority,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_registration import (
    REGISTRATION_AUTH_MOUNT,
    REGISTRATION_ROLE,
    verify_native_registration_proxy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
from app.models.runtime import IntegrationRuntimeObservation
from app.platform_operations.notifications.service import stage_operational_activity

_INTERNAL = 'https://secret-store:8200'
REGISTRATION_JWT_MOUNT = 'kaori-runtime-registration-reader-jwt'
REGISTRATION_JWT_ROLE = 'runtime'


def internal_provider_enabled() -> bool:
    """Keep external registration local; qualify only an explicit native server job."""
    if local_provider_enabled():
        return True
    if not (
        has_app_context()
        and os.getenv('APP_ENV') == 'production'
        and current_app.config.get('APP_ENV') == 'production'
        and re.fullmatch(r'kaori-app-[a-z0-9]+(?:-[a-z0-9]+)*', os.getenv('KAORI_SERVER_NATIVE_TARGET', ''))
        and os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER') == 'openbao'
        and os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT') == _INTERNAL
        and os.getenv(OpenBaoClient.ca_bundle_env, '').strip()
    ):
        return False
    try:
        from app.security.native_server_startup import read_native_startup_material

        context = current_app.extensions.get('kaori_external_registration_material')
        if context is None:
            read_native_startup_material(os.environ)
        else:
            read_native_startup_material(os.environ, external_migration=context)
    except ValueError:
        return False
    return True


@dataclass(frozen=True, slots=True, repr=False)
class OpenBaoConnectionInput:
    name: str
    ownership: str
    endpoint: str
    cluster_id: str
    auth_mount: str
    role_id: str
    secret_id: str
    tls_ca_pem: str | None = None


def _require_connection(values: OpenBaoConnectionInput) -> None:
    enabled = internal_provider_enabled() if values.ownership == 'internal' else local_provider_enabled()
    if not enabled:
        raise SecretProviderError('Qualified OpenBao environment is required.')
    if values.ownership == 'internal' and (
        values.tls_ca_pem is not None or not os.getenv(OpenBaoClient.ca_bundle_env, '').strip()
    ):
        raise SecretProviderError('Internal OpenBao requires installer-owned explicit CA trust.')
    if values.ownership not in ('internal', 'external'):
        raise SecretProviderError('Explicit ownership is required.')
    if values.ownership == 'internal':
        if (
            os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER') != 'openbao'
            or os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT') != _INTERNAL
            or values.endpoint != _INTERNAL
        ):
            raise SecretProviderError('Internal OpenBao must match the deployment-owned configuration.')
    elif values.endpoint == _INTERNAL:
        raise SecretProviderError('The bundled endpoint cannot be registered as external.')
    if values.auth_mount == REGISTRATION_JWT_MOUNT:
        raise SecretProviderError('Legacy internal registration JWT mount is retired.')
    if (
        validate_secret_endpoint(
            values.endpoint,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            provider_label='OpenBao',
            committed_provider='openbao' if values.ownership == 'external' else None,
        )
        != values.endpoint
        or str(UUID(values.cluster_id)) != values.cluster_id
        or validate_auth_mount(values.auth_mount) != values.auth_mount
        or not 2 <= len(values.name) <= 160
        or not 1 <= len(values.role_id) <= 255
        or not 1 <= len(values.secret_id) <= 4096
    ):
        raise SecretProviderError('Canonical endpoint, cluster UUID and AppRole settings are required.')


def verify_health(row: OpenBaoInstance) -> None:
    enabled = internal_provider_enabled() if row.ownership == 'internal' else local_provider_enabled()
    if not enabled or row.ownership not in ('internal', 'external'):
        raise SecretProviderError('Qualified OpenBao environment is required.')
    if row.ownership == 'internal' and (
        row.tls_ca_pem is not None or not os.getenv(OpenBaoClient.ca_bundle_env, '').strip()
    ):
        raise SecretProviderError('Internal OpenBao requires installer-owned explicit CA trust.')
    if row.ownership == 'internal' and (
        os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER') != 'openbao'
        or os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT') != _INTERNAL
        or row.endpoint != _INTERNAL
    ):
        raise SecretProviderError('Internal deployment configuration changed.')
    if row.ownership == 'external' and row.endpoint == _INTERNAL:
        raise SecretProviderError('The bundled endpoint cannot be registered as external.')
    transport = KV2HTTPTransport(
        endpoint=row.endpoint,
        policy=KV2TransportPolicy(
            provider_label=OpenBaoClient.provider_label,
            allowed_origins_env=OpenBaoClient.allowed_origins_env,
            ca_bundle_env=OpenBaoClient.ca_bundle_env if row.ownership == 'internal' else None,
            committed_provider='openbao' if row.ownership == 'external' else None,
            tls_ca_pem=row.tls_ca_pem,
        ),
    )
    if transport.endpoint != row.endpoint:
        raise SecretProviderError('OpenBao endpoint is not canonical.')
    _require_current_cluster(transport, cluster_id=row.cluster_id)


def verify_registered_native_health(row: OpenBaoInstance) -> None:
    """Observe health of the installer-registered identity, not live Proxy authority."""
    identity = row.integration_instance
    metadata = identity.metadata_json
    if (
        row.ownership != 'internal'
        or row.internal_slot != 'bundled'
        or row.auth_mount != REGISTRATION_AUTH_MOUNT
        or row.role_id != REGISTRATION_ROLE
        or row.name != 'KAORI Internal Secret Store'
        or not isinstance(metadata, dict)
        or metadata.get('ownership') != 'internal'
        or metadata.get('auth_type') != 'native_proxy'
        or row.secret_id != ''
    ):
        raise SecretProviderError('Committed native registration identity is not qualified.')
    verify_health(row)


def authenticate_connection(values: OpenBaoConnectionInput) -> tuple[KV2HTTPTransport, str]:
    """Dispatch by the committed exact auth mount; never fall back after failure."""
    if values.auth_mount == REGISTRATION_AUTH_MOUNT:
        raise SecretProviderError('Native Proxy registration does not expose a direct authentication token.')
    if values.ownership == 'internal':
        raise SecretProviderError(
            'Internal registration requires the private native Proxy; direct authentication is retired.'
        )
    _require_connection(values)
    client_type = ExternalOpenBaoClient
    client = client_type(
        endpoint=values.endpoint,
        auth_mount=values.auth_mount,
        role_id=values.role_id,
        secret_id=values.secret_id,
        tls_ca_pem=values.tls_ca_pem,
    )
    _require_current_cluster(client, cluster_id=values.cluster_id)
    return client, client.login()


def verify_connection(values: OpenBaoConnectionInput) -> None:
    """Fresh exact identity test; token is bounded and never returned."""
    client, token = authenticate_connection(values)
    try:
        _verify_inspection_authority(client, token, max_ttl=3600)
        _require_current_cluster(client, cluster_id=values.cluster_id)
    finally:
        del token


def register_connection(values: OpenBaoConnectionInput, *, actor_id: int | None) -> OpenBaoInstance:
    """Register exact connection only after fresh native observation; never mark credential-ready."""
    if values.ownership == 'internal' or values.auth_mount == REGISTRATION_AUTH_MOUNT:
        raise SecretProviderError('Native Proxy registration requires installer authority.')
    verify_connection(values)
    return _persist_connection(values, actor_id=actor_id)


def verify_native_registration_values(values: OpenBaoConnectionInput) -> None:
    """Validate the exact installer-owned, credential-free registration identity."""
    if (
        not internal_provider_enabled()
        or os.getenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER') != 'openbao'
        or os.getenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT') != _INTERNAL
        or values.ownership != 'internal'
        or values.endpoint != _INTERNAL
        or values.auth_mount != REGISTRATION_AUTH_MOUNT
        or values.role_id != REGISTRATION_ROLE
        or values.secret_id != ''
        or values.tls_ca_pem is not None
        or not os.getenv(OpenBaoClient.ca_bundle_env, '').strip()
        or values.name != 'KAORI Internal Secret Store'
    ):
        raise SecretProviderError('Native Proxy registration identity is not qualified.')
    verify_native_registration_proxy(values.cluster_id)


def register_native_proxy(values: OpenBaoConnectionInput) -> OpenBaoInstance:
    """Installer-only persistence after the bootstrap role and Proxy checks."""
    verify_native_registration_values(values)
    return _persist_connection(values, actor_id=None)


def _persist_connection(values: OpenBaoConnectionInput, *, actor_id: int | None) -> OpenBaoInstance:
    committed = False
    try:
        identity = IntegrationInstance()
        identity.integration_type = 'secrets_pki'
        identity.provider_key = 'openbao'
        identity.adapter_key = 'openbao_http_v1'
        identity.name = values.name
        identity.enabled = True
        identity.lifecycle_status = 'active'
        identity.readiness_status = 'validation_required'
        identity.health_status = 'connected'
        identity.last_checked_at = datetime.now(UTC)
        identity.metadata_json = {
            'provider_label': 'OpenBao',
            'ownership': values.ownership,
            'auth_type': ('native_proxy' if values.auth_mount == REGISTRATION_AUTH_MOUNT else 'approle'),
        }
        row = OpenBaoInstance()
        row.integration_instance = identity
        row.ownership = values.ownership
        row.internal_slot = 'bundled' if values.ownership == 'internal' else None
        row.endpoint = values.endpoint
        row.cluster_id = values.cluster_id
        row.auth_mount = values.auth_mount
        row.role_id = values.role_id
        # Existing encrypted credential storage: JWT mounts hold the enrolled private signer,
        # never a JWT assertion or a provider token. Legacy AppRole rows retain their SecretID.
        # Native Proxy uses the existing empty-string no-credential representation.
        row.secret_id = values.secret_id
        row.tls_ca_pem = values.tls_ca_pem
        row.detected_version = '2.7.3'
        db.session.add(row)
        db.session.flush()
        stage_operational_activity(
            user_id=actor_id,
            event_type='openbao_connection_registered',
            status='success',
            title='OpenBao connection registered',
            message='Connection verified; independent credential authority remains pending.',
            metadata={'integration_instance_id': identity.id, 'provider': 'openbao', 'ownership': values.ownership},
            delivery_policy='audit_only',
        )
        db.session.commit()
        committed = True
        return row
    finally:
        if not committed:
            # Discard the identity, connection and audit together even when
            # cancellation interrupts the caller before commit.
            db.session.rollback()


def connection_values(row: OpenBaoInstance) -> OpenBaoConnectionInput:
    return OpenBaoConnectionInput(
        row.name,
        row.ownership,
        row.endpoint,
        row.cluster_id,
        row.auth_mount,
        row.role_id,
        row.secret_id,
        row.tls_ca_pem,
    )


def get_connection(instance_id: int) -> OpenBaoInstance | None:
    return (
        OpenBaoInstance.query.options(defer(OpenBaoInstance.secret_id))
        .join(OpenBaoInstance.integration_instance)
        .filter(
            OpenBaoInstance.id == instance_id,
            IntegrationInstance.integration_type == 'secrets_pki',
            IntegrationInstance.provider_key == 'openbao',
        )
        .first()
    )


def list_connections(*, page: int, per_page: int) -> tuple[list[OpenBaoInstance], dict[str, Any]]:
    query = (
        OpenBaoInstance.query.options(defer(OpenBaoInstance.secret_id))
        .join(OpenBaoInstance.integration_instance)
        .filter(IntegrationInstance.integration_type == 'secrets_pki', IntegrationInstance.provider_key == 'openbao')
        .order_by(OpenBaoInstance.id.asc())
    )
    return paginate_query(query, page=page, per_page=per_page)


def runtime_history(row: OpenBaoInstance) -> list[IntegrationRuntimeObservation]:
    """Do not join Vault history by the independent provider-record primary key."""
    return (
        IntegrationRuntimeObservation.query.filter_by(
            integration_instance_id=row.integration_instance_id,
            integration_type='secrets_pki',
            provider_key='openbao',
            adapter_key='openbao_http_v1',
        )
        .order_by(IntegrationRuntimeObservation.observed_at.desc(), IntegrationRuntimeObservation.id.desc())
        .limit(5)
        .all()
    )
