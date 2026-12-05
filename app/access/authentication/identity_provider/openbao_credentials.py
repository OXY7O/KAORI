"""Opt-in service credential resolver candidate (#5611)."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from flask import current_app, has_app_context

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.authentication.identity_provider.catalog import provider_definition
from app.access.authentication.identity_provider.credential_material import (
    IdentityCredentialScope,
    IdentityServiceCredential,
)
from app.access.authentication.identity_provider.credential_source import IdentityCredentialUnavailable
from app.extensions.db import db
from app.models import IdentityProvider

IDENTITY_CREDENTIAL_RESOLVER_EXTENSION = 'kaori_identity_openbao_credential_resolver'


def _deny() -> IdentityCredentialUnavailable:
    return IdentityCredentialUnavailable('Identity provider OpenBao service credential is unavailable or unqualified.')


def scope_for_provider(provider: IdentityProvider) -> IdentityCredentialScope:
    """Bind an admitted committed instance to the actual adapter target."""
    if provider_definition(provider.provider_key).adapter_key != provider.adapter_key:
        raise _deny()
    config = provider.configuration_json or {}
    adapter = provider.adapter_key
    if adapter == 'ldap':
        from app.access.authentication.identity_provider.adapters.ldap.transport import resolve_ldap_transport

        uri = str(config.get('server_uri') or '').strip()
        mode = str(config.get('tls_mode') or 'ldaps').strip().lower()
        resolve_ldap_transport(uri, mode, allow_plaintext=False)
        target = f'{mode}:{uri}'
        principal = str(config.get('bind_dn') or '').strip()
    elif adapter == 'google_oidc':
        from app.access.authentication.identity_provider.provider_endpoints import GOOGLE_TOKEN_URL

        target = GOOGLE_TOKEN_URL
        principal = str(config.get('client_id') or '').strip()
    elif adapter == 'github_oauth2':
        from app.access.authentication.identity_provider.provider_endpoints import GITHUB_TOKEN_URL

        target = GITHUB_TOKEN_URL
        principal = str(config.get('client_id') or '').strip()
    else:
        raise _deny()
    return IdentityCredentialScope(
        provider.id,
        provider.key,
        adapter,
        provider.authentication_revision,
        target,
        principal,
    )


def _current_scope(provider_id: int) -> IdentityCredentialScope:
    """Read committed state in an independent, non-writing session."""
    with Session(db.engine, autoflush=False) as session:
        provider = session.execute(
            select(IdentityProvider).where(
                IdentityProvider.id == provider_id,
                IdentityProvider.enabled.is_(True),
            )
        ).scalar_one_or_none()
        if provider is None:
            raise _deny()
        return scope_for_provider(provider)


@dataclass(frozen=True, slots=True, repr=False)
class _RuntimeSelection:
    store_provider_id: int
    version: int
    role_id: str
    secret_id_file: str


def _positive(value: str) -> int:
    if not value.isascii() or not value.isdigit() or len(value) > 10:
        raise _deny()
    result = int(value)
    if not 1 <= result <= 2_147_483_647:
        raise _deny()
    return result


def _selection(scope: IdentityCredentialScope) -> _RuntimeSelection:
    prefix = f'KAORI_IDP_{scope.provider_id}_'
    if os.getenv(prefix + 'CREDENTIAL_SOURCE') != 'openbao':
        raise _deny()
    role_id = os.getenv(prefix + 'OPENBAO_ROLE_ID', '')
    path = os.getenv(prefix + 'OPENBAO_SECRET_ID_FILE', '')
    if not role_id or len(role_id) > 255 or any(not char.isprintable() or char.isspace() for char in role_id):
        raise _deny()
    if path != f'/run/kaori/identity-openbao/{scope.provider_id}/secret-id':
        raise _deny()
    return _RuntimeSelection(
        _positive(os.getenv(prefix + 'OPENBAO_PROVIDER_ID', '')),
        _positive(os.getenv(prefix + 'OPENBAO_VERSION', '')),
        role_id,
        path,
    )


def resolve_service_credential(scope: IdentityCredentialScope) -> IdentityServiceCredential:
    """Require exact committed scope, pinned native version and dedicated role.

    This candidate is deliberately not a caller-facing authorization API.
    The adapter and existing authentication proof fence separately admit use.
    """
    try:
        if _current_scope(scope.provider_id) != scope:
            raise _deny()
        selection = _selection(scope)
        if not has_app_context():
            raise _deny()
        provider = current_app.extensions.get(IDENTITY_CREDENTIAL_RESOLVER_EXTENSION)
        if not callable(provider):
            raise _deny()
        resolve = cast(Callable[[IdentityCredentialScope, _RuntimeSelection], IdentityServiceCredential], provider)
        material = resolve(scope, selection)
        if not isinstance(material, IdentityServiceCredential):
            raise _deny()
        if _current_scope(scope.provider_id) != scope or _selection(scope) != selection:
            raise _deny()
        return material
    except Exception:
        raise _deny() from None
