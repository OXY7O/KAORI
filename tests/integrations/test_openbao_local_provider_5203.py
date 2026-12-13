"""Local OpenBao registry and runtime boundaries (#5203)."""

from dataclasses import replace

import pytest
from flask import Flask

from app.integrations.secrets_management.secrets_pki.providers.openbao import service
from app.integrations.secrets_management.secrets_pki.providers.openbao.adapter import runtime_adapter
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance

_VALUES = service.OpenBaoConnectionInput(
    'Fixture Bao',
    'external',
    'https://bao.example.invalid:8200',
    '4f6db34e-2042-4f0c-a385-a0d39582acb8',
    'approle',
    'fixture-role',
    'fixture-secret',
)


@pytest.fixture
def local_context(monkeypatch):
    from datetime import UTC, datetime

    from app.extensions.db import db
    from app.models.integration import IntegrationOriginApproval

    app = Flask(__name__)
    app.config.update(
        APP_ENV='development',
        TESTING=True,
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
    )

    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('INTEGRATION_OPENBAO_ALLOWED_ORIGINS', _VALUES.endpoint)
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/fixture/ca.pem')

    db.init_app(app)

    with app.app_context():
        table = db.metadata.tables['integration_origin_approvals']
        table.create(db.engine)
        db.session.add(
            IntegrationOriginApproval(
                provider_key='openbao',
                origin=_VALUES.endpoint,
                approved=True,
                revision=1,
                actor_id=1,
                evidence_reference='synthetic-test-origin-approval',
                updated_at=datetime.now(UTC),
            )
        )
        db.session.commit()

        try:
            yield app
        finally:
            db.session.remove()
            table.drop(db.engine)


def test_local_provider_rejects_non_development_config(local_context):
    local_context.config['APP_ENV'] = 'production'
    assert not service.local_provider_enabled()
    with pytest.raises(ValueError):
        service._require_connection(_VALUES)


@pytest.mark.parametrize(
    'values',
    [
        replace(_VALUES, ownership='internal'),
        replace(_VALUES, endpoint='https://secret-store:8200'),
        replace(_VALUES, cluster_id='not-a-cluster'),
        replace(_VALUES, auth_mount='approle/'),
    ],
)
def test_local_provider_rejects_invalid_target(local_context, values):
    with pytest.raises(ValueError):
        service._require_connection(values)


def test_separate_openbao_transport_and_token_never_returned(local_context, monkeypatch):
    calls = []

    class Client:
        def __init__(self, **kwargs):
            assert kwargs['endpoint'] == _VALUES.endpoint
            assert kwargs['secret_id'] == _VALUES.secret_id

        def login(self):
            calls.append('login')
            return 'fixture-token'

    monkeypatch.setattr(service, '_require_connection', lambda values: None)
    monkeypatch.setattr(service, 'ExternalOpenBaoClient', Client)
    monkeypatch.setattr(service, '_require_current_cluster', lambda client, **kw: calls.append('cluster'))
    monkeypatch.setattr(service, '_verify_inspection_authority', lambda client, token, **kw: calls.append('lookup'))
    assert service.verify_connection(_VALUES) is None
    assert calls == ['cluster', 'login', 'lookup', 'cluster']
    assert _VALUES.secret_id not in repr(_VALUES)


def test_openbao_runtime_cannot_build_generic_client(local_context):
    row = OpenBaoInstance()
    row.id = 7
    with pytest.raises(ValueError):
        runtime_adapter.execute('client.build', row)


def test_openbao_runtime_uses_provider_qualified_history_identity(local_context):
    identity = IntegrationInstance()
    identity.name = 'Fixture Bao'
    identity.provider_key = 'openbao'
    identity.adapter_key = 'openbao_http_v1'
    identity.integration_type = 'secrets_pki'
    identity.enabled = True
    identity.lifecycle_status = 'active'
    identity.health_status = 'connected'
    identity.readiness_status = 'degraded'
    row = OpenBaoInstance()
    row.id = 7
    row.ownership = 'external'
    row.integration_instance = identity
    state = runtime_adapter.get_state(row)
    assert state.provider_key == 'openbao'
    assert state.instance_id == 'openbao:7'
    assert state.readiness != 'ready'


def test_external_registration_does_not_require_bundled_ca(local_context, monkeypatch):
    monkeypatch.delenv('INTEGRATION_OPENBAO_CA_BUNDLE', raising=False)
    service._require_connection(_VALUES)


def test_internal_registration_rejects_ui_ca(local_context):
    values = replace(_VALUES, ownership='internal', endpoint='https://secret-store:8200', tls_ca_pem='public-ca')
    with pytest.raises(ValueError, match='installer-owned'):
        service._require_connection(values)


