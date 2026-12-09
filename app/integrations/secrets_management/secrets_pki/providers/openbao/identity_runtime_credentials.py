"""OpenBao-owned exact native identity service credential reader (#5611)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from app.access.authentication.identity_provider.credential_material import qualify_identity_service_credential
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import (
    protected_secret_id,
    read_exact_material,
    registered_target,
    runtime_token,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_reader_token,
    reader_role,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import REGISTRATION_JWT_MOUNT

if TYPE_CHECKING:
    from app.access.authentication.identity_provider.credential_material import (
        IdentityCredentialScope,
        IdentityServiceCredential,
    )
    from app.access.authentication.identity_provider.openbao_credentials import _RuntimeSelection

AUTH_MOUNT = 'kaori-identity-approle'


def _deny() -> SecretProviderError:
    return SecretProviderError('Identity provider OpenBao service credential is unavailable or unqualified.')


def read_identity_service_credential(
    scope: IdentityCredentialScope, selection: _RuntimeSelection
) -> IdentityServiceCredential:
    """Read the exact selected material; authentication owns the scope fence."""
    server = os.getenv('APP_ENV') == 'production'
    if server:
        if (
            os.getenv('KAORI_LDAP_NATIVE_CANDIDATE') != 'true'
            or scope.adapter_key != 'ldap'
            or selection.role_id != reader_role(f'ldap-{scope.provider_id}')
            or os.getenv('KAORI_LDAP_NATIVE_PROVIDER_ID') != str(scope.provider_id)
        ):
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
            endpoint=row.endpoint,
            cluster_id=row.cluster_id,
            scope=reader_scope,
            identity_file=selection.secret_id_file,
        )
    else:
        client = OpenBaoClient(
            endpoint=row.endpoint,
            auth_mount=AUTH_MOUNT,
            role_id=selection.role_id,
            secret_id=protected_secret_id(selection.secret_id_file),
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
    return material
