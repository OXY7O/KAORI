"""Archive source selection and historical destination boundary (#5609)."""

import json
from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import openbao_credentials, service
from app.config.storage_helpers import _archive_legacy_credentials
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    ArchiveS3CredentialMaterial,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.reports.storage import openbao_credentials as report_credentials


@pytest.fixture
def archive_app(tmp_path):
    app = Flask(__name__, instance_path=str(tmp_path))
    app.config.update(
        ARCHIVE_STORAGE_BACKEND='s3',
        ARCHIVE_S3_BUCKET='synthetic-archive',
        ARCHIVE_S3_REGION='us-east-1',
        ARCHIVE_S3_ENDPOINT_URL='https://archive.example.invalid',
        ARCHIVE_S3_ACCESS_KEY_ID='legacy-access',
        ARCHIVE_S3_SECRET_ACCESS_KEY='legacy-secret',
        ARCHIVE_S3_FORCE_PATH_STYLE=True,
    )
    return app


def test_archive_openbao_uses_only_resolved_pair(archive_app, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'openbao')
    resolve = Mock(return_value=ArchiveS3CredentialMaterial('provider-access', 'provider-secret'))
    backend = Mock()
    monkeypatch.setattr(openbao_credentials, 'resolve_runtime_credentials', resolve)
    monkeypatch.setattr(service, 'S3ArtifactStorage', backend)

    with archive_app.app_context():
        locator = service.build_storage_locator('archive')
        assert not resolve.called
        assert 's3_access_key_id' not in locator
        assert 's3_secret_access_key' not in locator
        service.build_artifact_storage_for_backend(' Archive ', 's3', locator=locator)

    resolve.assert_called_once_with()
    assert backend.call_args.kwargs['access_key_id'] == 'provider-access'
    assert backend.call_args.kwargs['secret_access_key'] == 'provider-secret'


def test_archive_openbao_denial_never_constructs_sdk(archive_app, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'openbao')
    resolve = Mock(side_effect=RuntimeError('synthetic denial'))
    backend = Mock()
    monkeypatch.setattr(openbao_credentials, 'resolve_runtime_credentials', resolve)
    monkeypatch.setattr(service, 'S3ArtifactStorage', backend)

    with archive_app.app_context(), pytest.raises(RuntimeError, match='synthetic denial'):
        service.build_artifact_storage_for_backend('archive', 's3')

    backend.assert_not_called()


@pytest.mark.parametrize(
    'key,value',
    [
        ('s3_endpoint_url', 'https://other.example.invalid'),
        ('s3_bucket', 'other-bucket'),
        ('s3_prefix', 'other-prefix'),
    ],
)
def test_archive_historical_target_mismatch_denied(
    archive_app, monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'openbao')
    resolve = Mock()
    backend = Mock()
    monkeypatch.setattr(openbao_credentials, 'resolve_runtime_credentials', resolve)
    monkeypatch.setattr(service, 'S3ArtifactStorage', backend)

    with archive_app.app_context(), pytest.raises(RuntimeError, match='independent qualification'):
        service.build_artifact_storage_for_backend('archive', 's3', locator={key: value})

    resolve.assert_not_called()
    backend.assert_not_called()


def test_archive_default_env_path_unchanged(archive_app, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('ARCHIVE_S3_CREDENTIAL_SOURCE', raising=False)
    backend = Mock()
    monkeypatch.setattr(service, 'S3ArtifactStorage', backend)

    with archive_app.app_context():
        service.build_artifact_storage_for_backend('archive', 's3')

    assert backend.call_args.kwargs['access_key_id'] == 'legacy-access'
    assert backend.call_args.kwargs['secret_access_key'] == 'legacy-secret'


def _archive_source(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        'ARCHIVE_S3_CREDENTIAL_SOURCE': 'openbao',
        'ARCHIVE_S3_ACCESS_KEY_ID': '',
        'ARCHIVE_S3_SECRET_ACCESS_KEY': '',
        'ARCHIVE_OPENBAO_PROVIDER_ID': '12',
        'ARCHIVE_OPENBAO_VERSION': '1',
        'ARCHIVE_OPENBAO_ROLE_ID': 'independent-archive-role',
        'ARCHIVE_OPENBAO_SECRET_ID_FILE': '/run/kaori/archive-openbao/secret-id',
    }.items():
        monkeypatch.setenv(key, value)


def test_report_guard_does_not_acquire_archive_material(archive_app, monkeypatch: pytest.MonkeyPatch) -> None:
    _archive_source(monkeypatch)
    resolver = Mock(side_effect=AssertionError('cross-scope material read'))
    monkeypatch.setattr(openbao_credentials, 'resolve_runtime_credentials', resolver)

    with archive_app.app_context():
        report_credentials.require_archive_independence()

    resolver.assert_not_called()


@pytest.mark.parametrize(
    'key,value',
    [
        ('ARCHIVE_S3_ACCESS_KEY_ID', 'legacy-access'),
        ('ARCHIVE_OPENBAO_VERSION', '0'),
        ('ARCHIVE_OPENBAO_ROLE_ID', ''),
        ('ARCHIVE_OPENBAO_SECRET_ID_FILE', 'relative'),
        ('ARCHIVE_S3_CREDENTIAL_SOURCE', 'unknown'),
    ],
)
def test_report_guard_rejects_invalid_archive_source(
    archive_app, monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    _archive_source(monkeypatch)
    monkeypatch.setenv(key, value)

    with archive_app.app_context(), pytest.raises(SecretProviderError):
        report_credentials.require_archive_independence()


def test_archive_config_never_inherits_report_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    _archive_source(monkeypatch)
    monkeypatch.setenv('REPORT_S3_ACCESS_KEY_ID', 'report-access')
    monkeypatch.setenv('REPORT_S3_SECRET_ACCESS_KEY', 'report-secret')
    assert _archive_legacy_credentials() == (None, None)
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env')
    assert _archive_legacy_credentials() == (None, None)
    monkeypatch.setenv('ARCHIVE_S3_ACCESS_KEY_ID', 'archive-access')
    assert _archive_legacy_credentials() == ('archive-access', None)
    monkeypatch.setenv('ARCHIVE_S3_SECRET_ACCESS_KEY', 'archive-secret')
    assert _archive_legacy_credentials() == ('archive-access', 'archive-secret')


@pytest.mark.parametrize('pair', [(None, None), ('archive-access', None), (None, 'archive-secret')])
def test_archive_missing_or_partial_pair_denies_before_sdk(
    archive_app, monkeypatch: pytest.MonkeyPatch, pair: tuple[str | None, str | None]
) -> None:
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env')
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'ambient-access')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'ambient-secret')
    archive_app.config.update(
        ARCHIVE_S3_ACCESS_KEY_ID=pair[0],
        ARCHIVE_S3_SECRET_ACCESS_KEY=pair[1],
    )
    backend = Mock()
    monkeypatch.setattr(service, 'S3ArtifactStorage', backend)
    with archive_app.app_context(), pytest.raises(RuntimeError, match='independent complete credential pair'):
        service.build_artifact_storage_for_backend('archive', 's3')
    backend.assert_not_called()


