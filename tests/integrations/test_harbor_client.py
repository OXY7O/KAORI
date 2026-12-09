from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import requests

from app.integrations.registry.providers.harbor.client import HarborClient, _direct_get
from app.integrations.registry.providers.harbor.contracts import HarborConnectionSpec, HarborRetryPolicy
from app.integrations.registry.providers.harbor.exceptions import HarborAuthError, HarborConnectionError


@pytest.fixture(autouse=True)
def _approve_harbor_test_origin():
    from datetime import UTC, datetime

    from flask import Flask

    from app.extensions.db import db
    from app.models.integration import IntegrationOriginApproval

    app = Flask(__name__)
    app.config.update(
        SQLALCHEMY_DATABASE_URI='sqlite+pysqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        TESTING=True,
    )
    db.init_app(app)

    with app.app_context():
        IntegrationOriginApproval.__table__.create(bind=db.engine)

        db.session.add(
            IntegrationOriginApproval(
                provider_key='harbor',
                origin='https://harbor.example.test',
                approved=True,
                revision=7,
                actor_id=1,
                evidence_reference='TEST-ORIGIN-APPROVAL',
                updated_at=datetime.now(UTC),
            )
        )
        db.session.commit()

        yield

        db.session.remove()
        db.engine.dispose()


@dataclass
class _Response:
    status_code: int
    payload: Any

    def json(self) -> Any:
        return self.payload


def test_harbor_client_discovers_identity_and_read_capabilities(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, Any] | None]] = []

    def fake_get(url, *, params=None, auth=None, timeout=None, verify=None, headers=None):
        calls.append((url, params))
        if url.endswith('/api/v2.0/systeminfo'):
            return _Response(
                200,
                {
                    'harbor_version': 'v2.15.2-abc123',
                    'registry_url': 'registry.example.test',
                    'external_url': 'https://harbor.example.test',
                },
            )
        if url.endswith('/api/v2.0/health'):
            return _Response(200, {'status': 'healthy', 'components': []})
        if url.endswith('/api/v2.0/projects'):
            return _Response(200, [{'name': 'library'}])
        if url.endswith('/api/v2.0/projects/library/repositories'):
            return _Response(200, [])
        raise AssertionError(url)

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client._direct_get', fake_get)

    client = HarborClient(
        spec=HarborConnectionSpec(
            endpoint='https://harbor.example.test/',
            username='robot$kaori',
            password='super-secret-value',
            timeout=5,
            verify_ssl=True,
        ),
    )

    connection = client.test_connection()
    health = client.get_health()
    projects = client.list_projects()
    repositories = client.list_repositories(project_name_or_id='library')

    assert connection['version'] == 'v2.15.2-abc123'
    assert connection['registry_url'] == 'registry.example.test'
    assert health['status'] == 'healthy'
    assert projects == [{'name': 'library'}]
    assert repositories == []
    assert {url.rsplit('/', 1)[-1] for url, _ in calls} >= {
        'systeminfo',
        'health',
        'projects',
        'repositories',
    }


def test_harbor_client_rejects_auth_without_leaking_secret(monkeypatch) -> None:
    secret = 'never-retain-this-secret'
    calls = 0

    def fake_get(url, **kwargs):
        nonlocal calls
        calls += 1
        return _Response(401, {'errors': [{'code': 'UNAUTHORIZED'}]})

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client._direct_get', fake_get)

    client = HarborClient(
        spec=HarborConnectionSpec(
            endpoint='https://harbor.example.test',
            username='robot$kaori',
            password=secret,
        ),
        retry_policy=HarborRetryPolicy(transport_retries=2),
    )

    with pytest.raises(HarborAuthError) as exc_info:
        client.list_projects()

    assert secret not in str(exc_info.value)
    assert exc_info.value.status == 401
    assert calls == 1


def test_harbor_client_uses_get_only_for_foundation_probes(monkeypatch) -> None:
    methods: list[str] = []

    def fake_get(url, **kwargs):
        methods.append('GET')
        if url.endswith('/systeminfo'):
            return _Response(200, {'harbor_version': 'v2.15.2'})
        return _Response(200, [])

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client._direct_get', fake_get)

    client = HarborClient(spec=HarborConnectionSpec(endpoint='https://harbor.example.test'))
    client.test_connection()
    client.list_projects()
    client.list_repositories(project_name_or_id='library')

    assert methods == ['GET', 'GET', 'GET']


def test_harbor_client_retries_transient_transport_failure_with_bounded_backoff(monkeypatch) -> None:
    calls = 0
    delays: list[float] = []

    def fake_get(url, **kwargs):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise requests.Timeout('temporary provider timeout')
        return _Response(200, {'status': 'healthy'})

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client._direct_get', fake_get)
    monkeypatch.setattr('app.integrations.registry.providers.harbor.client.sleep', delays.append)

    client = HarborClient(
        spec=HarborConnectionSpec(endpoint='https://harbor.example.test'),
        retry_policy=HarborRetryPolicy(transport_retries=2, backoff_seconds=0.1),
    )

    assert client.get_health()['status'] == 'healthy'
    assert calls == 3
    assert delays == [0.1, 0.2]


