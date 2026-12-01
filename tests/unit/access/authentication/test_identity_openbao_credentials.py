"""Shared identity service secret resolution boundary (#5611)."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.access.authentication.identity_provider import openbao_credentials as credentials
from app.access.authentication.identity_provider.credential_material import (
    IdentityCredentialScope,
    IdentityServiceCredential,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError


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
def native(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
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
        monkeypatch.setattr(credentials, name, value)
    return deps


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

    with pytest.raises(SecretProviderError, match='unqualified'):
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

    with pytest.raises(SecretProviderError):
        credentials.resolve_service_credential(scope)

    if not changed_after_read:
        native.registered_target.assert_not_called()


def test_native_failure_redacted_without_env_fallback(monkeypatch: pytest.MonkeyPatch, native: SimpleNamespace) -> None:
    scope = _scope()
    _selection(monkeypatch)
    monkeypatch.setenv('KAORI_LDAP_BIND_PASSWORD', 'synthetic-legacy')
    monkeypatch.setattr(credentials, '_current_scope', Mock(return_value=scope))
    native.read_exact_material.side_effect = RuntimeError('synthetic-sensitive-detail')

    with pytest.raises(SecretProviderError, match='unqualified') as error:
        credentials.resolve_service_credential(scope)

    assert 'synthetic-sensitive-detail' not in str(error.value)


def test_server_ldap_candidate_is_explicit_and_instance_bound(monkeypatch, native):
    scope = _scope()
    _selection(monkeypatch)
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_IDP_17_OPENBAO_ROLE_ID', 'kaori-ldap-17-reader-jwt')
    monkeypatch.setattr(credentials, '_current_scope', Mock(return_value=scope))
    monkeypatch.delenv('KAORI_LDAP_NATIVE_CANDIDATE', raising=False)
    with pytest.raises(SecretProviderError):
        credentials.resolve_service_credential(scope)
    native.registered_target.assert_not_called()
    monkeypatch.setenv('KAORI_LDAP_NATIVE_CANDIDATE', 'true')
    monkeypatch.setenv('KAORI_LDAP_NATIVE_PROVIDER_ID', '18')
    with pytest.raises(SecretProviderError):
        credentials.resolve_service_credential(scope)
    native.registered_target.assert_not_called()


def test_committed_native_ldap_ownership_never_falls_back_to_env(monkeypatch):
    from app.access.authentication.identity_provider.credential_source import credential_source

    provider = SimpleNamespace(id=17, adapter_key='ldap', configuration_json={'credential_source': 'openbao'})
    monkeypatch.delenv('KAORI_IDP_17_CREDENTIAL_SOURCE', raising=False)
    assert credential_source(provider) == 'openbao'
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'env')
    assert credential_source(provider) == 'openbao'
    provider.configuration_json = {}
    assert credential_source(provider) == 'env'


def test_disabled_candidate_scope_requires_exact_isolated_operator(monkeypatch):
    provider = SimpleNamespace(id=17, adapter_key='ldap', configuration_json={'credential_source': 'openbao'})
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_LDAP_NATIVE_OPERATOR', 'verify-candidate')
    monkeypatch.setenv('KAORI_LDAP_NATIVE_CANDIDATE', 'true')
    monkeypatch.setenv('KAORI_LDAP_NATIVE_PROVIDER_ID', '18')
    assert not credentials._disabled_native_candidate_allowed(provider)
    monkeypatch.setenv('KAORI_LDAP_NATIVE_PROVIDER_ID', '17')
    assert credentials._disabled_native_candidate_allowed(provider)
    monkeypatch.delenv('KAORI_LDAP_NATIVE_CANDIDATE')
    assert not credentials._disabled_native_candidate_allowed(provider)
    monkeypatch.setenv('KAORI_LDAP_NATIVE_OPERATOR', 'publish')
    assert credentials._disabled_native_candidate_allowed(provider)
    monkeypatch.delenv('KAORI_LDAP_NATIVE_OPERATOR')
    assert not credentials._disabled_native_candidate_allowed(provider)
    monkeypatch.setenv('KAORI_LDAP_NATIVE_OPERATOR', 'publish')
    provider.configuration_json = {}
    assert not credentials._disabled_native_candidate_allowed(provider)
