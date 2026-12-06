"""Deployment-selected service credential source; no provider I/O at render time (#5611)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError

from app.access.authentication.identity_provider.adapters.ldap.transport import ExternalProviderError

from app.access.authentication.identity_provider.credential_errors import (
    IdentityCredentialUnavailable as IdentityCredentialUnavailable,
)

if TYPE_CHECKING:
    from app.models import IdentityProvider


def credential_source(provider: IdentityProvider) -> str:
    # Committed database ownership never falls back to a deployment selector.
    config = getattr(provider, 'configuration_json', None) or {}
    if 'credential_source' in config:
        return 'database' if config['credential_source'] == 'database' else 'unsupported'
    provider_id = getattr(provider, 'id', None)
    if type(provider_id) is not int or provider_id <= 0:
        return 'env'
    # Deployment selectors retain legacy ownership only; database ownership
    # requires the explicit committed provider declaration.
    selected = os.getenv(f'KAORI_IDP_{provider_id}_CREDENTIAL_SOURCE', 'env')
    return selected if selected in {'env', 'openbao'} else 'unsupported'


def database_service_secret(provider: IdentityProvider) -> str:
    """Resolve the selected encrypted field without fallback or disclosure."""
    try:
        if credential_source(provider) != 'database':
            raise IdentityCredentialUnavailable()
        config = provider.configuration_json or {}
        if config.get('bind_password_env') or config.get('client_secret_env'):
            raise IdentityCredentialUnavailable()
        value = provider.service_credential
        if not isinstance(value, str) or not value.strip() or value.startswith('enc:v1:'):
            raise IdentityCredentialUnavailable()
        return value
    except Exception:
        raise IdentityCredentialUnavailable('Identity provider service credential is unavailable.') from None


def provider_owned_secret(provider: IdentityProvider) -> str:
    """Never consult a legacy secret when explicit OpenBao ownership is selected."""
    try:
        if credential_source(provider) != 'openbao':
            raise IdentityCredentialUnavailable()
        from app.access.authentication.identity_provider.openbao_credentials import (
            resolve_service_credential,
            scope_for_provider,
        )

        return resolve_service_credential(scope_for_provider(provider)).secret
    except Exception:
        raise IdentityCredentialUnavailable('Identity provider service credential is unavailable.') from None


def provider_owned_configuration_present(provider: IdentityProvider) -> bool:
    """Structural source declaration only, not provider readiness or credential proof."""
    try:
        configuration = provider.configuration_json
        if configuration is not None and not isinstance(configuration, dict):
            return False
        if credential_source(provider) != 'openbao':
            return False
        from app.access.authentication.identity_provider.openbao_credentials import (
            _selection,
            scope_for_provider,
        )

        _selection(scope_for_provider(provider))
        return True
    except (IdentityCredentialUnavailable, ExternalProviderError, ValueError, SQLAlchemyError):
        return False
