"""Independent Report S3 native runtime credential authority (#5532)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
from pathlib import Path

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import defer

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
    _verify_inspection_authority,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_reader_token,
    reader_role,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    REGISTRATION_JWT_MOUNT,
    internal_provider_enabled,
    local_provider_enabled,
    verify_health,
)
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    ReportS3CredentialMaterial,
    qualify_report_s3_credential_payload,
)
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
from app.security.authority_files import read_authority_file

DATA_PATH = 'kaori-config/data/report-storage/s3'
METADATA_PATH = 'kaori-config/metadata/report-storage/s3'
RUNTIME_POLICY = 'kaori-report-storage-read'
logger = logging.getLogger(__name__)


class ReportOpenBaoCredentialError(SecretProviderError):
    """Sanitized failure before the Report S3 client can be constructed."""


def credential_source() -> str:
    from app.artifact_storage.service import storage_credential_source

    return storage_credential_source('report')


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
        from app.artifact_storage.service import storage_credential_source

        source = storage_credential_source('archive')
        if source == 'openbao':
            from app.artifact_storage.openbao_credentials import require_independent_configuration

            require_independent_configuration()
        elif source != 'env' or not all(
            os.getenv(key, '').strip() for key in ('ARCHIVE_S3_ACCESS_KEY_ID', 'ARCHIVE_S3_SECRET_ACCESS_KEY')
        ):
            raise SecretProviderError('Configure and qualify the independent Archive S3 credential pair first.')


_ACTIVE_AUTHORITY = Path('/run/kaori/report-active')
_ACTIVE_CONSUMERS = ('web', 'maintenance-worker', 'reports-worker')


def _require_active_settings(settings: dict[str, str]) -> None:
    keys = (
        'REPORT_OPENBAO_PROVIDER_ID',
        'REPORT_OPENBAO_VERSION',
        'REPORT_OPENBAO_ROLE_ID',
        'REPORT_S3_BUCKET',
        'REPORT_S3_REGION',
        'REPORT_S3_ENDPOINT_URL',
        'REPORT_S3_PREFIX',
        'REPORT_S3_FORCE_PATH_STYLE',
        'ARCHIVE_S3_BUCKET',
    )
    if set(settings) != {*keys, 'REPORT_S3_CA_MODE'}:
        raise _deny()
    for key in keys:
        if key == 'ARCHIVE_S3_BUCKET':
            if settings[key] != '':
                raise _deny()
            continue
        value = current_app.config.get(key)
        actual = str(value or '') if key != 'REPORT_S3_FORCE_PATH_STYLE' else str(value).lower()
        if settings[key] != actual:
            raise _deny()


def _require_active_peer(row: OpenBaoInstance, settings: dict[str, str], readers: dict[str, str]) -> None:
    if current_app.config.get('ARCHIVE_STORAGE_BACKEND') == 's3':
        if (
            os.getenv('KAORI_ARCHIVE_NATIVE_ACTIVE') != 'true'
            or os.getenv('KAORI_ARCHIVE_NATIVE_CLUSTER_ID') != row.cluster_id
            or os.getenv('ARCHIVE_S3_CREDENTIAL_SOURCE') != 'openbao'
            or not current_app.config.get('ARCHIVE_S3_BUCKET')
            or current_app.config.get('ARCHIVE_S3_BUCKET') == settings['REPORT_S3_BUCKET']
            or set(readers.values())
            & {os.getenv('KAORI_ARCHIVE_NATIVE_' + name + '_PUBLIC_SHA256') for name in ('WEB', 'MAINTENANCE_WORKER')}
        ):
            raise _deny()
    elif current_app.config.get('ARCHIVE_STORAGE_BACKEND') != 'local' or current_app.config.get('ARCHIVE_S3_BUCKET'):
        raise _deny()


def _require_active_trust(settings: dict[str, str], trust: str) -> None:
    if (
        settings['REPORT_OPENBAO_ROLE_ID'] != reader_role('report')
        or current_app.config.get('REPORT_STORAGE_BACKEND') != 's3'
        or current_app.config.get('REPORT_OPENBAO_SECRET_ID_FILE') != '/run/kaori/report-openbao/secret-id'
    ):
        raise _deny()
    ca = str(current_app.config.get('REPORT_S3_CA_BUNDLE') or '')
    if settings['REPORT_S3_CA_MODE'] == 'system':
        if trust != 'system' or ca or os.getenv('AWS_CA_BUNDLE'):
            raise _deny()
    elif settings['REPORT_S3_CA_MODE'] == 'private-ca':
        if ca != str(_ACTIVE_AUTHORITY / 's3-ca.crt') or os.getenv('AWS_CA_BUNDLE'):
            raise _deny()
        bundle = read_authority_file(_ACTIVE_AUTHORITY, 's3-ca.crt', max_bytes=16384)
        if bundle is None or trust != 'private-ca:' + hashlib.sha256(bundle).hexdigest():
            raise _deny()
    else:
        raise _deny()


def active_reader_fingerprint(row: OpenBaoInstance) -> str:
    """Verify deployment-owned active identity and exact non-secret configuration."""
    raw = read_authority_file(_ACTIVE_AUTHORITY, 'intent.json')
    if raw is None or os.getenv('KAORI_REPORT_NATIVE_ACTIVE') != 'true':
        raise _deny()
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or set(data) != {'schema', 'cluster_id', 'settings', 'readers', 'trust'}
        or data['schema'] != 'kaori.report.native-active.v1'
        or data['cluster_id'] != row.cluster_id
        or row.auth_mount != REGISTRATION_JWT_MOUNT
        or os.getenv('KAORI_REPORT_NATIVE_CLUSTER_ID') != row.cluster_id
        or os.getenv('KAORI_REPORT_NATIVE_S3_CA') != data['trust']
    ):
        raise _deny()
    settings, readers = data['settings'], data['readers']
    consumer = os.getenv('KAORI_REPORT_NATIVE_CONSUMER', '')
    if (
        not isinstance(readers, dict)
        or set(readers) != set(_ACTIVE_CONSUMERS)
        or any(not isinstance(v, str) or not re.fullmatch(r'[a-f0-9]{64}', v) for v in readers.values())
        or len(set(readers.values())) != 3
        or consumer not in readers
        or not isinstance(settings, dict)
        or os.getenv('KAORI_REPORT_NATIVE_CANDIDATE') == 'true'
    ):
        raise _deny()
    _require_active_settings(settings)
    _require_active_peer(row, settings, readers)
    _require_active_trust(settings, data['trust'])
    return readers[consumer]


def _registered_target() -> OpenBaoInstance:
    if not local_provider_enabled():
        # An isolated candidate job or a deployment-owned admitted active reader.
        if not internal_provider_enabled() or not (
            os.getenv('KAORI_REPORT_NATIVE_CANDIDATE') == 'true' or os.getenv('KAORI_REPORT_NATIVE_ACTIVE') == 'true'
        ):
            raise _deny()
        if any(
            os.getenv(key) or current_app.config.get(key)
            for key in (
                'REPORT_S3_ACCESS_KEY_ID',
                'REPORT_S3_SECRET_ACCESS_KEY',
            )
        ):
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


def _metadata_current(client: KV2HTTPTransport, token: str, version: int) -> None:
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


def read_exact(client: KV2HTTPTransport, token: str, version: int, cluster_id: str) -> ReportS3CredentialMaterial:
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


def _runtime_token(client: KV2HTTPTransport, token: str) -> None:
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
    stage = 'source_selection'
    try:
        if credential_source() != 'openbao':
            raise _deny()
        stage = 'archive_independence'
        require_archive_independence()
        stage = 'registered_provider_health'
        row = _registered_target()
        stage = 'exact_version_selector'
        _, version = selector()
        stage = 'reader_authority'
        role = str(current_app.config.get('REPORT_OPENBAO_ROLE_ID') or '')
        active_fingerprint = None
        if not local_provider_enabled() and os.getenv('KAORI_REPORT_NATIVE_ACTIVE') == 'true':
            active_fingerprint = active_reader_fingerprint(row)
        if role == reader_role('report'):
            if any(
                os.getenv(key) or current_app.config.get(key)
                for key in (
                    'REPORT_S3_ACCESS_KEY_ID',
                    'REPORT_S3_SECRET_ACCESS_KEY',
                )
            ):
                raise _deny()
            stage = 'reader_login'
            client, token = acquire_reader_token(
                endpoint=row.endpoint,
                cluster_id=row.cluster_id,
                scope='report',
                identity_file=str(current_app.config.get('REPORT_OPENBAO_SECRET_ID_FILE') or ''),
                expected_public_sha256=active_fingerprint,
            )
        else:
            if role.endswith('-reader-jwt'):
                raise _deny()
            stage = 'protected_identity_file'
            client = _client(row, runtime=True)
            stage = 'cluster_identity'
            _require_current_cluster(client, cluster_id=row.cluster_id)
            stage = 'reader_login'
            token = client.login()
        stage = 'token_authority'
        _runtime_token(client, token)
        stage = 'exact_kv_version'
        result = read_exact(client, token, version, row.cluster_id)
        stage = 'token_recheck'
        _runtime_token(client, token)
        return result
    except Exception:
        # Only fixed stage names; never log the underlying provider exception or material.
        logger.warning('REPORT_OPENBAO_CREDENTIAL=FAIL stage=%s', stage)
        raise ReportOpenBaoCredentialError(str(_deny())) from None
