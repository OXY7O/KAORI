"""Deployment-selected service credential source; no provider I/O at render time (#5611)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models import IdentityProvider


class IdentityCredentialUnavailable(RuntimeError):
    """Sanitized service credential failure."""


def native_ldap_owned(provider: IdentityProvider) -> bool:
    """A committed native LDAP declaration cannot fall back to ENV."""
    return (
        getattr(provider, 'adapter_key', None) == 'ldap'
        and (getattr(provider, 'configuration_json', None) or {}).get('credential_source') == 'openbao'
    )


def credential_source(provider: IdentityProvider) -> str:
    if native_ldap_owned(provider):
        return 'openbao'
    provider_id = getattr(provider, 'id', None)
    if type(provider_id) is not int or provider_id <= 0:
        return 'env'
    return os.getenv(f'KAORI_IDP_{provider_id}_CREDENTIAL_SOURCE', 'env')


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
        if credential_source(provider) != 'openbao':
            return False
        from app.access.authentication.identity_provider.openbao_credentials import (
            _selection,
            scope_for_provider,
        )

        _selection(scope_for_provider(provider))
        return True
    except Exception:
        return False
