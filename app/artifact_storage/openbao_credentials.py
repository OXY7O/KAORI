"""Independent opt-in Archive S3 runtime credential authority (#5609)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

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
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    REGISTRATION_JWT_MOUNT,
    local_provider_enabled,
)
from app.models.openbao import OpenBaoInstance
from app.security.authority_files import read_authority_file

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


_ACTIVE_AUTHORITY = Path('/run/kaori/archive-active')
_ACTIVE_CONSUMERS = ('web', 'maintenance-worker')


def _require_active_settings(settings: dict[str, str]) -> None:
    selector_keys = ('ARCHIVE_OPENBAO_PROVIDER_ID', 'ARCHIVE_OPENBAO_VERSION', 'ARCHIVE_OPENBAO_ROLE_ID')
    destination_keys = (
        'ARCHIVE_S3_BUCKET',
        'ARCHIVE_S3_REGION',
        'ARCHIVE_S3_ENDPOINT_URL',
        'ARCHIVE_S3_PREFIX',
        'ARCHIVE_S3_FORCE_PATH_STYLE',
    )
    if set(settings) != {*selector_keys, *destination_keys, 'ARCHIVE_S3_CA_MODE'}:
        raise _deny()
    if any(settings[key] != os.getenv(key) for key in selector_keys):
        raise _deny()
    for key in destination_keys:
        value = current_app.config.get(key)
        actual = str(value or '') if key != 'ARCHIVE_S3_FORCE_PATH_STYLE' else str(value).lower()
        if settings[key] != actual:
            raise _deny()


def _require_active_peer(row: OpenBaoInstance, settings: dict[str, str], readers: dict[str, str]) -> None:
    if current_app.config.get('REPORT_STORAGE_BACKEND') == 's3':
        if (
            os.getenv('KAORI_REPORT_NATIVE_ACTIVE') != 'true'
            or os.getenv('KAORI_REPORT_NATIVE_CLUSTER_ID') != row.cluster_id
            or current_app.config.get('REPORT_S3_BUCKET') == settings['ARCHIVE_S3_BUCKET']
            or set(readers.values())
            & {
                os.getenv('KAORI_REPORT_NATIVE_' + name + '_PUBLIC_SHA256')
                for name in ('WEB', 'MAINTENANCE_WORKER', 'REPORTS_WORKER')
            }
        ):
            raise _deny()
    elif current_app.config.get('REPORT_STORAGE_BACKEND') != 'local':
        raise _deny()


def _require_active_trust(settings: dict[str, str], trust: str) -> None:
    if (
        os.getenv('ARCHIVE_OPENBAO_ROLE_ID') != reader_role('archive')
        or current_app.config.get('ARCHIVE_STORAGE_BACKEND') != 's3'
        or os.getenv('ARCHIVE_OPENBAO_SECRET_ID_FILE') != '/run/kaori/archive-openbao/secret-id'
        or os.getenv('AWS_CA_BUNDLE')
        or current_app.config.get('ARCHIVE_S3_ACCESS_KEY_ID')
        or current_app.config.get('ARCHIVE_S3_SECRET_ACCESS_KEY')
    ):
        raise _deny()
    ca = str(current_app.config.get('ARCHIVE_S3_CA_BUNDLE') or '')
    if settings['ARCHIVE_S3_CA_MODE'] == 'system':
        if trust != 'system' or ca:
            raise _deny()
    elif settings['ARCHIVE_S3_CA_MODE'] == 'private-ca':
        if ca != str(_ACTIVE_AUTHORITY / 's3-ca.crt'):
            raise _deny()
        bundle = read_authority_file(_ACTIVE_AUTHORITY, 's3-ca.crt', max_bytes=16384)
        if bundle is None or trust != 'private-ca:' + hashlib.sha256(bundle).hexdigest():
            raise _deny()
    else:
        raise _deny()


def active_reader_fingerprint(row: OpenBaoInstance) -> str:
    raw = read_authority_file(_ACTIVE_AUTHORITY, 'intent.json')
    if raw is None or os.getenv('KAORI_ARCHIVE_NATIVE_ACTIVE') != 'true':
        raise _deny()
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or set(data) != {'schema', 'cluster_id', 'settings', 'readers', 'trust'}
        or data['schema'] != 'kaori.archive.native-active.v1'
        or data['cluster_id'] != row.cluster_id
        or row.auth_mount != REGISTRATION_JWT_MOUNT
        or os.getenv('KAORI_ARCHIVE_NATIVE_CLUSTER_ID') != row.cluster_id
        or os.getenv('KAORI_ARCHIVE_NATIVE_S3_CA') != data['trust']
        or os.getenv('KAORI_ARCHIVE_NATIVE_CANDIDATE') == 'true'
    ):
        raise _deny()
    settings, readers = data['settings'], data['readers']
    consumer = os.getenv('KAORI_ARCHIVE_NATIVE_CONSUMER', '')
    if (
        not isinstance(readers, dict)
        or set(readers) != set(_ACTIVE_CONSUMERS)
        or any(not isinstance(v, str) or not re.fullmatch(r'[a-f0-9]{64}', v) for v in readers.values())
        or len(set(readers.values())) != 2
        or consumer not in readers
        or not isinstance(settings, dict)
    ):
        raise _deny()
    _require_active_settings(settings)
    _require_active_peer(row, settings, readers)
    _require_active_trust(settings, data['trust'])
    return readers[consumer]


def resolve_runtime_credentials() -> ArchiveS3CredentialMaterial:
    """Resolve only a pinned independent Archive pair; no ENV/SDK fallback."""
    try:
        require_independent_configuration()
        provider_id, version = selector()
        role_id = os.environ['ARCHIVE_OPENBAO_ROLE_ID']
        path = os.environ['ARCHIVE_OPENBAO_SECRET_ID_FILE']
        fingerprint = None
        if local_provider_enabled():
            row = registered_target(provider_id)
        else:
            active = os.getenv('KAORI_ARCHIVE_NATIVE_ACTIVE') == 'true'
            candidate = os.getenv('KAORI_ARCHIVE_NATIVE_CANDIDATE') == 'true'
            if (
                active == candidate
                or role_id != reader_role('archive')
                or path != '/run/kaori/archive-openbao/secret-id'
                or current_app.config.get('ARCHIVE_STORAGE_BACKEND') != 's3'
            ):
                raise _deny()
            row = registered_target(provider_id, archive_server=True)
            if row.auth_mount != REGISTRATION_JWT_MOUNT:
                raise _deny()
            if active:
                fingerprint = active_reader_fingerprint(row)
        if role_id == reader_role('archive'):
            client, token = acquire_reader_token(
                endpoint=row.endpoint,
                cluster_id=row.cluster_id,
                scope='archive',
                identity_file=path,
                expected_public_sha256=fingerprint,
            )
        else:
            client = OpenBaoClient(
                endpoint=row.endpoint,
                auth_mount=AUTH_MOUNT,
                role_id=role_id,
                secret_id=protected_secret_id(path),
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
