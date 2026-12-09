"""Fail closed when fallback HTTP reachability is not positive health evidence."""

from types import SimpleNamespace

import pytest
import requests

from app.integrations.storage.object_storage.providers.minio import runtime
from app.integrations.storage.object_storage.providers.minio.contracts import MinioConnectionError


@pytest.mark.parametrize('status', [301, 302, 400, 401, 403, 404, 429, 500, 503])
def test_unqualified_fallback_head_rejects_non_success_status(monkeypatch, status: int) -> None:
    calls: list[tuple[str, str]] = []

    def respond(method, url, **kwargs):
        calls.append((method, url))
        assert kwargs['allow_redirects'] is False
        return SimpleNamespace(status_code=status)

    monkeypatch.setattr(runtime.requests, 'request', respond)
    with pytest.raises(MinioConnectionError, match=f'HTTP {status}'):
        runtime.probe_runtime_values(endpoint='https://s3.example.invalid', product='s3_compatible')
    assert calls == [('HEAD', 'https://s3.example.invalid/')]


@pytest.mark.parametrize('status', [200, 204])
def test_unqualified_fallback_head_accepts_only_2xx(monkeypatch, status: int) -> None:
    monkeypatch.setattr(runtime.requests, 'request', lambda *_args, **_kwargs: SimpleNamespace(status_code=status))
    result = runtime.probe_runtime_values(endpoint='https://s3.example.invalid', product='s3_compatible')
    assert result.connected is True
    assert result.status_code == status
    assert result.probe == 'endpoint-head'


@pytest.mark.parametrize('status', [200, 204, 401, 503])
def test_minio_uses_strict_liveness_get_status(monkeypatch, status: int) -> None:
    def respond(method, url, **_kwargs):
        assert method == 'GET'
        assert url == 'https://s3.example.invalid/minio/health/live'
        return SimpleNamespace(status_code=status)

    monkeypatch.setattr(runtime.requests, 'request', respond)
    if status == 200:
        assert runtime.probe_runtime_values(endpoint='https://s3.example.invalid', product='minio').connected
    else:
        with pytest.raises(MinioConnectionError, match=f'HTTP {status}'):
            runtime.probe_runtime_values(endpoint='https://s3.example.invalid', product='minio')


def test_fallback_timeout_never_produces_connected_state(monkeypatch) -> None:
    def timeout(*_args, **_kwargs):
        raise requests.exceptions.Timeout('timeout')

    monkeypatch.setattr(runtime.requests, 'request', timeout)
    with pytest.raises(MinioConnectionError, match='could not reach'):
        runtime.probe_runtime_values(endpoint='https://s3.example.invalid', product='s3_compatible')


@pytest.fixture
def public_ca_pem():
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'MinIO test CA')])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
        .decode('ascii')
    )


def test_private_ca_applies_to_runtime_and_invalid_ca_blocks(monkeypatch, public_ca_pem) -> None:
    from pathlib import Path

    paths = []
    monkeypatch.setenv('INTEGRATION_MINIO_CA_BUNDLE', '/obsolete/ca.pem')

    def respond(*_args, **kwargs):
        verify = kwargs['verify']
        if isinstance(verify, str):
            assert Path(verify).read_text(encoding='ascii') == public_ca_pem
        paths.append(verify)
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(runtime.requests, 'request', respond)
    assert runtime.probe_runtime_values(
        endpoint='https://minio.example.invalid',
        product='minio',
        tls_ca_pem=public_ca_pem,
    ).connected
    assert isinstance(paths[0], str) and not Path(paths[0]).exists()
    assert runtime.probe_runtime_values(endpoint='https://minio.example.invalid', product='minio').connected
    assert paths[1] is True
    with pytest.raises(MinioConnectionError, match='public CA'):
        runtime.probe_runtime_values(
            endpoint='https://minio.example.invalid',
            product='minio',
            tls_ca_pem='invalid',
        )
    assert len(paths) == 2


def test_private_ca_wires_s3_and_admin_transport(monkeypatch, public_ca_pem) -> None:
    from pathlib import Path

    from app.integrations.storage.object_storage.providers.minio import admin, client
    from app.integrations.storage.object_storage.providers.minio.transport import minio_tls_verify

    endpoint = 'https://minio.example.invalid'
    paths = []

    def list_buckets(**kwargs):
        path = kwargs['verify_ssl']
        assert Path(path).read_text(encoding='ascii') == public_ca_pem
        paths.append(path)
        return {'Buckets': [], 'ResponseMetadata': {'HTTPHeaders': {'server': 'MinIO'}}}, 1

    monkeypatch.setattr(client, 'list_s3_buckets', list_buckets)
    result = client.test_connection_values(
        endpoint=endpoint,
        access_key='fixture',
        secret_key='fixture',
        tls_ca_pem=public_ca_pem,
    )
    assert result.connected
    assert not Path(paths[0]).exists()

    response = requests.Response()
    response.status_code = 200

    def request_get(*_args, **kwargs):
        assert Path(kwargs['verify']).read_text(encoding='ascii') == public_ca_pem
        assert kwargs['allow_redirects'] is False
        return response

    with minio_tls_verify(endpoint, True, public_ca_pem) as verify:
        assert admin._signed_admin_get(
            request_get=request_get,
            url=endpoint + '/minio/admin/v3/get-bucket-quota',
            params={},
            access_key='fixture',
            secret_key='fixture',
            region='us-east-1',
            timeout=5,
            verify_ssl=verify,
        ) == (response, None)
    with pytest.raises(MinioConnectionError, match='verified HTTPS'):
        with minio_tls_verify(endpoint, False, public_ca_pem):
            pytest.fail('Custom CA must not disable verification')


def test_custom_ca_scope_preserves_provider_transport_errors(public_ca_pem) -> None:
    from app.integrations.storage.object_storage.providers.minio.transport import minio_tls_verify

    with pytest.raises(requests.exceptions.SSLError, match='fixture TLS rejection'):
        with minio_tls_verify('https://minio.example.invalid', True, public_ca_pem):
            raise requests.exceptions.SSLError('fixture TLS rejection')
