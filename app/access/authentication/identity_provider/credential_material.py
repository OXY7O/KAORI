"""Candidate identity-provider service credential scope (#5611).

Pure material qualification, not native authorization or authentication.
The caller must independently establish the current persisted provider and
deployment identity and qualify the native exact-version access boundary.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.access.authentication.identity_provider.credential_source import IdentityCredentialUnavailable

_ADAPTER_SCHEMAS = {
    'ldap': 'kaori.secrets.kv2.ldap_bind_password.v1',
    'google_oidc': 'kaori.secrets.kv2.google_oidc_client_secret.v1',
    'github_oauth2': 'kaori.secrets.kv2.github_oauth_client_secret.v1',
}
_KEY_PATTERN = re.compile(r'[a-z0-9][a-z0-9_-]{0,79}')


def _deny() -> IdentityCredentialUnavailable:
    return IdentityCredentialUnavailable('Identity provider service credential scope or material is unqualified.')


@dataclass(frozen=True, slots=True, repr=False)
class IdentityCredentialScope:
    provider_id: int
    instance_key: str
    adapter_key: str
    authentication_revision: int
    target: str
    principal: str

    def __post_init__(self) -> None:
        if (
            type(self.provider_id) is not int
            or self.provider_id <= 0
            or type(self.authentication_revision) is not int
            or self.authentication_revision <= 0
            or type(self.instance_key) is not str
            or not _KEY_PATTERN.fullmatch(self.instance_key)
            or type(self.adapter_key) is not str
            or self.adapter_key not in _ADAPTER_SCHEMAS
            or not _binding_text(self.target)
            or not _binding_text(self.principal)
        ):
            raise _deny()

    @property
    def schema(self) -> str:
        return _ADAPTER_SCHEMAS[self.adapter_key]

    @property
    def data_path(self) -> str:
        return f'kaori-config/data/identity-providers/{self.adapter_key}/{self.provider_id}'

    @property
    def metadata_path(self) -> str:
        return f'kaori-config/metadata/identity-providers/{self.adapter_key}/{self.provider_id}'


def _binding_text(value: object) -> bool:
    return (
        type(value) is str
        and 1 <= len(value) <= 2048
        and value == value.strip()
        and all(char.isprintable() for char in value)
    )


@dataclass(frozen=True, slots=True, repr=False)
class IdentityServiceCredential:
    """Memory-only service secret; never serialize, persist or log."""

    secret: str = field(repr=False)


def qualify_identity_service_credential(
    payload: object, *, scope: IdentityCredentialScope
) -> IdentityServiceCredential:
    expected = {
        'schema': scope.schema,
        'provider_id': scope.provider_id,
        'instance_key': scope.instance_key,
        'adapter_key': scope.adapter_key,
        'authentication_revision': scope.authentication_revision,
        'target': scope.target,
        'principal': scope.principal,
    }
    if type(payload) is not dict or set(payload) != {*expected, 'secret'}:
        raise _deny()
    if any(type(payload[key]) is not type(value) or payload[key] != value for key, value in expected.items()):
        raise _deny()
    secret = payload['secret']
    # Preserve literal passwords and client secrets, including printable
    # whitespace and Unicode. Never trim or infer a replacement value.
    if type(secret) is not str or not 1 <= len(secret) <= 4096 or not secret.strip():
        raise _deny()
    if any(not char.isprintable() for char in secret):
        raise _deny()
    return IdentityServiceCredential(secret)