def test_harbor_client_normalizes_transport_failure_without_exposing_raw_exception(monkeypatch) -> None:
    secret = 'do-not-reflect-this-secret'

    def fake_get(url, **kwargs):
        raise requests.ConnectionError(f'connection failed while handling {secret}')

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client._direct_get', fake_get)

    client = HarborClient(
        spec=HarborConnectionSpec(
            endpoint='https://harbor.example.test',
            username='robot$kaori',
            password=secret,
        ),
    )

    with pytest.raises(HarborConnectionError) as exc_info:
        client.test_connection()

    assert str(exc_info.value) == 'Harbor API request failed before a response was received.'
    assert secret not in str(exc_info.value)


def test_harbor_pagination_stops_on_identical_repeated_full_page() -> None:
    page = [{'name': f'project-{index}'} for index in range(100)]

    with pytest.raises(Exception) as exc_info:
        HarborClient._paged(lambda _page, _size: page, page_size=100)

    assert 'repeated an identical full page' in str(exc_info.value)


@pytest.mark.parametrize(
    'endpoint',
    [
        'http://harbor.example.test',
        'https://user:password@harbor.example.test',
        'https://harbor.example.test/api/v2.0',
        'https://harbor.example.test?x=y',
        'https://127.0.0.1',
    ],
)
def test_harbor_rejects_insecure_or_unapproved_endpoints(endpoint: str) -> None:
    with pytest.raises(ValueError):
        HarborClient(spec=HarborConnectionSpec(endpoint=endpoint, username='robot', password='secret'))


def test_harbor_rejects_tls_bypass() -> None:
    with pytest.raises(ValueError, match='TLS'):
        HarborClient(spec=HarborConnectionSpec(endpoint='https://harbor.example.test', verify_ssl=False))


def test_harbor_rejects_redirect_response(monkeypatch) -> None:
    def redirect(_url, **_kwargs):
        return _Response(302, None)

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client._direct_get', redirect)
    from app.integrations.registry.providers.harbor.exceptions import HarborResponseError

    with pytest.raises(HarborResponseError, match='redirect'):
        HarborClient(spec=HarborConnectionSpec(endpoint='https://harbor.example.test')).get_health()


def test_harbor_transport_does_not_inherit_proxy_or_follow_redirect(monkeypatch) -> None:
    observed: list[bool] = []

    class _Session:
        trust_env = True

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def get(self, _url, *, allow_redirects, **_kwargs):
            observed.append(self.trust_env)
            assert allow_redirects is False
            return _Response(200, {'ok': True})

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client.requests.Session', _Session)
    result = _direct_get('https://harbor.example.test/api/v2.0/health', timeout=5, verify=True)
    assert result.status_code == 200
    assert observed == [False]


def test_harbor_client_uses_only_instance_ca(monkeypatch) -> None:
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Harbor test CA')])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM).decode('ascii')
    monkeypatch.setenv('INTEGRATION_HARBOR_CA_BUNDLE', '/untrusted/obsolete.pem')
    captures = []

    def fake_get(_url, **kwargs):
        verify = kwargs['verify']
        if isinstance(verify, str):
            assert Path(verify).read_text(encoding='ascii') == pem
        captures.append(verify)
        return _Response(200, {'status': 'healthy'})

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client._direct_get', fake_get)
    HarborClient(spec=HarborConnectionSpec(endpoint='https://harbor.example.test', tls_ca_pem=pem)).get_health()
    HarborClient(spec=HarborConnectionSpec(endpoint='https://harbor.example.test')).get_health()
    assert isinstance(captures[0], str)
    assert not Path(captures[0]).exists()
    assert captures[1] is True


def test_harbor_client_rejects_invalid_instance_ca_before_io(monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail('invalid CA must not reach transport')

    monkeypatch.setattr('app.integrations.registry.providers.harbor.client._direct_get', forbidden)
    with pytest.raises(ValueError, match='PEM'):
        HarborClient(spec=HarborConnectionSpec(endpoint='https://harbor.example.test', tls_ca_pem='not a certificate'))


def test_harbor_rejects_unapproved_https_origin(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Unapproved origin must not reach HTTP transport')

    monkeypatch.setattr(
        'app.integrations.registry.providers.harbor.client._direct_get',
        forbidden,
    )
    monkeypatch.setenv(
        'INTEGRATION_HARBOR_ALLOWED_ORIGINS',
        'https://unapproved.example.test',
    )

    with pytest.raises(ValueError, match='Independent integration origin approval'):
        HarborClient(spec=HarborConnectionSpec(endpoint='https://unapproved.example.test'))


def test_harbor_rejects_revoked_committed_origin(monkeypatch):
    from app.extensions.db import db
    from app.models.integration import IntegrationOriginApproval

    approval = IntegrationOriginApproval.query.filter_by(
        provider_key='harbor',
        origin='https://harbor.example.test',
    ).one()

    approval.approved = False
    approval.revision += 1
    db.session.commit()

    def forbidden(*args, **kwargs):
        pytest.fail('Revoked origin must not reach HTTP transport')

    monkeypatch.setattr(
        'app.integrations.registry.providers.harbor.client._direct_get',
        forbidden,
    )

    with pytest.raises(ValueError, match='Independent integration origin approval'):
        HarborClient(spec=HarborConnectionSpec(endpoint='https://harbor.example.test'))


def test_harbor_connection_spec_repr_omits_credentials() -> None:
    spec = HarborConnectionSpec(
        endpoint='https://harbor.example.test', username='synthetic-user', password='synthetic-password'
    )
    assert 'synthetic-user' not in repr(spec)
    assert 'synthetic-password' not in repr(spec)
