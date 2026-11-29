"""Synthetic regression for exact versions and source isolation."""

from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import SCHEMA
from app.reports.storage import openbao_credentials as credentials


def _metadata(version=1):
    return 200, {'data': {'current_version': version, 'versions': {'1': {'destroyed': False, 'deletion_time': ''}}}}


def _data(version=1, destroyed=False):
    return 200, {'data': {'metadata': {'version': version, 'destroyed': destroyed, 'deletion_time': ''},
                          'data': {'schema': SCHEMA, 'access_key_id': 'synthetic-id', 'secret_access_key': 'synthetic-secret'}}}


def test_exact_current_pair(monkeypatch):
    monkeypatch.setattr(credentials, '_require_current_cluster', Mock())
    client = Mock()
    client._request.side_effect = [_metadata(), _data(), _metadata()]
    pair = credentials.read_exact(client, 'synthetic-token', 1, 'synthetic-cluster')
    assert pair.access_key_id == 'synthetic-id'
    assert 'synthetic-secret' not in repr(pair)
    assert client._request.call_args_list[1].kwargs['kv2_version'] == 1


@pytest.mark.parametrize('responses', [
    [(403, {})],
    [_metadata(2)],
    [_metadata(), _data(2)],
    [_metadata(), _data(destroyed=True)],
    [_metadata(), _data(), _metadata(2)],
    [_metadata(), (404, {})],
])
def test_denied_missing_stale_destroyed_or_rotated(monkeypatch, responses):
    monkeypatch.setattr(credentials, '_require_current_cluster', Mock())
    client = Mock()
    client._request.side_effect = responses
    with pytest.raises(SecretProviderError):
        credentials.read_exact(client, 'synthetic-token', 1, 'synthetic-cluster')


def test_runtime_does_not_fall_back(monkeypatch):
    monkeypatch.setattr(credentials, 'credential_source', lambda: 'openbao')
    monkeypatch.setattr(credentials, 'require_archive_independence', Mock())
    monkeypatch.setattr(credentials, '_registered_target', Mock(side_effect=SecretProviderError('synthetic-secret')))
    monkeypatch.setattr(credentials, 'legacy_material', Mock(side_effect=AssertionError('ENV fallback')))
    with pytest.raises(SecretProviderError, match='unavailable or unqualified') as exc:
        credentials.resolve_runtime_credentials()
    assert 'synthetic-secret' not in str(exc.value)
