"""Opt-in local Report S3 runtime material and operator migration (#5532)."""

from __future__ import annotations

import os
import stat

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import defer

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
    _verify_inspection_authority,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    local_provider_enabled,
    verify_health,
)
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    ReportS3CredentialMaterial,
    qualify_report_s3_credential_payload,
)
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance

DATA_PATH = 'kaori-config/data/report-storage/s3'
METADATA_PATH = 'kaori-config/metadata/report-storage/s3'
RUNTIME_POLICY = 'kaori-report-storage-read'


def credential_source() -> str:
    return str(current_app.config.get('REPORT_S3_CREDENTIAL_SOURCE', 'env'))


def _deny() -> SecretProviderError:
    return SecretProviderError('Report OpenBao credential source is unavailable or unqualified.')


def _positive(value: object) -> int:
    if type(value) not in (str, int) or not str(value).isascii() or not str(value).isdigit():
        raise _deny()
    number = int(str(value))
    if not 1 <= number <= 2_147_483_647:
        raise _deny()
    return number


def selector() -> tuple[int, int]:
    return (
        _positive(current_app.config.get('REPORT_OPENBAO_PROVIDER_ID')),
        _positive(current_app.config.get('REPORT_OPENBAO_VERSION')),
    )


def require_archive_independence() -> None:
    # Historical Archive S3 access may remain relevant with a local active backend.
    if current_app.config.get('ARCHIVE_STORAGE_BACKEND') == 's3' or current_app.config.get('ARCHIVE_S3_BUCKET'):
        source = os.getenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env')
        if source == 'openbao':
            from app.artifact_storage.openbao_credentials import require_independent_configuration

            require_independent_configuration()
        elif source != 'env' or not all(
            os.getenv(key, '').strip() for key in ('ARCHIVE_S3_ACCESS_KEY_ID', 'ARCHIVE_S3_SECRET_ACCESS_KEY')
        ):
            raise SecretProviderError('Configure and qualify the independent Archive S3 credential pair first.')


def _registered_target() -> OpenBaoInstance:
    if not local_provider_enabled():
        raise _deny()
    provider_id, _ = selector()
    row = db.session.execute(
        select(OpenBaoInstance)
        .options(defer(OpenBaoInstance.secret_id))
        .join(OpenBaoInstance.integration_instance)
        .where(
            OpenBaoInstance.integration_instance_id == provider_id,
            OpenBaoInstance.ownership == 'internal',
            OpenBaoInstance.internal_slot == 'bundled',
            IntegrationInstance.provider_key == 'openbao',
            IntegrationInstance.adapter_key == 'openbao_http_v1',
            IntegrationInstance.integration_type == 'secrets_pki',
            IntegrationInstance.enabled.is_(True),
            IntegrationInstance.lifecycle_status == 'active',
        )
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise _deny()
    verify_health(row)
    return row


def _secret_id() -> str:
    path = str(current_app.config.get('REPORT_OPENBAO_SECRET_ID_FILE') or '')
    if not path or not os.path.isabs(path):
        raise _deny()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise _deny()
        value = stream.read(4098).decode('ascii').removesuffix('\n')
    if not 1 <= len(value) <= 4096 or any(not 33 <= ord(c) <= 126 for c in value):
        raise _deny()
    return value


def _client(row: OpenBaoInstance, *, runtime: bool) -> OpenBaoClient:
    role_id = str(current_app.config.get('REPORT_OPENBAO_ROLE_ID') or '') if runtime else 'unused'
    if not role_id or len(role_id) > 255:
        raise _deny()
    return OpenBaoClient(
        endpoint=row.endpoint,
        auth_mount='kaori-report-approle' if runtime else row.auth_mount,
        role_id=role_id,
        secret_id=_secret_id() if runtime else 'unused',
    )


def _metadata_current(client: OpenBaoClient, token: str, version: int) -> None:
    status, response = client._request('/v1/' + METADATA_PATH, token=token)
    data = response.get('data')
    if status != 200 or not isinstance(data, dict) or type(data.get('current_version')) is not int:
        raise _deny()
    versions = data.get('versions')
    entry = versions.get(str(version)) if isinstance(versions, dict) else None
    if (
        data['current_version'] != version
        or not isinstance(entry, dict)
        or entry.get('destroyed') is not False
        or entry.get('deletion_time') != ''
    ):
        raise _deny()


def read_exact(client: OpenBaoClient, token: str, version: int, cluster_id: str) -> ReportS3CredentialMaterial:
    _require_current_cluster(client, cluster_id=cluster_id)
    _metadata_current(client, token, version)
    status, response = client._request('/v1/' + DATA_PATH, token=token, kv2_version=version)
    outer = response.get('data')
    if status != 200 or not isinstance(outer, dict):
        raise _deny()
    meta = outer.get('metadata')
    if (
        not isinstance(meta, dict)
        or type(meta.get('version')) is not int
        or meta['version'] != version
        or meta.get('destroyed') is not False
        or meta.get('deletion_time') != ''
    ):
        raise _deny()
    material = qualify_report_s3_credential_payload(outer.get('data'))
    _metadata_current(client, token, version)
    _require_current_cluster(client, cluster_id=cluster_id)
    return material


def _runtime_token(client: OpenBaoClient, token: str) -> None:
    _verify_inspection_authority(client, token, max_ttl=300)
    status, response = client._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        status != 200
        or not isinstance(data, dict)
        or data.get('policies') != [RUNTIME_POLICY]
        or data.get('identity_policies') not in (None, [])
        or data.get('renewable') is not False
    ):
        raise _deny()


