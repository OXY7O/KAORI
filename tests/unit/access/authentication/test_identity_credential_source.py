"""Identity provider source selection and adapter wiring (#5611)."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.access.authentication.identity_provider import browser, credential_source, openbao_credentials
from app.access.authentication.identity_provider.adapters.ldap import client as ldap_client
from app.access.authentication.identity_provider.credential_material import IdentityServiceCredential
from app.access.authentication.identity_provider.providers.github import browser as github_browser
from app.access.authentication.identity_provider.providers.google import browser as google_browser
from app.access.authentication.sso import _browser_configuration_ready


def _provider(adapter: str = 'google_oidc') -> SimpleNamespace:
    return SimpleNamespace(
        id=17,
        adapter_key=adapter,
        configuration_json={
            'client_id': 'synthetic-client',
            'client_secret_env': 'SYNTHETIC_CLIENT_SECRET',
            'server_uri': 'ldaps://directory.example.invalid',
            'tls_mode': 'ldaps',
            'bind_dn': 'CN=synthetic',
            'bind_password_env': 'SYNTHETIC_BIND_SECRET',
        },
    )


@pytest.mark.parametrize('source', [None, 'env'])
def test_default_and_explicit_env_preserved(monkeypatch: pytest.MonkeyPatch, source: str | None) -> None:
    monkeypatch.setenv('SYNTHETIC_CLIENT_SECRET', 'synthetic-legacy')
    if source is None:
        monkeypatch.delenv('KAORI_IDP_17_CREDENTIAL_SOURCE', raising=False)
    else:
        monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', source)
    assert browser.load_client_secret(_provider()) == 'synthetic-legacy'


def test_selected_source_uses_shared_native_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'openbao')
    monkeypatch.setenv('SYNTHETIC_CLIENT_SECRET', 'synthetic-legacy')
    scope = object()
    monkeypatch.setattr(openbao_credentials, 'scope_for_provider', Mock(return_value=scope))
    resolver = Mock(return_value=IdentityServiceCredential('synthetic-native'))
    monkeypatch.setattr(openbao_credentials, 'resolve_service_credential', resolver)
    assert browser.load_client_secret(_provider()) == 'synthetic-native'
    resolver.assert_called_once_with(scope)


@pytest.mark.parametrize('source', ['openbao', 'unknown'])
def test_selected_source_failure_never_uses_env(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', source)
    monkeypatch.setenv('SYNTHETIC_CLIENT_SECRET', 'synthetic-legacy')
    monkeypatch.setattr(openbao_credentials, 'scope_for_provider', Mock(side_effect=ValueError('synthetic-detail')))
    with pytest.raises(browser.SsoProviderError) as error:
        browser.load_client_secret(_provider())
    assert 'synthetic-detail' not in str(error.value)
    assert 'synthetic-legacy' not in str(error.value)


def test_structural_availability_does_not_read_native_material(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'openbao')
    monkeypatch.setattr(openbao_credentials, 'scope_for_provider', Mock(return_value=object()))
    monkeypatch.setattr(openbao_credentials, '_selection', Mock(return_value=object()))
    resolver = Mock(side_effect=AssertionError('native access during rendering'))
    monkeypatch.setattr(openbao_credentials, 'resolve_service_credential', resolver)
    assert _browser_configuration_ready(_provider())
    resolver.assert_not_called()


def test_ldap_openbao_service_bind_disables_referrals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'openbao')
    monkeypatch.setenv('SYNTHETIC_BIND_SECRET', 'synthetic-legacy')
    client = ldap_client.LdapDirectoryClient(_provider('ldap'))
    monkeypatch.setattr(ldap_client, 'provider_owned_secret', Mock(return_value='synthetic-native'))
    bind = Mock()
    monkeypatch.setattr(client, '_bound_connection', bind)
    client._service_connection()
    bind.assert_called_once_with(user='CN=synthetic', password='synthetic-native', allow_referrals=False)


def test_ldap_openbao_failure_does_not_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'openbao')
    monkeypatch.setenv('SYNTHETIC_BIND_SECRET', 'synthetic-legacy')
    client = ldap_client.LdapDirectoryClient(_provider('ldap'))
    monkeypatch.setattr(
        ldap_client, 'provider_owned_secret', Mock(side_effect=credential_source.IdentityCredentialUnavailable())
    )
    bind = Mock()
    monkeypatch.setattr(client, '_bound_connection', bind)
    with pytest.raises(ldap_client.ExternalProviderError):
        client._service_connection()
    bind.assert_not_called()


@pytest.mark.parametrize(
    'module,adapter',
    [
        (google_browser, google_browser.GoogleOidcAdapter()),
        (github_browser, github_browser.GitHubOAuthAdapter()),
    ],
)
def test_token_exchange_rejects_redirects(monkeypatch: pytest.MonkeyPatch, module, adapter) -> None:
    monkeypatch.setattr(module, 'load_client_secret', Mock(return_value='synthetic-native'))
    response = Mock(status_code=307)
    post = Mock(return_value=response)
    monkeypatch.setattr(module.requests, 'post', post)
    with pytest.raises(browser.SsoProviderError, match='unexpected redirect'):
        adapter.exchange_code(
            _provider(adapter.adapter_key),
            code='synthetic-code',
            redirect_uri='https://example.invalid/callback',
            expected_nonce='synthetic-nonce',
        )
    assert post.call_args.kwargs['allow_redirects'] is False
    response.json.assert_not_called()


def test_database_source_never_falls_back_to_legacy(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider()
    provider.configuration_json = {'client_id': 'synthetic', 'credential_source': 'database'}
    provider.service_credential = 'synthetic-db-secret'
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'openbao')
    monkeypatch.setenv('SYNTHETIC_CLIENT_SECRET', 'synthetic-legacy')
    assert browser.load_client_secret(provider) == 'synthetic-db-secret'
    provider.service_credential = None
    with pytest.raises(browser.SsoProviderError):
        browser.load_client_secret(provider)
    provider.service_credential = 'synthetic-db-secret'
    provider.configuration_json['client_secret_env'] = 'SYNTHETIC_CLIENT_SECRET'
    with pytest.raises(browser.SsoProviderError):
        browser.load_client_secret(provider)


@pytest.mark.parametrize('adapter', ['google_oidc', 'github_oauth', 'ldap'])
@pytest.mark.parametrize('declaration', [None, '', 'env', 'openbao', 'unknown'])
def test_invalid_committed_source_never_falls_back(monkeypatch, adapter, declaration) -> None:
    provider = _provider(adapter)
    provider.configuration_json['credential_source'] = declaration
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'env')
    monkeypatch.setenv('SYNTHETIC_CLIENT_SECRET', 'synthetic-legacy')
    monkeypatch.setenv('SYNTHETIC_BIND_SECRET', 'synthetic-legacy')
    assert credential_source.credential_source(provider) == 'unsupported'
    with pytest.raises(credential_source.IdentityCredentialUnavailable):
        credential_source.database_service_secret(provider)
    if adapter == 'ldap':
        client = ldap_client.LdapDirectoryClient(provider)
        bind = Mock()
        monkeypatch.setattr(client, '_bound_connection', bind)
        with pytest.raises(ldap_client.ExternalProviderError):
            client._service_connection()
        bind.assert_not_called()
    else:
        assert not _browser_configuration_ready(provider)
        with pytest.raises(browser.SsoProviderError):
            browser.load_client_secret(provider)


@pytest.mark.parametrize('adapter', ['google_oidc', 'github_oauth', 'ldap'])
def test_deployment_cannot_select_uncommitted_database_source(monkeypatch, adapter) -> None:
    provider = _provider(adapter)
    provider.configuration_json.pop('client_secret_env')
    provider.configuration_json.pop('bind_password_env')
    provider.service_credential = 'synthetic-uncommitted'
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'database')
    assert credential_source.credential_source(provider) == 'unsupported'
    with pytest.raises(credential_source.IdentityCredentialUnavailable):
        credential_source.database_service_secret(provider)
    if adapter == 'ldap':
        client = ldap_client.LdapDirectoryClient(provider)
        bind = Mock()
        monkeypatch.setattr(client, '_bound_connection', bind)
        with pytest.raises(ldap_client.ExternalProviderError):
            client._service_connection()
        bind.assert_not_called()
    else:
        assert not _browser_configuration_ready(provider)
        with pytest.raises(browser.SsoProviderError):
            browser.load_client_secret(provider)


@pytest.mark.parametrize(
    'error',
    [
        credential_source.IdentityCredentialUnavailable(),
        ldap_client.ExternalProviderError('fixture transport'),
        ValueError('fixture catalog'),
        OperationalError('fixture-query', {}, RuntimeError('fixture-db')),
    ],
)
def test_expected_structural_credential_failure_is_unavailable(monkeypatch, error):
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'openbao')
    monkeypatch.setattr(openbao_credentials, 'scope_for_provider', Mock(side_effect=error))
    resolver = Mock()
    monkeypatch.setattr(openbao_credentials, 'resolve_service_credential', resolver)
    assert not credential_source.provider_owned_configuration_present(_provider())
    resolver.assert_not_called()


@pytest.mark.parametrize('configuration', [[], ['credential_source'], 'invalid', 17])
def test_malformed_structural_configuration_denies_without_resolution(monkeypatch, configuration):
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'openbao')
    provider = _provider()
    provider.configuration_json = configuration
    scope = Mock()
    monkeypatch.setattr(openbao_credentials, 'scope_for_provider', scope)
    assert not credential_source.provider_owned_configuration_present(provider)
    scope.assert_not_called()


def test_unexpected_structural_credential_fault_reaches_request_owner(monkeypatch):
    monkeypatch.setenv('KAORI_IDP_17_CREDENTIAL_SOURCE', 'openbao')
    monkeypatch.setattr(openbao_credentials, 'scope_for_provider', Mock(side_effect=RuntimeError('fixture defect')))
    resolver = Mock()
    monkeypatch.setattr(openbao_credentials, 'resolve_service_credential', resolver)
    with pytest.raises(RuntimeError, match='fixture defect'):
        credential_source.provider_owned_configuration_present(_provider())
    resolver.assert_not_called()
