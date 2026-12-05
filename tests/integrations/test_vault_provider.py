from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
import requests
from flask import Flask

from app.integrations.secrets_management.secrets_pki.providers.vault.application.forms import (
    VaultConnectionForm,
    VaultConnectionInput,
)
from app.integrations.secrets_management.secrets_pki.providers.vault.application.registration import (
    issue_proof,
    verified_secret,
)
from app.integrations.secrets_management.secrets_pki.providers.vault.client import VaultClient, VaultProviderError
from app.integrations.secrets_management.secrets_pki.providers.vault.transport import (
    validate_auth_mount,
    validate_vault_endpoint,
)


class FakeResponse:
    def __init__(self, status: int, data: dict):
        self.status_code = status
        self.data = data
        self.content = b'{}'
        self.is_redirect = False

    def json(self) -> dict:
        return self.data


@pytest.fixture
def approved(monkeypatch):
    from datetime import UTC, datetime

    from app.extensions.db import db
    from app.models.integration import IntegrationOriginApproval

    monkeypatch.delenv('INTEGRATION_VAULT_ALLOWED_ORIGINS', raising=False)

    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        SECRET_KEY='test-only',
        WTF_CSRF_ENABLED=False,
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
    )

    db.init_app(app)

    with app.app_context():
        table = db.metadata.tables['integration_origin_approvals']
        table.create(db.engine)

        db.session.add(
            IntegrationOriginApproval(
                provider_key='vault',
                origin='https://vault.example.internal:8200',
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


def test_endpoint_fails_closed_when_allowlist_missing(monkeypatch):
    monkeypatch.delenv('INTEGRATION_VAULT_ALLOWED_ORIGINS', raising=False)
    with pytest.raises(ValueError, match='Independent integration origin approval is required'):
        validate_vault_endpoint('https://vault.example.internal:8200')


@pytest.mark.parametrize(
    'url',
    [
        'http://vault.example.internal:8200',
        'https://alice:secret@vault.example.internal:8200',
        'https://vault.example.internal:8200/v1/sys/health',
        'https://vault.example.internal:8200?token=anything',
    ],
)
def test_endpoint_rejects_insecure_or_malformed(url, approved):
    with pytest.raises(ValueError):
        validate_vault_endpoint(url)


def test_mount_cannot_be_arbitrary_path():
    for value in ('', 'approle/another', '../approle', 'approle?x=1'):
        with pytest.raises(ValueError):
            validate_auth_mount(value)


@pytest.mark.parametrize(
    ('action', 'secret', 'proof', 'is_valid'),
    [
        ('test', '', '', False),
        ('test', '', 'stale-proof', False),
        ('test', 'fresh-test-secret', '', True),
        ('save', '', '', False),
        ('save', '', 'signed-proof', True),
    ],
)
def test_vault_registration_requires_secret_id_for_test_but_allows_signed_save(
    approved,
    action: str,
    secret: str,
    proof: str,
    is_valid: bool,
) -> None:
    app = approved
    data = {
        'name': 'Vault Lab',
        'environment': 'development',
        'endpoint': 'https://vault.example.internal:8200',
        'ca_trust_mode': 'system',
        'auth_mount_mode': 'approle',
        'auth_mount': 'approle',
        'role_id': 'test-role',
        'secret_id': secret,
        'connection_test_proof': proof,
        'timeout': '5',
        'action': action,
    }
    with app.test_request_context('/', method='POST', data=data):
        form = VaultConnectionForm()
        assert form.validate() is is_valid, form.errors
        if not is_valid:
            assert 'secret_id' in form.errors
            assert 'AppRole SecretID is required for Test Connection.' in form.errors['secret_id']


def test_vault_connection_placeholders_render_without_prefilling_credentials() -> None:
    app = Flask(__name__)
    app.config.update(SECRET_KEY='test-only', WTF_CSRF_ENABLED=False)
    with app.test_request_context('/'):
        form = VaultConnectionForm()
        expected = (
            (form.name, 'e.g. Vault X300'),
            (form.description, 'Describe the connection purpose (optional)'),
            (form.endpoint, 'https://vault.example.internal:8200'),
            (form.namespace, 'e.g. team-platform (Enterprise only)'),
            (form.role_id, 'Paste AppRole RoleID'),
            (form.secret_id, 'Enter AppRole SecretID'),
        )
        for field, placeholder in expected:
            assert field.render_kw is not None
            assert field.render_kw['placeholder'] == placeholder
        assert form.namespace.label.text == 'Vault Namespace'
        assert form.kv2_mounts.label.text == 'Approved KV v2 Mounts'
        assert form.pki_mounts.label.text == 'Approved PKI Mounts'
        assert form.secret_id.data in (None, '')


def _vault_form_data(*, mode: str, mount: str) -> dict[str, str]:
    return {
        'name': 'Vault Lab',
        'environment': 'development',
        'endpoint': 'https://vault.example.internal:8200',
        'ca_trust_mode': 'system',
        'auth_mount_mode': mode,
        'auth_mount': mount,
        'role_id': 'read-only-role',
        'secret_id': 'test-only-secret',
        'timeout': '5',
        'enabled': 'y',
    }


@pytest.mark.parametrize(
    ('mode', 'submitted_mount', 'expected_mount'),
    [
        ('approle', 'approle', 'approle'),
        ('approle', '../stale-custom-mount', 'approle'),
        ('custom', 'kaori-reader', 'kaori-reader'),
    ],
)
def test_vault_approle_mount_selector_normalizes_existing_connection_input(
    approved, mode: str, submitted_mount: str, expected_mount: str
) -> None:
    app = approved
    with app.test_request_context('/', method='POST', data=_vault_form_data(mode=mode, mount=submitted_mount)):
        form = VaultConnectionForm()
        assert form.validate(), form.errors
        assert form.to_input().auth_mount == expected_mount


def test_vault_blank_optional_evidence_scopes_remain_disabled(approved) -> None:
    app = approved
    with app.test_request_context(
        '/',
        method='POST',
        data=_vault_form_data(mode='approle', mount='approle'),
    ):
        form = VaultConnectionForm()
        assert form.validate(), form.errors
        values = form.to_input()
        assert values.kv2_mounts == ()
        assert values.pki_mounts == ()
        assert values.pki_stored_certs_enabled is False
        assert values.enabled is True
        assert values.auth_mount == 'approle'


def test_vault_legacy_form_post_keeps_existing_custom_approle_mount(approved) -> None:
    app = approved
    payload = _vault_form_data(mode='approle', mount='team-approle')
    del payload['auth_mount_mode']
    with app.test_request_context('/', method='POST', data=payload):
        form = VaultConnectionForm()
        assert form.validate(), form.errors
        assert form.auth_mount_mode.data == 'custom'
        assert form.to_input().auth_mount == 'team-approle'


@pytest.mark.parametrize(
    ('mode', 'mount'),
    [
        ('custom', ''),
        ('custom', '../approle'),
        ('custom', 'approle/deeper'),
        ('kubernetes', 'approle'),
    ],
)
def test_vault_approle_mount_selector_rejects_invalid_or_unsupported_choices(approved, mode: str, mount: str) -> None:
    app = approved
    with app.test_request_context('/', method='POST', data=_vault_form_data(mode=mode, mount=mount)):
        form = VaultConnectionForm()
        assert not form.validate()
        assert ('auth_mount_mode' if mode == 'kubernetes' else 'auth_mount') in form.errors


@pytest.mark.parametrize(
    ('stored_mount', 'expected_mode'),
    [('approle', 'approle'), ('team-approle', 'custom')],
)
def test_vault_edit_preselects_approved_mount_without_decrypting_secret_id(
    stored_mount: str, expected_mode: str
) -> None:
    app = Flask(__name__)
    app.config.update(SECRET_KEY='test-only', WTF_CSRF_ENABLED=False)
    existing = SimpleNamespace(
        auth_mount=stored_mount,
        tls_ca_pem=None,
        secret_id='encrypted-not-for-form',
        kv2_mounts=[],
        pki_mounts=[],
        pki_stored_certs_enabled=False,
    )
    with app.test_request_context('/'):
        form = VaultConnectionForm(existing=existing, obj=existing)
        assert form.auth_mount_mode.data == expected_mode
        assert form.auth_mount.data == stored_mount
        assert form.secret_id.data == ''


@pytest.mark.parametrize(
    'status,expected',
    [
        (200, 'active'),
        (429, 'standby'),
        (473, 'performance_standby'),
        (472, 'dr_secondary'),
        (503, 'sealed'),
        (501, 'uninitialized'),
    ],
)
def test_vault_health_preserves_status(monkeypatch, approved, status, expected):
    monkeypatch.setattr(
        requests.Session,
        'request',
        lambda self, method, url, **kwargs: FakeResponse(
            status,
            {
                'initialized': status != 501,
                'sealed': status == 503,
                'standby': status == 429,
                'version': '2.2.0',
            },
        ),
    )
    client = VaultClient(endpoint='https://vault.example.internal:8200', role_id='reader', secret_id='sensitive')
    assert client.health()['status'] == expected


def test_approle_token_remains_transient(monkeypatch, approved):
    calls: list[tuple[str, dict]] = []

    def request(self, method: str, url: str, **kwargs):
        calls.append((url, kwargs))
        if url.endswith('/sys/health'):
            return FakeResponse(200, {'version': '2.2.0', 'initialized': True, 'sealed': False})
        if url.endswith('/auth/approle/login'):
            return FakeResponse(200, {'auth': {'client_token': 'never-persist-me'}})
        if url.endswith('/auth/token/lookup-self'):
            return FakeResponse(200, {'data': {'policies': ['kaori-read']}})
        if url.endswith('/sys/mounts'):
            return FakeResponse(403, {'errors': ['permission denied']})
        raise AssertionError(url)

    monkeypatch.setattr(requests.Session, 'request', request)
    client = VaultClient(endpoint='https://vault.example.internal:8200', role_id='reader', secret_id='sensitive')
    result = client.validate_capabilities()
    assert result['mount_metadata'] == 'permission_unavailable'
    assert result['health']['status'] == 'active'
    assert 'never-persist-me' not in repr(result)
    assert 'sensitive' not in repr(result)
    assert len([url for url, _ in calls if url.endswith('/auth/approle/login')]) == 1
    assert all(call['allow_redirects'] is False and call['timeout'] == 5 for _, call in calls)
    assert all('never-persist-me' not in repr(call.get('json')) for _, call in calls)


def test_vault_failure_never_returns_provider_error_body(monkeypatch, approved):
    monkeypatch.setattr(
        requests.Session,
        'request',
        lambda self, method, url, **kwargs: FakeResponse(403, {'errors': ['secret/path/hidden']}),
    )
    client = VaultClient(endpoint='https://vault.example.internal:8200', role_id='reader', secret_id='sensitive')
    with pytest.raises(VaultProviderError) as exc:
        client.test_connection()
    assert 'secret/path/hidden' not in str(exc.value)


def test_registration_proof_bound_to_exact_secret_and_user():
    app = Flask(__name__)
    app.config['SECRET_KEY'] = 'testing-only'
    app.config['INTEGRATION_CREDENTIAL_KEY'] = 'credential-test-only'
    values = VaultConnectionInput(
        'Vault Prod',
        'production',
        None,
        'https://vault.example.internal:8200',
        None,
        'approle',
        'reader',
        'never-store-in-proof',
        5,
        True,
    )
    with app.app_context():
        proof = issue_proof(values, 42)
        assert 'never-store-in-proof' not in proof
        assert verified_secret(proof, replace(values, secret_id=''), 42) == 'never-store-in-proof'
        assert verified_secret(proof, values, 42) == 'never-store-in-proof'
        assert verified_secret(proof, values, 43) is None
        assert verified_secret(proof, replace(values, secret_id='rotated'), 42) is None
        assert verified_secret(proof, replace(values, endpoint='https://elsewhere'), 42) is None
        assert verified_secret(proof, replace(values, auth_mount='other-approle'), 42) is None
        # Synthetic trust values exercise proof binding only, not PEM validation.
        custom = replace(values, tls_ca_pem='qualified-test-ca')
        assert verified_secret(proof, custom, 42) is None
        custom_proof = issue_proof(custom, 42)
        assert verified_secret(custom_proof, custom, 42) == 'never-store-in-proof'
        assert verified_secret(custom_proof, values, 42) is None
        assert verified_secret(custom_proof, replace(custom, tls_ca_pem='different-test-ca'), 42) is None


def test_vault_committed_origin_approval_is_exact(approved):
    from app.integrations.origin_approval import require_origin_revision

    origin = 'https://vault.example.internal:8200'

    assert validate_vault_endpoint(origin) == origin
    assert require_origin_revision('vault', origin) == 1

    with pytest.raises(ValueError, match='Independent integration origin approval'):
        require_origin_revision('openbao', origin)

    with pytest.raises(ValueError, match='Independent integration origin approval'):
        validate_vault_endpoint('https://other.example.internal:8200')


def test_vault_revoked_origin_cannot_fall_back_to_env(monkeypatch, approved):
    from app.extensions.db import db
    from app.models.integration import IntegrationOriginApproval

    origin = 'https://vault.example.internal:8200'
    monkeypatch.setenv('INTEGRATION_VAULT_ALLOWED_ORIGINS', origin)

    row = IntegrationOriginApproval.query.one()
    row.approved = False
    row.revision += 1
    db.session.commit()

    with pytest.raises(ValueError, match='Independent integration origin approval'):
        validate_vault_endpoint(origin)
