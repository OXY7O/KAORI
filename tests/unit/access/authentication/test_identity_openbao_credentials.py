"""Shared identity service secret resolution boundary (#5611)."""

from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.access.authentication.identity_provider import openbao_credentials as credentials
from app.access.authentication.identity_provider.credential_material import (
    IdentityCredentialScope,
    IdentityServiceCredential,
)
from app.access.authentication.identity_provider.credential_source import IdentityCredentialUnavailable
from app.integrations.secrets_management.secrets_pki.providers.openbao import (
    identity_runtime_credentials as native_credentials,
)


def _scope(adapter: str = 'ldap') -> IdentityCredentialScope:
    return IdentityCredentialScope(17, 'synthetic-provider', adapter, 4, 'synthetic-target', 'synthetic-principal')


def _selection(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        'CREDENTIAL_SOURCE': 'openbao',
        'OPENBAO_PROVIDER_ID': '12',
        'OPENBAO_VERSION': '1',
        'OPENBAO_ROLE_ID': 'synthetic-role',
        'OPENBAO_SECRET_ID_FILE': '/run/kaori/identity-openbao/17/secret-id',
    }.items():
        monkeypatch.setenv('KAORI_IDP_17_' + key, value)


@pytest.fixture
def native(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    row = SimpleNamespace(endpoint='https://secret-store:8200', cluster_id='synthetic-cluster')
    client = Mock()
    client.login.return_value = 'synthetic-token'
    deps = SimpleNamespace(
        registered_target=Mock(return_value=row),
        OpenBaoClient=Mock(return_value=client),
        protected_secret_id=Mock(return_value='synthetic-secret-id'),
        _require_current_cluster=Mock(),
        runtime_token=Mock(),
        read_exact_material=Mock(return_value=IdentityServiceCredential('synthetic-material')),
    )
    for name, value in vars(deps).items():
        monkeypatch.setattr(native_credentials, name, value)
    app = Flask(__name__)
    app.extensions[credentials.IDENTITY_CREDENTIAL_RESOLVER_EXTENSION] = (
        native_credentials.read_identity_service_credential
    )
    with app.app_context():
        yield deps


@pytest.mark.parametrize('adapter', ['ldap', 'google_oidc', 'github_oauth2'])
def test_exact_independent_scope(monkeypatch: pytest.MonkeyPatch, native: SimpleNamespace, adapter: str) -> None:
    scope = _scope(adapter)
    _selection(monkeypatch)
    monkeypatch.setattr(credentials, '_current_scope', Mock(return_value=scope))

    result = credentials.resolve_service_credential(scope)

    assert result.secret == 'synthetic-material'
    native.registered_target.assert_called_once_with(12)
    assert native.OpenBaoClient.call_args.kwargs['auth_mount'] == 'kaori-identity-approle'
    native.protected_secret_id.assert_called_once_with('/run/kaori/identity-openbao/17/secret-id')
    assert native.read_exact_material.call_args.args[2] == 1
    assert native.read_exact_material.call_args.kwargs['data_path'] == scope.data_path
    assert native.read_exact_material.call_args.kwargs['metadata_path'] == scope.metadata_path
    assert native.runtime_token.call_count == 2
    assert all(
        call.kwargs['policy'] == f'kaori-identity-{adapter}-17-read' for call in native.runtime_token.call_args_list
    )


@pytest.mark.parametrize(
    'key,value',
    [
        ('CREDENTIAL_SOURCE', 'env'),
        ('CREDENTIAL_SOURCE', 'unknown'),
        ('OPENBAO_PROVIDER_ID', '0'),
        ('OPENBAO_VERSION', '0'),
        ('OPENBAO_ROLE_ID', ''),
        ('OPENBAO_SECRET_ID_FILE', '/run/kaori/identity-openbao/18/secret-id'),
    ],
)
def test_invalid_selector_denied_before_provider(
    monkeypatch: pytest.MonkeyPatch, native: SimpleNamespace, key: str, value: str
) -> None:
    scope = _scope()
    _selection(monkeypatch)
    monkeypatch.setenv('KAORI_IDP_17_' + key, value)
    monkeypatch.setenv('KAORI_LDAP_BIND_PASSWORD', 'synthetic-legacy')
    monkeypatch.setattr(credentials, '_current_scope', Mock(return_value=scope))

    with pytest.raises(IdentityCredentialUnavailable, match='unqualified'):
        credentials.resolve_service_credential(scope)

    native.registered_target.assert_not_called()


@pytest.mark.parametrize('changed_after_read', [False, True])
def test_committed_revision_change_denied(
    monkeypatch: pytest.MonkeyPatch, native: SimpleNamespace, changed_after_read: bool
) -> None:
    scope = _scope()
    _selection(monkeypatch)
    changed = replace(scope, authentication_revision=5)
    observations = [scope, changed] if changed_after_read else [changed]
    monkeypatch.setattr(credentials, '_current_scope', Mock(side_effect=observations))

    with pytest.raises(IdentityCredentialUnavailable):
        credentials.resolve_service_credential(scope)

    if not changed_after_read:
        native.registered_target.assert_not_called()


def test_native_failure_redacted_without_env_fallback(monkeypatch: pytest.MonkeyPatch, native: SimpleNamespace) -> None:
    scope = _scope()
    _selection(monkeypatch)
    monkeypatch.setenv('KAORI_LDAP_BIND_PASSWORD', 'synthetic-legacy')
    monkeypatch.setattr(credentials, '_current_scope', Mock(return_value=scope))
    native.read_exact_material.side_effect = RuntimeError('synthetic-sensitive-detail')

    with pytest.raises(IdentityCredentialUnavailable, match='unqualified') as error:
        credentials.resolve_service_credential(scope)

    assert 'synthetic-sensitive-detail' not in str(error.value)


def test_server_ldap_candidate_is_explicit_and_instance_bound(monkeypatch, native):
    scope = _scope()
    _selection(monkeypatch)
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_IDP_17_OPENBAO_ROLE_ID', 'kaori-ldap-17-reader-jwt')
    monkeypatch.setattr(credentials, '_current_scope', Mock(return_value=scope))
    monkeypatch.delenv('KAORI_LDAP_NATIVE_CANDIDATE', raising=False)
    with pytest.raises(IdentityCredentialUnavailable):
        credentials.resolve_service_credential(scope)
    native.registered_target.assert_not_called()
    monkeypatch.setenv('KAORI_LDAP_NATIVE_CANDIDATE', 'true')
    monkeypatch.setenv('KAORI_LDAP_NATIVE_PROVIDER_ID', '18')
    with pytest.raises(IdentityCredentialUnavailable):
        credentials.resolve_service_credential(scope)
    native.registered_target.assert_not_called()


def test_missing_native_resolver_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    scope = _scope()
    _selection(monkeypatch)
    monkeypatch.setattr(credentials, '_current_scope', Mock(return_value=scope))
    monkeypatch.setenv('KAORI_LDAP_BIND_PASSWORD', 'synthetic-legacy')
    with pytest.raises(IdentityCredentialUnavailable, match='unqualified'):
        credentials.resolve_service_credential(scope)
    app = Flask(__name__)
    with app.app_context():
        for provider in (None, object(), Mock(return_value=None)):
            app.extensions[credentials.IDENTITY_CREDENTIAL_RESOLVER_EXTENSION] = provider
            with pytest.raises(IdentityCredentialUnavailable, match='unqualified'):
                credentials.resolve_service_credential(scope)
