"""Archive source selection and historical destination boundary (#5609)."""

from types import SimpleNamespace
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


def test_archive_config_never_exposes_report_fallback_in_provider_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    _archive_source(monkeypatch)
    monkeypatch.setenv('REPORT_S3_ACCESS_KEY_ID', 'report-access')
    monkeypatch.setenv('REPORT_S3_SECRET_ACCESS_KEY', 'report-secret')
    assert _archive_legacy_credentials() == (None, None)
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env')
    assert _archive_legacy_credentials() == ('report-access', 'report-secret')


def test_archive_publication_material_never_uses_report_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    _archive_source(monkeypatch)
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env')
    monkeypatch.setenv('REPORT_S3_ACCESS_KEY_ID', 'report-access')
    monkeypatch.setenv('REPORT_S3_SECRET_ACCESS_KEY', 'report-secret')
    with pytest.raises(SecretProviderError):
        openbao_credentials.legacy_material()


@pytest.mark.parametrize('publish', [True, False])
def test_archive_operator_exact_scope_and_cas(archive_app, monkeypatch: pytest.MonkeyPatch, publish: bool) -> None:
    _archive_source(monkeypatch)
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env')
    monkeypatch.setenv('ARCHIVE_S3_ACCESS_KEY_ID', 'archive-access')
    monkeypatch.setenv('ARCHIVE_S3_SECRET_ACCESS_KEY', 'archive-secret')
    row = SimpleNamespace(endpoint='https://secret-store:8200', auth_mount='registration', cluster_id='cluster')
    client = Mock()
    policy = openbao_credentials.PUBLISH_POLICY if publish else openbao_credentials.COMPARE_POLICY
    identity = (200, {'data': {'policies': [policy], 'identity_policies': []}})
    client._request.side_effect = (
        [identity, (404, {}), (200, {'data': {'version': 1}})] if publish else [identity, (200, {})]
    )
    monkeypatch.setattr(openbao_credentials, 'registered_target', Mock(return_value=row))
    monkeypatch.setattr(openbao_credentials, 'OpenBaoClient', Mock(return_value=client))
    monkeypatch.setattr(openbao_credentials, '_verify_inspection_authority', Mock())
    monkeypatch.setattr(openbao_credentials, '_require_current_cluster', Mock())
    reader = Mock(return_value=ArchiveS3CredentialMaterial('archive-access', 'archive-secret'))
    monkeypatch.setattr(openbao_credentials, 'read_exact_material', reader)

    with archive_app.app_context():
        openbao_credentials.publish_or_compare('synthetic-token', publish=publish)

    assert reader.call_args.kwargs['data_path'] == openbao_credentials.DATA_PATH
    assert reader.call_args.kwargs['metadata_path'] == openbao_credentials.METADATA_PATH
    if publish:
        write = client._request.call_args_list[2]
        assert write.args == ('/v1/' + openbao_credentials.DATA_PATH,)
        assert write.kwargs['payload']['options'] == {'cas': 0}
    else:
        assert client._request.call_count == 2


def test_archive_operator_wrong_policy_denied_before_data_access(archive_app, monkeypatch: pytest.MonkeyPatch) -> None:
    _archive_source(monkeypatch)
    monkeypatch.setenv('ARCHIVE_S3_CREDENTIAL_SOURCE', 'env')
    monkeypatch.setenv('ARCHIVE_S3_ACCESS_KEY_ID', 'archive-access')
    monkeypatch.setenv('ARCHIVE_S3_SECRET_ACCESS_KEY', 'archive-secret')
    row = SimpleNamespace(endpoint='https://secret-store:8200', auth_mount='registration', cluster_id='cluster')
    client = Mock()
    client._request.return_value = (200, {'data': {'policies': ['kaori-report-storage-read']}})
    monkeypatch.setattr(openbao_credentials, 'registered_target', Mock(return_value=row))
    monkeypatch.setattr(openbao_credentials, 'OpenBaoClient', Mock(return_value=client))
    monkeypatch.setattr(openbao_credentials, '_verify_inspection_authority', Mock())

    with archive_app.app_context(), pytest.raises(SecretProviderError):
        openbao_credentials.publish_or_compare('synthetic-token', publish=True)

    client._request.assert_called_once_with('/v1/auth/token/lookup-self', token='synthetic-token')
