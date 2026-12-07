"""Transport scope tests, including actual Botocore before-send event routing."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock

import boto3
import pytest
from botocore.config import Config

from app.artifact_storage.transport_policy import ExactS3Origin, https_origin


@pytest.mark.parametrize(
    'url',
    [
        'http://objects.example.invalid/a',
        'https://evil.example.invalid/a',
        'https://objects.example.invalid:8443/a',
        'https://objects.example.invalid.evil/a',
        'https://user@objects.example.invalid/a',
        'https://objects.example.invalid./a',
        'https://127.0.0.1/a',
        'https://169.254.169.254/a',
        'https://2130706433/a',
    ],
)
def test_path_scope_denies_other_origin(url):
    guard = ExactS3Origin('https://objects.example.invalid', 'report-bucket', path_style=True)
    with pytest.raises(ValueError):
        guard.before_send(SimpleNamespace(url=url))


def test_exact_virtual_host_only():
    guard = ExactS3Origin('https://objects.example.invalid:9443', 'report-bucket', path_style=False)
    for url in ('https://objects.example.invalid:9443/key', 'https://report-bucket.objects.example.invalid:9443/key'):
        guard.before_send(SimpleNamespace(url=url))
    with pytest.raises(ValueError):
        guard.before_send(SimpleNamespace(url='https://archive-bucket.objects.example.invalid:9443/key'))


def test_private_ip_is_not_implicitly_rejected():
    assert https_origin('https://10.1.2.3:9000', endpoint=True) == ('10.1.2.3', 9000)


@pytest.mark.parametrize(
    'url',
    [
        'https://localhost',
        'https://bad_name.example.invalid',
        'https://0x7f000001',
        'https://[::ffff:127.0.0.1]',
        'https://[::]',
        'https://224.0.0.1',
        'https://objects.example.invalid:0',
        'https://objects.example.invalid?query=1',
    ],
)
def test_endpoint_qualification_rejects_unsafe_or_noncanonical_origin(url):
    with pytest.raises(ValueError):
        https_origin(url, endpoint=True)


def test_real_sdk_event_blocks_before_http_send(monkeypatch):
    guard = ExactS3Origin('https://approved.example.invalid', 'report-bucket', path_style=True)
    client = boto3.client(
        's3',
        endpoint_url='https://unapproved.example.invalid',
        region_name='us-east-1',
        aws_access_key_id='synthetic',
        aws_secret_access_key='synthetic',
        config=Config(proxies={}, retries={'total_max_attempts': 1}, s3={'addressing_style': 'path'}),
    )
    client.meta.events.register_first('before-send.s3.*', guard.before_send)

    def denied(*args, **kwargs):
        pytest.fail('Request reached network transport')

    monkeypatch.setattr(client._endpoint.http_session, 'send', denied)
    try:
        with pytest.raises(ValueError, match='approved HTTPS origin'):
            client.head_bucket(Bucket='report-bucket')
    finally:
        client.close()


@pytest.mark.parametrize('failure', [RuntimeError('hook could not be installed'), CancelledError('interrupted')])
def test_failed_strict_s3_guard_registration_closes_unusable_client(monkeypatch, tmp_path, failure):
    from app.artifact_storage.s3 import S3ArtifactStorage, S3TransportOptions

    client = Mock()
    client.meta.events.register_first.side_effect = failure
    create_client = Mock(return_value=client)
    monkeypatch.setattr('boto3.client', create_client)

    with pytest.raises(type(failure)) as raised:
        S3ArtifactStorage(
            bucket='report-fixture',
            cache_dir=tmp_path,
            endpoint_url='https://storage.example.invalid',
            access_key_id='test-only',
            secret_access_key='test-only',
            transport=S3TransportOptions(strict_profile=True, explicit_tls_trust=True),
        )

    assert raised.value is failure
    create_client.assert_called_once()
    assert [call[0] for call in client.method_calls] == ['meta.events.register_first', 'close']
