"""LDAP transport qualification independent of credential resolution."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse


class ExternalProviderError(RuntimeError):
    pass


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
