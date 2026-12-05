from __future__ import annotations

import base64
import os
import ssl
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from flask import current_app, has_app_context
from ldap3 import ALL, BASE, SUBTREE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars

from app.access.authentication.identity_provider.credential_source import (
    IdentityCredentialUnavailable,
    credential_source,
    database_service_secret,
    provider_owned_secret,
)
from app.access.authentication.identity_provider.directory import ExternalIdentity
from app.models import IdentityProvider
from app.security.public_ca import validate_public_ca


class ExternalProviderError(RuntimeError):
    pass


# Keep the carried, public registration form material below Flask's form-field limit.
LDAP_CA_MAX_BYTES = 128 * 1024


def qualified_ldap_ca(mode: object, value: object) -> str | None:
    """Resolve exact per-provider trust; never read an environment CA or a path."""
    if mode == 'system' and value in (None, ''):
        return None
    if mode != 'custom' or not isinstance(value, str):
        raise ExternalProviderError('LDAP TLS trust configuration is invalid.')
    try:
        normalized = value.replace('\r\n', '\n').strip() + '\n'
        material = normalized.encode('ascii')
        if len(material) > LDAP_CA_MAX_BYTES:
            raise ValueError('CA bundle exceeds the form limit.')
        validate_public_ca(material, label='LDAP CA bundle')
    except (UnicodeError, ValueError):
        raise ExternalProviderError(
            'LDAP CA bundle must contain valid public PEM CA certificates (up to 128 KiB).'
        ) from None
    return normalized


@dataclass(frozen=True, slots=True)
class LdapTransport:
    host: str
    port: int
    use_ssl: bool
    start_tls: bool


def resolve_ldap_transport(
    server_uri: str | None,
    tls_mode: str | None,
    *,
    allow_plaintext: bool = False,
) -> LdapTransport:
    uri = str(server_uri or '').strip()
    if not uri:
        raise ExternalProviderError('LDAP server URI is not configured.')

    parsed = urlparse(uri if '://' in uri else f'ldap://{uri}')
    if parsed.scheme not in {'ldap', 'ldaps'} or not parsed.hostname:
        raise ExternalProviderError('LDAP server URI must use ldap:// or ldaps:// and include a host.')
    if parsed.username is not None or parsed.password is not None:
        raise ExternalProviderError('LDAP server URI must not embed credentials.')
    if parsed.path not in {'', '/'} or parsed.params or parsed.query or parsed.fragment:
        raise ExternalProviderError('LDAP server URI must contain only the scheme, host, and optional port.')
    try:
        port = parsed.port
    except ValueError as exc:
        raise ExternalProviderError('LDAP server URI contains an invalid port.') from exc

    mode = str(tls_mode or 'ldaps').strip().lower()
    if mode not in {'ldaps', 'starttls', 'plain'}:
        raise ExternalProviderError('LDAP TLS mode must be ldaps, starttls, or plain.')
    if mode == 'ldaps' and parsed.scheme != 'ldaps':
        raise ExternalProviderError('LDAPS mode requires an ldaps:// server URI.')
    if mode in {'starttls', 'plain'} and parsed.scheme != 'ldap':
        raise ExternalProviderError(f'{mode.title()} mode requires an ldap:// server URI.')
    if mode == 'plain' and not allow_plaintext:
        raise ExternalProviderError('Plain LDAP transport is disabled by KAORI configuration.')

    use_ssl = mode == 'ldaps'
    return LdapTransport(
        host=parsed.hostname,
        port=port or (636 if use_ssl else 389),
        use_ssl=use_ssl,
        start_tls=mode == 'starttls',
    )


def _attribute_value(entry: Any, attribute: str) -> Any:
    value = getattr(entry, attribute, None)
    return value.value if value is not None else None


def _stable_subject(value: Any) -> str:
    if value is None:
        raise ExternalProviderError('LDAP result is missing the configured stable identity attribute.')
    if isinstance(value, bytes):
        return base64.urlsafe_b64encode(value).decode('ascii').rstrip('=')
    return str(value)


