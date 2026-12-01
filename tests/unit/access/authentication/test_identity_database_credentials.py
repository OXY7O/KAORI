"""Static identity-provider service credentials reuse the existing encryption boundary."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.access.authentication.identity_provider.configuration import IdentityProviderConfiguration
from app.access.authentication.identity_provider.credential_source import database_service_secret
from app.access.identity_providers import service
from app.security.credentials import EncryptedText


def _configuration() -> IdentityProviderConfiguration:
    return IdentityProviderConfiguration(
        provider_key='ldap_directory',
        key='synthetic',
        display_name='Synthetic',
        enabled=True,
        jit_enabled=False,
        default_role_id=None,
        configuration={
            'server_uri': 'ldaps://directory.example.invalid',
            'base_dn': 'DC=example',
            'bind_dn': 'CN=reader',
            'tls_mode': 'ldaps',
            'bind_password_env': 'OLD_SECRET',
        },
        admission_policy={},
    )


def test_candidate_validates_and_keeps_raw_secret_out_of_configuration(monkeypatch) -> None:
    validate = Mock()
    monkeypatch.setattr(service, 'validate_identity_provider', validate)
    provider = service.database_credential_candidate(_configuration(), 'synthetic-password')
    assert provider.configuration_json['credential_source'] == 'database'
    assert 'bind_password_env' not in provider.configuration_json
    assert 'synthetic-password' not in repr(provider.configuration_json)
    assert database_service_secret(provider) == 'synthetic-password'
    validate.assert_called_once_with(provider)


def test_existing_credential_cannot_be_copied_to_changed_authority(monkeypatch) -> None:
    monkeypatch.setattr(service, 'validate_identity_provider', Mock())
    config = _configuration()
    provider = service.database_credential_candidate(config, 'synthetic-password')
    changed = replace(config, configuration={**config.configuration, 'server_uri': 'ldaps://other.example.invalid'})
    with pytest.raises(service.IdentityProviderCredentialError, match='Re-enter'):
        service.database_credential_candidate(changed, None, provider)


def test_encrypted_text_roundtrip_and_missing_credential(monkeypatch) -> None:
    monkeypatch.setattr(service, 'validate_identity_provider', Mock())
    with pytest.raises(service.IdentityProviderCredentialError):
        service.database_credential_candidate(_configuration(), None)
    with pytest.raises(service.IdentityProviderCredentialError):
        service.database_credential_candidate(_configuration(), 'enc:v1:synthetic')
    app = Flask(__name__)
    app.config.update(INTEGRATION_CREDENTIAL_KEY='unit-test-key')
    with app.app_context():
        boundary = EncryptedText()
        encrypted = boundary.process_bind_param('synthetic-password', None)
        assert encrypted is not None and encrypted.startswith('enc:v1:')
        assert 'synthetic-password' not in encrypted
        assert boundary.process_result_value(encrypted, None) == 'synthetic-password'


def test_legacy_secret_reference_cannot_be_changed_without_replacement(monkeypatch) -> None:
    from app.models import IdentityProvider
    from app.access.authentication.identity_provider.configuration import apply_identity_provider_configuration

    monkeypatch.setattr(service, 'validate_identity_provider', Mock())
    config = _configuration()
    existing = IdentityProvider()
    apply_identity_provider_configuration(existing, config)
    changed = replace(config, configuration={**config.configuration, 'bind_password_env': 'OTHER_SECRET'})
    with pytest.raises(service.IdentityProviderCredentialError, match='replacement'):
        service.legacy_credential_candidate(changed, existing, verify=True)
    service.validate_identity_provider.assert_not_called()
