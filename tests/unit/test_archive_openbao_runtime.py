"""Archive source selection and historical destination boundary (#5609)."""

from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import service
from app.artifact_storage import openbao_credentials
from app.integrations.secrets_management.secrets_pki.providers.archive_s3_credential_material import (
    ArchiveS3CredentialMaterial,
)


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
        service.build_artifact_storage_for_backend('archive', 's3', locator=locator)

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


@pytest.mark.parametrize('key,value', [
    ('s3_endpoint_url', 'https://other.example.invalid'),
    ('s3_bucket', 'other-bucket'),
])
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