def test_archive_server_without_explicit_candidate_denies_before_provider_lookup(archive_app, monkeypatch):
    _archive_source(monkeypatch)
    monkeypatch.setattr(openbao_credentials, 'local_provider_enabled', lambda: False)
    target = Mock()
    monkeypatch.setattr(openbao_credentials, 'registered_target', target)
    monkeypatch.delenv('KAORI_ARCHIVE_NATIVE_CANDIDATE', raising=False)
    with archive_app.app_context(), pytest.raises(SecretProviderError):
        openbao_credentials.resolve_runtime_credentials()
    target.assert_not_called()


def test_active_archive_authority_binds_exact_consumer_and_destination(archive_app, monkeypatch):
    _archive_source(monkeypatch)
    monkeypatch.setenv('ARCHIVE_OPENBAO_ROLE_ID', 'kaori-archive-reader-jwt')
    row = Mock(cluster_id='12345678-1234-4234-9234-123456789abc', auth_mount=openbao_credentials.REGISTRATION_JWT_MOUNT)
    archive_app.config.update(
        REPORT_STORAGE_BACKEND='local',
        ARCHIVE_S3_ACCESS_KEY_ID=None,
        ARCHIVE_S3_SECRET_ACCESS_KEY=None,
        ARCHIVE_S3_PREFIX='kaori/archives',
    )
    settings = {
        'ARCHIVE_OPENBAO_PROVIDER_ID': '12',
        'ARCHIVE_OPENBAO_VERSION': '1',
        'ARCHIVE_OPENBAO_ROLE_ID': 'kaori-archive-reader-jwt',
        'ARCHIVE_S3_BUCKET': 'synthetic-archive',
        'ARCHIVE_S3_REGION': 'us-east-1',
        'ARCHIVE_S3_ENDPOINT_URL': 'https://archive.example.invalid',
        'ARCHIVE_S3_PREFIX': 'kaori/archives',
        'ARCHIVE_S3_FORCE_PATH_STYLE': 'true',
        'ARCHIVE_S3_CA_MODE': 'system',
    }
    readers = {'web': 'a' * 64, 'maintenance-worker': 'b' * 64}
    intent = {
        'schema': 'kaori.archive.native-active.v1',
        'cluster_id': row.cluster_id,
        'settings': settings,
        'readers': readers,
        'trust': 'system',
    }
    monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_ACTIVE', 'true')
    monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_CLUSTER_ID', row.cluster_id)
    monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_S3_CA', 'system')
    monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_CONSUMER', 'web')
    monkeypatch.delenv('KAORI_ARCHIVE_NATIVE_CANDIDATE', raising=False)
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    monkeypatch.setattr(openbao_credentials, 'read_authority_file', Mock(return_value=json.dumps(intent).encode()))
    with archive_app.app_context():
        assert openbao_credentials.active_reader_fingerprint(row) == readers['web']
        monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_CONSUMER', 'beat')
        with pytest.raises(SecretProviderError):
            openbao_credentials.active_reader_fingerprint(row)
        monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_CONSUMER', 'maintenance-worker')
        archive_app.config['ARCHIVE_S3_BUCKET'] = 'other'
        with pytest.raises(SecretProviderError):
            openbao_credentials.active_reader_fingerprint(row)
