"""Opt-in service credential resolver candidate (#5611)."""

from __future__ import annotations

import os
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.authentication.identity_provider.catalog import provider_definition
from app.access.authentication.identity_provider.credential_material import (
    IdentityCredentialScope,
    IdentityServiceCredential,
    qualify_identity_service_credential,
)
from app.access.authentication.identity_provider.credential_source import native_ldap_owned
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import REGISTRATION_JWT_MOUNT
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_reader_token, reader_role,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import (
    protected_secret_id,
    read_exact_material,
    registered_target,
    runtime_token,
)
from app.models import IdentityProvider

AUTH_MOUNT = 'kaori-identity-approle'


def _deny() -> SecretProviderError:
    return SecretProviderError('Identity provider OpenBao service credential is unavailable or unqualified.')


def scope_for_provider(provider: IdentityProvider) -> IdentityCredentialScope:
    """Bind an admitted committed instance to the actual adapter target."""
    if provider_definition(provider.provider_key).adapter_key != provider.adapter_key:
        raise _deny()
    config = provider.configuration_json or {}
    adapter = provider.adapter_key
    if adapter == 'ldap':
        from app.access.authentication.identity_provider.adapters.ldap.client import resolve_ldap_transport

        uri = str(config.get('server_uri') or '').strip()
        mode = str(config.get('tls_mode') or 'ldaps').strip().lower()
        resolve_ldap_transport(uri, mode, allow_plaintext=False)
        target = f'{mode}:{uri}'
        principal = str(config.get('bind_dn') or '').strip()
    elif adapter == 'google_oidc':
        from app.access.authentication.identity_provider.providers.google.browser import GOOGLE_TOKEN_URL

        target = GOOGLE_TOKEN_URL
        principal = str(config.get('client_id') or '').strip()
    elif adapter == 'github_oauth2':
        from app.access.authentication.identity_provider.providers.github.browser import GITHUB_TOKEN_URL

        target = GITHUB_TOKEN_URL
        principal = str(config.get('client_id') or '').strip()
    else:
        raise _deny()
    return IdentityCredentialScope(
        provider.id,
        provider.key,
        adapter,
        provider.authentication_revision,
        target,
        principal,
    )


def _disabled_native_candidate_allowed(provider: IdentityProvider) -> bool:
    mode = os.getenv('KAORI_LDAP_NATIVE_OPERATOR')
    return (
        native_ldap_owned(provider)
        and os.getenv('APP_ENV') == 'production'
        and os.getenv('KAORI_LDAP_NATIVE_PROVIDER_ID') == str(provider.id)
        and (
            mode == 'publish'
            or (mode == 'verify-candidate' and os.getenv('KAORI_LDAP_NATIVE_CANDIDATE') == 'true')
        )
    )


def _current_scope(provider_id: int) -> IdentityCredentialScope:
    """Read committed state; disabled native LDAP is visible only to its exact isolated operator."""
    with Session(db.engine, autoflush=False) as session:
        provider = session.execute(
            select(IdentityProvider).where(IdentityProvider.id == provider_id)
        ).scalar_one_or_none()
        if provider is None or (not provider.enabled and not _disabled_native_candidate_allowed(provider)):
            raise _deny()
        return scope_for_provider(provider)


@dataclass(frozen=True, slots=True, repr=False)
class _RuntimeSelection:
    store_provider_id: int
    version: int
    role_id: str
    secret_id_file: str


def _positive(value: str) -> int:
    if not value.isascii() or not value.isdigit() or len(value) > 10:
        raise _deny()
    result = int(value)
    if not 1 <= result <= 2_147_483_647:
        raise _deny()
    return result


def _selection(scope: IdentityCredentialScope) -> _RuntimeSelection:
    prefix = f'KAORI_IDP_{scope.provider_id}_'
    if os.getenv(prefix + 'CREDENTIAL_SOURCE') != 'openbao':
        raise _deny()
    role_id = os.getenv(prefix + 'OPENBAO_ROLE_ID', '')
    path = os.getenv(prefix + 'OPENBAO_SECRET_ID_FILE', '')
    if not role_id or len(role_id) > 255 or any(not char.isprintable() or char.isspace() for char in role_id):
        raise _deny()
    if path != f'/run/kaori/identity-openbao/{scope.provider_id}/secret-id':
        raise _deny()
    return _RuntimeSelection(
        _positive(os.getenv(prefix + 'OPENBAO_PROVIDER_ID', '')),
        _positive(os.getenv(prefix + 'OPENBAO_VERSION', '')),
        role_id,
        path,
    )


def resolve_service_credential(scope: IdentityCredentialScope) -> IdentityServiceCredential:
    """Require exact committed scope, pinned native version and dedicated role.

    This candidate is deliberately not a caller-facing authorization API.
    The adapter and existing authentication proof fence separately admit use.
    """
    try:
        if _current_scope(scope.provider_id) != scope:
            raise _deny()
        selection = _selection(scope)
        server = os.getenv('APP_ENV') == 'production'
        if server:
            if (os.getenv('KAORI_LDAP_NATIVE_CANDIDATE') != 'true'
                    or scope.adapter_key != 'ldap' or selection.role_id != reader_role(f'ldap-{scope.provider_id}')
                    or os.getenv('KAORI_LDAP_NATIVE_PROVIDER_ID') != str(scope.provider_id)):
                raise _deny()
            row = registered_target(selection.store_provider_id, ldap_server=True)
            if row.auth_mount != REGISTRATION_JWT_MOUNT or os.getenv('KAORI_LDAP_NATIVE_CLUSTER_ID') != row.cluster_id:
                raise _deny()
        else:
            row = registered_target(selection.store_provider_id)
        policy = f'kaori-identity-{scope.adapter_key}-{scope.provider_id}-read'
        if selection.role_id.endswith('-reader-jwt'):
            reader_scope = f'ldap-{scope.provider_id}'
            if scope.adapter_key != 'ldap' or selection.role_id != reader_role(reader_scope):
                raise _deny()
            client, token = acquire_reader_token(
                endpoint=row.endpoint, cluster_id=row.cluster_id, scope=reader_scope,
                identity_file=selection.secret_id_file,
            )
        else:
            client = OpenBaoClient(
                endpoint=row.endpoint, auth_mount=AUTH_MOUNT,
                role_id=selection.role_id, secret_id=protected_secret_id(selection.secret_id_file),
            )
            _require_current_cluster(client, cluster_id=row.cluster_id)
            token = client.login()
        runtime_token(client, token, policy=policy)
        material = read_exact_material(
            client,
            token,
            selection.version,
            row.cluster_id,
            data_path=scope.data_path,
            metadata_path=scope.metadata_path,
            qualify=lambda payload: qualify_identity_service_credential(payload, scope=scope),
        )
        runtime_token(client, token, policy=policy)
        if _current_scope(scope.provider_id) != scope or _selection(scope) != selection:
            raise _deny()
        return material
    except Exception:
        raise _deny() from None
