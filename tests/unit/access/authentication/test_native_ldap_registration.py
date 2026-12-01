"""Disabled native LDAP registration retains real connection proof and registry ownership."""

from unittest.mock import Mock

import pytest

from app.access.authentication.identity_provider.configuration import IdentityProviderConfiguration
from app.access.identity_providers import service


def _configuration(*, enabled: bool = False) -> IdentityProviderConfiguration:
    return IdentityProviderConfiguration(
        provider_key='ldap_directory',
        key='native-directory',
        display_name='Native directory',
        enabled=enabled,
        jit_enabled=False,
        default_role_id=None,
        configuration={
            'credential_source': 'openbao',
            'server_uri': 'ldaps://directory.example.com',
            'base_dn': 'DC=example,DC=com',
            'bind_dn': 'CN=reader,DC=example,DC=com',
            'tls_mode': 'ldaps',
        },
        admission_policy={},
    )


def test_registration_rejects_enabled_or_missing_proof(monkeypatch):
    database = Mock()
    client = Mock()
    monkeypatch.setattr(service, 'db', database)
    monkeypatch.setattr(service, 'LdapDirectoryClient', client)
    for config, secret in [(_configuration(enabled=True), 'synthetic'), (_configuration(), None)]:
        with pytest.raises(service.ProviderIdentityRebindError):
            service.create_identity_provider(config, native_ldap_secret=secret)
    client.assert_not_called()
    database.session.add.assert_not_called()


def test_registration_bind_failure_precedes_db_mutation(monkeypatch):
    database = Mock()
    client = Mock()
    client.return_value.validate_supplied_service_secret.side_effect = RuntimeError('bind failed')
    monkeypatch.setattr(service, 'db', database)
    monkeypatch.setattr(service, 'LdapDirectoryClient', client)
    with pytest.raises(RuntimeError, match='bind failed'):
        service.create_identity_provider(_configuration(), native_ldap_secret='synthetic')
    database.session.add.assert_not_called()
    database.session.commit.assert_not_called()


def test_success_registers_disabled_and_audits_without_secret(monkeypatch):
    database = Mock()
    client = Mock()
    audit = Mock()
    monkeypatch.setattr(service, 'db', database)
    monkeypatch.setattr(service, 'LdapDirectoryClient', client)
    monkeypatch.setattr(service, 'record_admin_event', audit)

    def allocate():
        provider = database.session.add.call_args.args[0]
        provider.id = 42
        provider.authentication_revision = 1

    database.session.flush.side_effect = allocate
    provider = service.create_identity_provider(_configuration(), native_ldap_secret='synthetic')
    assert provider.id == 42
    assert not provider.enabled
    assert provider.configuration_json['credential_source'] == 'openbao'
    assert 'synthetic' not in str(provider.configuration_json)
    client.return_value.validate_supplied_service_secret.assert_called_once_with('synthetic')
    assert audit.call_args.kwargs['actor'] is None
    assert audit.call_args.kwargs['metadata']['provider_id'] == 42
    assert 'synthetic' not in str(audit.call_args.kwargs['metadata'])
    database.session.commit.assert_called_once()
