"""Independent opt-in Archive S3 runtime credential authority (#5609)."""

from __future__ import annotations

import os

from flask import current_app

from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    ArchiveS3CredentialMaterial,
    qualify_archive_s3_credential_payload,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import REGISTRATION_JWT_MOUNT, local_provider_enabled
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_reader_token, reader_role,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import (
    protected_secret_id,
    read_exact_material,
    registered_target,
    runtime_token,
)

DATA_PATH = 'kaori-config/data/archive-storage/s3'
METADATA_PATH = 'kaori-config/metadata/archive-storage/s3'
RUNTIME_POLICY = 'kaori-archive-storage-read'
AUTH_MOUNT = 'kaori-archive-approle'


def _deny() -> SecretProviderError:
    return SecretProviderError('Archive OpenBao credential source is unavailable or unqualified.')


def credential_source() -> str:
    return os.getenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env')


def _positive(name: str) -> int:
    value = os.getenv(name, '')
    if not value.isascii() or not value.isdigit() or len(value) > 10:
        raise _deny()
    result = int(value)
    if not 1 <= result <= 2_147_483_647:
        raise _deny()
    return result


def selector() -> tuple[int, int]:
    return _positive('ARCHIVE_OPENBAO_PROVIDER_ID'), _positive('ARCHIVE_OPENBAO_VERSION')


def require_independent_configuration() -> None:
    """Validate source declaration only; do not authenticate or read Archive material."""
    if credential_source() != 'openbao':
        raise _deny()
    if any(os.getenv(key) for key in ('ARCHIVE_S3_ACCESS_KEY_ID', 'ARCHIVE_S3_SECRET_ACCESS_KEY')):
        raise _deny()
    selector()
    role_id = os.getenv('ARCHIVE_OPENBAO_ROLE_ID', '')
    path = os.getenv('ARCHIVE_OPENBAO_SECRET_ID_FILE', '')
    if not role_id or len(role_id) > 255 or not os.path.isabs(path):
        raise _deny()
    if role_id.endswith('-reader-jwt') and role_id != reader_role('archive'):
        raise _deny()
    if role_id == current_app.config.get('REPORT_OPENBAO_ROLE_ID'):
        raise _deny()
    report_path = str(current_app.config.get('REPORT_OPENBAO_SECRET_ID_FILE') or '')
    if report_path and os.path.normpath(path) == os.path.normpath(report_path):
        raise _deny()


def resolve_runtime_credentials() -> ArchiveS3CredentialMaterial:
    """Resolve only a pinned independent Archive pair; no ENV/SDK fallback."""
    try:
        require_independent_configuration()
        provider_id, version = selector()
        role_id = os.environ['ARCHIVE_OPENBAO_ROLE_ID']
        path = os.environ['ARCHIVE_OPENBAO_SECRET_ID_FILE']
        if local_provider_enabled():
            row = registered_target(provider_id)
        else:
            if (os.getenv('KAORI_ARCHIVE_NATIVE_CANDIDATE') != 'true'
                    or role_id != reader_role('archive') or path != '/run/kaori/archive-openbao/secret-id'
                    or current_app.config.get('ARCHIVE_STORAGE_BACKEND') != 's3'):
                raise _deny()
            row = registered_target(provider_id, archive_candidate=True)
            if row.auth_mount != REGISTRATION_JWT_MOUNT:
                raise _deny()
        if role_id == reader_role('archive'):
            client, token = acquire_reader_token(
                endpoint=row.endpoint, cluster_id=row.cluster_id, scope='archive', identity_file=path,
            )
        else:
            client = OpenBaoClient(
                endpoint=row.endpoint, auth_mount=AUTH_MOUNT,
                role_id=role_id, secret_id=protected_secret_id(path),
            )
            _require_current_cluster(client, cluster_id=row.cluster_id)
            token = client.login()
        runtime_token(client, token, policy=RUNTIME_POLICY)
        result = read_exact_material(
            client,
            token,
            version,
            row.cluster_id,
            data_path=DATA_PATH,
            metadata_path=METADATA_PATH,
            qualify=qualify_archive_s3_credential_payload,
        )
        runtime_token(client, token, policy=RUNTIME_POLICY)
        return result
    except Exception:
        raise _deny() from None
