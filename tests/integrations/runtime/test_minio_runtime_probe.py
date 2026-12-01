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


def test_private_ca_applies_to_runtime_and_invalid_ca_blocks(monkeypatch, tmp_path) -> None:
    import ssl
    from pathlib import Path

    ca = ssl.get_default_verify_paths().cafile
    if ca is None:
        pytest.fail('Test environment requires its default CA bundle')
    path = str(Path(ca).resolve())
    monkeypatch.setenv('INTEGRATION_MINIO_CA_BUNDLE', path)

    def respond(*_args, **kwargs):
        assert kwargs['verify'] == path
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(runtime.requests, 'request', respond)
    assert runtime.probe_runtime_values(endpoint='https://minio.example.invalid', product='minio').connected
    monkeypatch.setenv('INTEGRATION_MINIO_CA_BUNDLE', str(tmp_path / 'missing.pem'))
    with pytest.raises(MinioConnectionError, match='CA bundle'):
        runtime.probe_runtime_values(endpoint='https://minio.example.invalid', product='minio')