def resolve_runtime_credentials() -> ReportS3CredentialMaterial:
    try:
        if credential_source() != 'openbao':
            raise _deny()
        require_archive_independence()
        row = _registered_target()
        _, version = selector()
        client = _client(row, runtime=True)
        _require_current_cluster(client, cluster_id=row.cluster_id)
        token = client.login()
        _runtime_token(client, token)
        result = read_exact(client, token, version, row.cluster_id)
        _runtime_token(client, token)
        return result
    except Exception:
        raise _deny() from None


def legacy_material() -> ReportS3CredentialMaterial:
    return qualify_report_s3_credential_payload(
        {
            'schema': SCHEMA,
            'access_key_id': current_app.config.get('REPORT_S3_ACCESS_KEY_ID'),
            'secret_access_key': current_app.config.get('REPORT_S3_SECRET_ACCESS_KEY'),
        }
    )


def publish_or_compare(token: str, *, publish: bool) -> None:
    """Explicit operator-only first publication or comparison; never overwrite."""
    try:
        if credential_source() != 'env':
            raise _deny()
        require_archive_independence()
        row = _registered_target()
        _, version = selector()
        pair = legacy_material()
        client = _client(row, runtime=False)
        _verify_inspection_authority(client, token, max_ttl=3600)
        _require_current_cluster(client, cluster_id=row.cluster_id)
        status, _ = client._request('/v1/' + METADATA_PATH, token=token)
        if status == 404 and publish and version == 1:
            code, response = client._request(
                '/v1/' + DATA_PATH,
                method='POST',
                token=token,
                payload={
                    'options': {'cas': 0},
                    'data': {
                        'schema': SCHEMA,
                        'access_key_id': pair.access_key_id,
                        'secret_access_key': pair.secret_access_key,
                    },
                },
            )
            data = response.get('data')
            if (
                code != 200
                or not isinstance(data, dict)
                or type(data.get('version')) is not int
                or data['version'] != 1
            ):
                raise _deny()
        elif status != 200:
            raise _deny()
        actual = read_exact(client, token, version, row.cluster_id)
        if actual != pair:
            raise _deny()
    except Exception:
        raise _deny() from None
