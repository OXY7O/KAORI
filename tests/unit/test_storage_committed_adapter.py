"""Exact committed adapter tests; no provider or production mutation."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import committed_adapter as adapter
from app.artifact_storage import database_cutover as cutover
from app.artifact_storage.s3 import S3ArtifactStorage, S3TransportOptions


@pytest.mark.parametrize('key', ['outside/key', 'reports/../key', 'reports//key', '/reports/key', 'reports/./key'])
def test_scoped_read_key_rejected(key):
    with pytest.raises(ValueError):
        adapter.require_scoped_key(key, 'reports')


def test_scope_accepts_exact_prefix():
    assert adapter.require_scoped_key('reports/one.pdf', 'reports') == 'reports/one.pdf'


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_adapter_owns_exact_generation_and_closes_client(monkeypatch, tmp_path, domain):
    revision = 'a' * 32
    row = SimpleNamespace(
        revision=revision,
        bucket=domain + '-bucket',
        region='us-east-1',
        endpoint_url='https://objects.example.invalid',
        prefix=domain,
        force_path_style=False,
    )
    load = Mock(return_value=row)
    monkeypatch.setattr(adapter, 'require_custodied_generation', load)
    monkeypatch.setattr(adapter, '_qualified_pair', lambda *_: ('synthetic-access', 'synthetic-secret'))

    def ca(_domain, _row, directory):
        path = directory / 'storage-ca.pem'
        path.write_bytes(b'synthetic')
        return str(path)

    monkeypatch.setattr(adapter, 'materialize_custodied_ca', ca)
    storage = Mock()
    factory = Mock(return_value=storage)
    monkeypatch.setattr(adapter, 'CommittedS3Storage', factory)
    with adapter.open_committed_s3(domain, revision, cache_root=tmp_path) as result:
        assert result is storage
        kwargs = factory.call_args.kwargs
        assert kwargs['cache_dir'] == tmp_path / domain / revision
        transport = kwargs['transport']
        assert transport.strict_profile and transport.explicit_tls_trust
        assert kwargs['writable'] is False
        assert kwargs['access_key_id'] == 'synthetic-access'
        ca_path = Path(transport.ca_bundle)
        assert ca_path.exists()
    assert not ca_path.exists()
    storage.client.close.assert_called_once()
    load.assert_called_once_with(domain, revision, secrets=True)


def test_client_cleanup_on_operation_failure(monkeypatch, tmp_path):
    row = SimpleNamespace(
        bucket='bucket',
        region='us-east-1',
        endpoint_url='https://s3.example.invalid',
        prefix='reports',
        force_path_style=True,
    )
    monkeypatch.setattr(adapter, 'require_custodied_generation', lambda *a, **k: row)
    monkeypatch.setattr(adapter, '_qualified_pair', lambda *_: ('access', 'secret'))
    monkeypatch.setattr(adapter, 'materialize_custodied_ca', lambda *_: None)
    storage = Mock()
    monkeypatch.setattr(adapter, 'CommittedS3Storage', Mock(return_value=storage))
    with pytest.raises(RuntimeError, match='operation failed'):
        with adapter.open_committed_s3('report', 'a' * 32, cache_root=tmp_path):
            raise RuntimeError('operation failed')
    storage.client.close.assert_called_once()


def test_missing_custodied_ca_cannot_use_legacy_trust(monkeypatch):
    from flask import Flask

    app = Flask(__name__)
    row = SimpleNamespace(
        revision='a' * 32,
        endpoint_url='https://objects.example.invalid',
        bucket='report-bucket',
        region='us-east-1',
        prefix='reports',
        force_path_style=True,
        approved_ca_bundle=None,
    )
    row.approved_target_digest = row.verified_target_digest = cutover._profile_digest('report', row, 'old-custom-ca')
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    legacy = Mock(side_effect=AssertionError('legacy CA must not be read'))
    monkeypatch.setattr(cutover, '_read_legacy_ca', legacy)
    monkeypatch.setattr(cutover, '_require_independent_committed_target', Mock())
    with app.app_context(), pytest.raises(ValueError, match='custody'):
        cutover.custodied_generation_digest('report', row)
    legacy.assert_not_called()


def test_strict_transport_denies_ambient_credentials(monkeypatch, tmp_path):
    import boto3

    client = Mock()
    monkeypatch.setattr(boto3, 'client', client)
    with pytest.raises(ValueError, match='explicit credentials'):
        S3ArtifactStorage(
            bucket='report-bucket',
            cache_dir=tmp_path,
            endpoint_url='https://objects.example.invalid',
            transport=S3TransportOptions(
                explicit_tls_trust=True,
                strict_profile=True,
            ),
        )
    client.assert_not_called()


def test_strict_transport_sets_virtual_addressing_and_tls(monkeypatch, tmp_path):
    import boto3

    client = Mock()
    monkeypatch.setattr(boto3, 'client', client)
    S3ArtifactStorage(
        bucket='report-bucket',
        cache_dir=tmp_path,
        endpoint_url='https://objects.example.invalid',
        access_key_id='access',
        secret_access_key='secret',
        transport=S3TransportOptions(
            explicit_tls_trust=True,
            strict_profile=True,
        ),
    )
    kwargs = client.call_args.kwargs
    assert kwargs['verify'] is True
    assert kwargs['config'].s3['addressing_style'] == 'virtual'
    assert kwargs['config'].proxies == {}
    assert kwargs['config'].ignore_configured_endpoint_urls is True



def test_strict_transport_preserves_custom_ca_and_closes_on_guard_registration_failure(monkeypatch, tmp_path):
    import boto3

    client = Mock()
    client.meta.events.register_first.side_effect = RuntimeError('registration failed')
    factory = Mock(return_value=client)
    monkeypatch.setattr(boto3, 'client', factory)
    ca_bundle = str(tmp_path / 'storage-ca.pem')
    with pytest.raises(RuntimeError, match='registration failed'):
        S3ArtifactStorage(
            bucket='report-bucket',
            cache_dir=tmp_path,
            endpoint_url='https://objects.example.invalid',
            access_key_id='access',
            secret_access_key='secret',
            force_path_style=True,
            transport=S3TransportOptions(
                ca_bundle=ca_bundle,
                explicit_tls_trust=True,
                strict_profile=True,
            ),
        )
    kwargs = factory.call_args.kwargs
    assert kwargs['verify'] == ca_bundle
    assert kwargs['config'].s3['addressing_style'] == 'path'
    client.meta.events.register_first.assert_called_once()
    client.close.assert_called_once()


@pytest.mark.parametrize('operation', ['exists', 'stat', 'build_download_path', 'delete'])
def test_committed_object_scope_denies_transport(monkeypatch, tmp_path, operation):
    import boto3

    client = Mock()
    monkeypatch.setattr(boto3, 'client', Mock(return_value=client))
    storage = adapter.CommittedS3Storage(
        domain='report',
        writable=True,
        bucket='report-bucket',
        cache_dir=tmp_path,
        endpoint_url='https://objects.example.invalid',
        prefix='reports',
        access_key_id='access',
        secret_access_key='secret',
        transport=S3TransportOptions(
            explicit_tls_trust=True,
            strict_profile=True,
        ),
    )
    with pytest.raises(ValueError):
        getattr(storage, operation)('outside/key')
    assert [call[0] for call in client.mock_calls] == ['meta.events.register_first']


def test_read_only_adapter_denies_provider_mutation(monkeypatch, tmp_path):
    import boto3

    client = Mock()
    monkeypatch.setattr(boto3, 'client', Mock(return_value=client))
    storage = adapter.CommittedS3Storage(
        domain='archive',
        bucket='archive-bucket',
        cache_dir=tmp_path,
        endpoint_url='https://objects.example.invalid',
        prefix='archives',
        access_key_id='access',
        secret_access_key='secret',
        transport=S3TransportOptions(
            explicit_tls_trust=True,
            strict_profile=True,
        ),
    )
    with pytest.raises(RuntimeError, match='read-only'):
        storage.save_file(tmp_path / 'source', 'archives/key')
    with pytest.raises(RuntimeError, match='read-only'):
        storage.delete('archives/key')
    assert [call[0] for call in client.mock_calls] == ['meta.events.register_first']


def test_custodied_generation_does_not_read_own_legacy_destination(monkeypatch):
    from flask import Flask

    app = Flask(__name__)
    row = SimpleNamespace(
        revision='a' * 32,
        endpoint_url='https://objects.example.invalid',
        bucket='report-bucket',
        region='us-east-1',
        prefix='reports',
        force_path_style=True,
        approved_ca_bundle=None,
    )
    row.approved_target_digest = row.verified_target_digest = cutover._profile_digest('report', row, 'system')
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    monkeypatch.setenv('REPORT_S3_ENDPOINT_URL', 'https://legacy.example.invalid')
    monkeypatch.setenv('REPORT_S3_CA_BUNDLE', '/unavailable/legacy-ca.pem')
    monkeypatch.setattr(cutover, '_require_independent_committed_target', Mock())
    with app.app_context():
        assert cutover.custodied_generation_digest('report', row) == row.approved_target_digest