def test_external_health_rejects_bundled_origin_even_when_allowlisted(local_context, monkeypatch):
    endpoint = 'https://secret-store:8200'
    monkeypatch.setenv('INTEGRATION_OPENBAO_ALLOWED_ORIGINS', endpoint)
    row = OpenBaoInstance()
    row.ownership = 'external'
    row.endpoint = endpoint

    def denied(*args, **kwargs):
        pytest.fail('External ownership must not reach the bundled transport.')

    monkeypatch.setattr(service, 'KV2HTTPTransport', denied)
    with pytest.raises(ValueError, match='bundled endpoint'):
        service.verify_health(row)


def test_external_registration_rejects_internal_jwt_mount(local_context):
    values = replace(_VALUES, auth_mount=service.REGISTRATION_JWT_MOUNT, role_id=service.REGISTRATION_JWT_ROLE)
    with pytest.raises(ValueError, match='Legacy internal registration JWT mount is retired'):
        service._require_connection(values)


@pytest.mark.parametrize('mount', ['approle', service.REGISTRATION_JWT_MOUNT])
def test_internal_direct_authentication_is_retired(local_context, monkeypatch, mount):
    values = replace(_VALUES, ownership='internal', auth_mount=mount)

    def transport(**kwargs):
        return pytest.fail('Retired internal authentication reached transport.')

    monkeypatch.setattr(service, 'KV2HTTPTransport', transport)
    monkeypatch.setattr(service, 'OpenBaoClient', transport)
    with pytest.raises(ValueError, match='direct authentication is retired'):
        service.authenticate_connection(values)
    with pytest.raises(ValueError, match='installer authority'):
        service.register_connection(values, actor_id=None)



def _registered_native_row():
    identity = IntegrationInstance(
        integration_type='secrets_pki',
        provider_key='openbao',
        adapter_key='openbao_http_v1',
        name='KAORI Internal Secret Store',
        enabled=True,
        lifecycle_status='active',
        health_status='disconnected',
        readiness_status='blocked',
        metadata_json={'ownership': 'internal', 'auth_type': 'native_proxy'},
    )
    return OpenBaoInstance(
        integration_instance=identity,
        ownership='internal',
        internal_slot='bundled',
        endpoint='https://secret-store:8200',
        cluster_id=_VALUES.cluster_id,
        auth_mount=service.REGISTRATION_AUTH_MOUNT,
        role_id=service.REGISTRATION_ROLE,
        secret_id='',
    )


@pytest.mark.parametrize('operation', ['runtime.validate', 'runtime.health'])
def test_native_runtime_recovers_degraded_without_direct_auth(local_context, monkeypatch, operation):
    from app.extensions.db import db

    row = _registered_native_row()
    calls = []
    monkeypatch.setattr(service, 'verify_health', lambda candidate: calls.append(candidate))
    monkeypatch.setattr(service, 'authenticate_connection', lambda values: pytest.fail('Direct authentication'))
    monkeypatch.setattr(db.session, 'commit', lambda: None)

    result = runtime_adapter.execute(operation, row)

    assert calls == [row]
    assert result == {'connected': True, 'readiness_status': 'degraded'}
    assert row.integration_instance.last_error is None


@pytest.mark.parametrize(
    ('attribute', 'value'),
    [('auth_mount', 'approle'), ('role_id', 'other'), ('internal_slot', None), ('secret_id', 'legacy')],
)
def test_native_runtime_rejects_non_native_identity(local_context, monkeypatch, attribute, value):
    row = _registered_native_row()
    setattr(row, attribute, value)
    monkeypatch.setattr(service, 'verify_health', lambda candidate: pytest.fail('Unqualified identity reached health'))

    with pytest.raises(ValueError, match='native registration identity'):
        service.verify_registered_native_health(row)


@pytest.mark.parametrize('operation', ['runtime.validate', 'runtime.health'])
def test_native_runtime_health_failure_remains_blocked(local_context, monkeypatch, operation):
    from app.extensions.db import db

    row = _registered_native_row()

    def unavailable(candidate):
        raise ValueError('Unavailable health')

    monkeypatch.setattr(service, 'verify_health', unavailable)
    monkeypatch.setattr(db.session, 'commit', lambda: None)
    result = runtime_adapter.execute(operation, row)
    assert result == {'connected': False, 'readiness_status': 'blocked'}


def test_external_runtime_validation_retains_authenticated_check(local_context, monkeypatch):
    from app.extensions.db import db
    from app.integrations.secrets_management.secrets_pki.providers.openbao import adapter

    row = _registered_native_row()
    row.ownership = 'external'
    calls = []
    monkeypatch.setattr(adapter, 'verify_connection', lambda values: calls.append(values.ownership))
    monkeypatch.setattr(db.session, 'commit', lambda: None)
    assert runtime_adapter.refresh(row)['connected'] is True
    assert calls == ['external']
