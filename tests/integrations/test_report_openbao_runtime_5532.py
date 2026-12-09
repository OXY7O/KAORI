"""Synthetic regression for exact versions and source isolation."""

import json
from unittest.mock import Mock

import pytest
from flask import Flask

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import SCHEMA
from app.reports.storage import openbao_credentials as credentials


def _metadata(version=1):
    return 200, {'data': {'current_version': version, 'versions': {'1': {'destroyed': False, 'deletion_time': ''}}}}


def _data(version=1, destroyed=False):
    return 200, {
        'data': {
            'metadata': {'version': version, 'destroyed': destroyed, 'deletion_time': ''},
            'data': {'schema': SCHEMA, 'access_key_id': 'synthetic-id', 'secret_access_key': 'synthetic-secret'},
        }
    }


def test_exact_current_pair(monkeypatch):
    monkeypatch.setattr(credentials, '_require_current_cluster', Mock())
    client = Mock()
    client._request.side_effect = [_metadata(), _data(), _metadata()]
    pair = credentials.read_exact(client, 'synthetic-token', 1, 'synthetic-cluster')
    assert pair.access_key_id == 'synthetic-id'
    assert 'synthetic-secret' not in repr(pair)
    assert client._request.call_args_list[1].kwargs['kv2_version'] == 1


@pytest.mark.parametrize(
    'responses',
    [
        [(403, {})],
        [_metadata(2)],
        [_metadata(), _data(2)],
        [_metadata(), _data(destroyed=True)],
        [_metadata(), _data(), _metadata(2)],
        [_metadata(), (404, {})],
    ],
)
def test_denied_missing_stale_destroyed_or_rotated(monkeypatch, responses):
    monkeypatch.setattr(credentials, '_require_current_cluster', Mock())
    client = Mock()
    client._request.side_effect = responses
    with pytest.raises(SecretProviderError):
        credentials.read_exact(client, 'synthetic-token', 1, 'synthetic-cluster')


def test_runtime_does_not_fall_back(monkeypatch, caplog):
    monkeypatch.setattr(credentials, 'credential_source', lambda: 'openbao')
    monkeypatch.setattr(credentials, 'require_archive_independence', Mock())
    monkeypatch.setattr(credentials, '_registered_target', Mock(side_effect=SecretProviderError('synthetic-secret')))
    assert not hasattr(credentials, 'legacy_material')
    with pytest.raises(SecretProviderError, match='unavailable or unqualified') as exc:
        credentials.resolve_runtime_credentials()
    assert isinstance(exc.value, credentials.ReportOpenBaoCredentialError)
    assert 'synthetic-secret' not in str(exc.value)
    assert 'synthetic-secret' not in caplog.text
    assert 'REPORT_OPENBAO_CREDENTIAL=FAIL stage=registered_provider_health' in caplog.text


def test_active_reader_authority_is_bound_to_cluster_profile_and_consumer(monkeypatch):
    app = Flask(__name__)
    settings = {
        'REPORT_OPENBAO_PROVIDER_ID': '12',
        'REPORT_OPENBAO_VERSION': '1',
        'REPORT_OPENBAO_ROLE_ID': 'kaori-report-reader-jwt',
        'REPORT_S3_BUCKET': 'synthetic-reports',
        'REPORT_S3_REGION': 'us-east-1',
        'REPORT_S3_ENDPOINT_URL': 'https://synthetic.internal',
        'REPORT_S3_PREFIX': 'reports',
        'REPORT_S3_FORCE_PATH_STYLE': 'true',
        'ARCHIVE_S3_BUCKET': '',
        'REPORT_S3_CA_MODE': 'system',
    }
    app.config.update(
        settings,
        REPORT_S3_FORCE_PATH_STYLE=True,
        REPORT_STORAGE_BACKEND='s3',
        ARCHIVE_STORAGE_BACKEND='local',
        REPORT_OPENBAO_SECRET_ID_FILE='/run/kaori/report-openbao/secret-id',
    )
    row = Mock(cluster_id='12345678-1234-4234-9234-123456789abc', auth_mount=credentials.REGISTRATION_JWT_MOUNT)
    readers = {'web': 'a' * 64, 'maintenance-worker': 'b' * 64, 'reports-worker': 'c' * 64}
    intent = {
        'schema': 'kaori.report.native-active.v1',
        'cluster_id': row.cluster_id,
        'settings': settings,
        'readers': readers,
        'trust': 'system',
    }
    monkeypatch.setenv('KAORI_REPORT_NATIVE_ACTIVE', 'true')
    monkeypatch.setenv('KAORI_REPORT_NATIVE_CLUSTER_ID', row.cluster_id)
    monkeypatch.setenv('KAORI_REPORT_NATIVE_S3_CA', 'system')
    monkeypatch.setenv('KAORI_REPORT_NATIVE_CONSUMER', 'web')
    monkeypatch.delenv('KAORI_REPORT_NATIVE_CANDIDATE', raising=False)
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    monkeypatch.setattr(credentials, 'read_authority_file', Mock(return_value=json.dumps(intent).encode()))
    with app.app_context():
        assert credentials.active_reader_fingerprint(row) == readers['web']
        monkeypatch.setenv('KAORI_REPORT_NATIVE_CONSUMER', 'reports-worker')
        assert credentials.active_reader_fingerprint(row) == readers['reports-worker']
        monkeypatch.setenv('KAORI_REPORT_NATIVE_CONSUMER', 'beat')
        with pytest.raises(SecretProviderError):
            credentials.active_reader_fingerprint(row)
        monkeypatch.setenv('KAORI_REPORT_NATIVE_CONSUMER', 'web')
        app.config['REPORT_OPENBAO_VERSION'] = '2'
        with pytest.raises(SecretProviderError):
            credentials.active_reader_fingerprint(row)