class LdapDirectoryClient:
    def __init__(self, config: IdentityProvider, *, allow_plaintext: bool | None = None):
        if config.adapter_key != 'ldap':
            raise ExternalProviderError('Identity provider does not use the LDAP adapter.')
        self.provider = config
        self.config = dict(config.configuration_json or {})
        self.allow_plaintext = (
            bool(current_app.config.get('AUTH_LDAP_ALLOW_PLAINTEXT', False))
            if allow_plaintext is None and has_app_context()
            else bool(allow_plaintext)
        )
        self.transport = resolve_ldap_transport(
            self._text('server_uri'),
            self._text('tls_mode') or 'ldaps',
            allow_plaintext=self.allow_plaintext,
        )

    def _text(self, key: str, default: str | None = None) -> str | None:
        value = str(self.config.get(key) or default or '').strip()
        return value or None

    def _timeout_seconds(self) -> int:
        try:
            value = int(self.config.get('connect_timeout_seconds') or 5)
        except (TypeError, ValueError):
            value = 5
        return max(2, min(value, 30))

    def _server(self) -> Server:
        tls = None
        if self.transport.use_ssl or self.transport.start_tls:
            ca_bundle = qualified_ldap_ca(self.config.get('tls_trust_mode', 'system'), self.config.get('tls_ca_pem'))
            tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_data=ca_bundle)
        return Server(
            self.transport.host,
            port=self.transport.port,
            use_ssl=self.transport.use_ssl,
            tls=tls,
            get_info=ALL,
            connect_timeout=self._timeout_seconds(),
        )

    def _new_connection(self, *, user: str | None, password: str | None) -> Connection:
        return Connection(
            self._server(),
            user=user or None,
            password=password or None,
            auto_bind=False,
            auto_referrals=False,
            receive_timeout=self._timeout_seconds(),
        )

    def _open_and_secure(self, connection: Connection) -> None:
        # ldap3.Connection.open() returns None after a successful socket open.
        # Use its actual connection state, not the return value, to avoid
        # rejecting valid LDAPS connections before the bind is attempted.
        connection.open()
        if connection.closed:
            raise ExternalProviderError('LDAP connection could not be opened.')
        if self.transport.start_tls and not connection.start_tls():
            raise ExternalProviderError('LDAP StartTLS negotiation failed.')

    def _bound_connection(self, *, user: str | None, password: str | None, allow_referrals: bool = True) -> Connection:
        connection = self._new_connection(user=user, password=password)
        if not allow_referrals:
            connection.auto_referrals = False
        try:
            self._open_and_secure(connection)
            if not connection.bind():
                raise ExternalProviderError('LDAP bind failed.')
            return connection
        except LDAPException as exc:
            connection.unbind()
            raise ExternalProviderError('LDAP connection or bind failed.') from exc
        except ExternalProviderError:
            connection.unbind()
            raise

    def _service_connection(self) -> Connection:
        source = credential_source(self.provider)
        if source == 'database':
            if not (self.transport.use_ssl or self.transport.start_tls) or not self._text('bind_dn'):
                raise ExternalProviderError('Secured LDAP service principal required.')
            if self.config != dict(self.provider.configuration_json or {}):
                raise ExternalProviderError('Identity provider configuration changed.')
            try:
                password = database_service_secret(self.provider)
            except IdentityCredentialUnavailable:
                raise ExternalProviderError('Identity provider service credential is unavailable.') from None
            return self._bound_connection(user=self._text('bind_dn'), password=password, allow_referrals=False)
        if source == 'openbao':
            if self.config != dict(self.provider.configuration_json or {}):
                raise ExternalProviderError('Identity provider configuration changed.')
            try:
                password = provider_owned_secret(self.provider)
            except IdentityCredentialUnavailable:
                raise ExternalProviderError('Identity provider service credential is unavailable.') from None
            return self._bound_connection(user=self._text('bind_dn'), password=password, allow_referrals=False)
        if source != 'env':
            raise ExternalProviderError('Unsupported identity provider credential source.')
        secret_name = self._text('bind_password_env') or ''
        password = os.getenv(secret_name, '') if secret_name else ''
        bind_dn = self._text('bind_dn')
        if bind_dn and not password:
            raise ExternalProviderError(f'LDAP bind secret environment variable {secret_name or "<unset>"} is missing.')
        return self._bound_connection(user=bind_dn, password=password)

    def validate_supplied_service_secret(self, secret: str) -> None:
        """Isolated publication preflight; never follow service-bind referrals."""
        if self.allow_plaintext or not self._text('bind_dn') or not secret:
            raise ExternalProviderError('Secured LDAP service principal required.')
        connection = self._bound_connection(user=self._text('bind_dn'), password=secret, allow_referrals=False)
        connection.unbind()

    def validate(self) -> None:
        connection = self._service_connection()
        connection.unbind()

    def search(self, query: str, *, limit: int = 20) -> list[ExternalIdentity]:
        normalized = query.strip()
        if len(normalized) < 2:
            return []
        escaped = escape_filter_chars(normalized)
        username_attribute = self._text('username_attribute', 'sAMAccountName') or 'sAMAccountName'
        email_attribute = self._text('email_attribute', 'mail') or 'mail'
        display_name_attribute = self._text('display_name_attribute', 'displayName') or 'displayName'
        stable_id_attribute = self._text('stable_id_attribute', 'objectGUID') or 'objectGUID'
        template = self._text('user_filter') or (
            '(|({username_attribute}=*{query}*)({email_attribute}=*{query}*)({display_name_attribute}=*{query}*))'
        )
        try:
            search_filter = template.format(
                query=escaped,
                username_attribute=username_attribute,
                email_attribute=email_attribute,
                display_name_attribute=display_name_attribute,
            )
        except (KeyError, ValueError) as exc:
            raise ExternalProviderError('LDAP user search filter contains unsupported placeholders.') from exc

        attributes = sorted({username_attribute, email_attribute, display_name_attribute, stable_id_attribute})
        connection = self._service_connection()
        try:
            ok = connection.search(
                search_base=self._text('base_dn') or '',
                search_filter=search_filter,
                search_scope=SUBTREE,
                attributes=attributes,
                size_limit=min(max(limit, 1), 50),
            )
            if not ok and connection.result.get('description') not in {'success', 'sizeLimitExceeded'}:
                raise ExternalProviderError('LDAP directory search failed.')
            identities: list[ExternalIdentity] = []
            for entry in connection.entries:
                username = _attribute_value(entry, username_attribute)
                if not username:
                    continue
                identities.append(
                    ExternalIdentity(
                        subject=_stable_subject(_attribute_value(entry, stable_id_attribute)),
                        username=str(username),
                        email=str(_attribute_value(entry, email_attribute) or '') or None,
                        display_name=str(_attribute_value(entry, display_name_attribute) or '') or None,
                        distinguished_name=str(entry.entry_dn),
                    )
                )
            return identities
        finally:
            connection.unbind()

    def authenticate(self, distinguished_name: str, password: str) -> bool:
        if not distinguished_name or not password:
            return False
        connection = self._new_connection(user=distinguished_name, password=password)
        try:
            self._open_and_secure(connection)
            if connection.bind():
                return True
            description = str(connection.result.get('description') or '')
            if description == 'invalidCredentials':
                return False
            raise ExternalProviderError('LDAP user bind failed because the provider is unavailable.')
        except LDAPException as exc:
            raise ExternalProviderError('LDAP connection or bind failed.') from exc
        finally:
            connection.unbind()

    def reauthenticate_linked_identity(self, distinguished_name: str, password: str, subject: str) -> bool:
        """Strict user bind and stable identity readback on the same secured connection."""
        if not (self.transport.use_ssl or self.transport.start_tls):
            raise ExternalProviderError('Strict LDAP reauthentication requires verified TLS.')
        if not distinguished_name or not password or not subject:
            return False
        attribute = self._text('stable_id_attribute', 'objectGUID') or 'objectGUID'
        try:
            connection = self._new_connection(user=distinguished_name, password=password)
        except LDAPException as exc:
            raise ExternalProviderError('LDAP reauthentication is unavailable.') from exc
        # Never follow an LDAP referral to a different credential authority.
        connection.auto_referrals = False
        try:
            self._open_and_secure(connection)
            if not connection.bind():
                if connection.result.get('description') == 'invalidCredentials':
                    return False
                raise ExternalProviderError('LDAP reauthentication is unavailable.')
            if (
                not connection.search(
                    search_base=distinguished_name,
                    search_filter='(objectClass=*)',
                    search_scope=BASE,
                    attributes=[attribute],
                    size_limit=1,
                )
                or len(connection.entries) != 1
            ):
                raise ExternalProviderError('LDAP stable identity readback is unavailable.')
            return _stable_subject(_attribute_value(connection.entries[0], attribute)) == subject
        except LDAPException as exc:
            raise ExternalProviderError('LDAP reauthentication is unavailable.') from exc
        finally:
            connection.unbind()
