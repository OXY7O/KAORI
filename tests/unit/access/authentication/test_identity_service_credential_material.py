"""Identity provider service credential scope isolation (#5611)."""

from dataclasses import replace

import pytest

from app.access.authentication.identity_provider.credential_material import (
    IdentityCredentialScope,
    qualify_identity_service_credential,
)
from app.access.authentication.identity_provider.credential_source import IdentityCredentialUnavailable


def _scope(adapter: str = 'ldap') -> IdentityCredentialScope:
    return IdentityCredentialScope(17, 'synthetic-provider', adapter, 4, 'synthetic-target', 'synthetic-principal')


def _payload(scope: IdentityCredentialScope) -> dict[str, object]:
    return {
        'schema': scope.schema,
        'provider_id': scope.provider_id,
        'instance_key': scope.instance_key,
        'adapter_key': scope.adapter_key,
        'authentication_revision': scope.authentication_revision,
        'target': scope.target,
        'principal': scope.principal,
        'secret': ' synthetic secret ',
    }


@pytest.mark.parametrize('adapter', ['ldap', 'google_oidc', 'github_oauth2'])
def test_literal_material_and_exact_path(adapter: str) -> None:
    scope = _scope(adapter)
    pair = qualify_identity_service_credential(_payload(scope), scope=scope)
    assert pair.secret == ' synthetic secret '
    assert 'synthetic' not in repr(pair)
    assert scope.data_path == f'kaori-config/data/identity-providers/{adapter}/17'
    assert scope.metadata_path == f'kaori-config/metadata/identity-providers/{adapter}/17'


@pytest.mark.parametrize(
    'field,value',
    [
        ('schema', 'wrong-schema'),
        ('provider_id', 18),
        ('provider_id', True),
        ('instance_key', 'other-provider'),
        ('adapter_key', 'github_oauth2'),
        ('authentication_revision', 3),
        ('authentication_revision', '4'),
        ('target', 'other-target'),
        ('principal', 'other-principal'),
        ('secret', None),
        ('secret', ''),
        ('secret', ' '),
        ('secret', 'a\nb'),
        ('secret', 'x' * 4097),
    ],
)
def test_mismatched_binding_or_material_denied(field: str, value: object) -> None:
    scope = _scope()
    payload = _payload(scope)
    payload[field] = value
    with pytest.raises(IdentityCredentialUnavailable, match='unqualified'):
        qualify_identity_service_credential(payload, scope=scope)


def test_cross_provider_and_extra_or_missing_fields_denied() -> None:
    scope = _scope('google_oidc')
    for payload in (
        _payload(_scope('github_oauth2')),
        {**_payload(scope), 'extra': 'synthetic'},
        {key: value for key, value in _payload(scope).items() if key != 'secret'},
    ):
        with pytest.raises(IdentityCredentialUnavailable):
            qualify_identity_service_credential(payload, scope=scope)


@pytest.mark.parametrize(
    'changes',
    [
        {'provider_id': 0},
        {'provider_id': True},
        {'instance_key': '../other'},
        {'adapter_key': 'local'},
        {'authentication_revision': 0},
        {'target': ''},
        {'principal': 'invalid\nprincipal'},
    ],
)
def test_invalid_or_unpersisted_scope_denied(changes: dict[str, object]) -> None:
    with pytest.raises(IdentityCredentialUnavailable):
        replace(_scope(), **changes)
