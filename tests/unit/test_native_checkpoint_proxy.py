"""Native checkpoint source invariants; real Proxy qualification is separate."""

from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint as checkpoint
from scripts.devcontainer.provision_native_startup import _startup_read_scopes


def test_checkpoint_cannot_accept_arbitrary_scope(monkeypatch):
    session = Mock()
    monkeypatch.setattr(checkpoint.requests, 'Session', session)
    monkeypatch.setenv('APP_ENV', 'development')
    scopes = _startup_read_scopes(server=False)
    scopes['flask-signing'] = ('sys/policies/acl/root', lambda x: x)
    with pytest.raises(ValueError):
        checkpoint.compare_material(
            '12345678-1234-4234-9234-123456789abc', scopes, dict.fromkeys(scopes, 1), dict.fromkeys(scopes, None)
        )
    session.assert_not_called()


def test_external_checkpoint_scope_requires_independent_database_authority():
    from app.security.runtime_connection_material import (
        RuntimeConnectionMaterialError,
        external_database_identity,
        external_database_payload,
        parse_external_database_url,
    )
    from scripts.devcontainer.provision_native_startup import _startup_read_scopes

    url = 'postgresql://runtime_login:synthetic@db.invalid/appdb?sslmode=verify-full&sslrootcert=/ca.pem'
    system_id = '7450000000000000001'
    identity = external_database_identity(parse_external_database_url(url))
    payload = external_database_payload(url, expected_system_id=system_id)
    authority = {'system_identifier': system_id, 'identities': (identity, identity, identity)}
    scopes = _startup_read_scopes(server=True, external_authority=authority)
    bundled = _startup_read_scopes(server=True)
    assert {key: value[0] for key, value in scopes.items()} == {key: value[0] for key, value in bundled.items()}
    qualify = scopes['postgresql-runtime'][1]
    assert qualify(payload) == payload['DATABASE_URL']
    with pytest.raises(RuntimeConnectionMaterialError):
        qualify({**payload, 'system_identifier': '7450000000000000002'})


@pytest.mark.parametrize('scenario', ['missing-authority', 'wrong-scope', 'wrong-identity'])
def test_external_checkpoint_rejects_unqualified_authority_before_proxy_read(monkeypatch, scenario):
    from app.security.runtime_connection_material import (
        RuntimeConnectionMaterialError,
        external_database_identity,
        external_database_payload,
        parse_external_database_url,
    )
    from scripts.devcontainer import provision_native_startup as startup

    cluster = '12345678-1234-4234-9234-123456789abc'
    url = 'postgresql://runtime_login:synthetic@db.invalid/appdb?sslmode=verify-full&sslrootcert=/ca.pem'
    system_id = '7450000000000000001'
    identity = external_database_identity(parse_external_database_url(url))
    authority = {'system_identifier': system_id, 'identities': (identity, identity, identity)}
    scopes = startup._startup_read_scopes(server=True, external_authority=authority)
    expected = dict.fromkeys(scopes, None)
    if scenario == 'wrong-scope':
        scopes['postgresql-runtime'] = ('sys/policies/acl/root', lambda value: value)
    if scenario == 'wrong-identity':
        wrong = (*identity[:3], 'other_login', identity[4])
        authority = {'system_identifier': system_id, 'identities': (wrong, identity, identity)}
        payload = external_database_payload(url, expected_system_id=system_id)
        with pytest.raises(RuntimeConnectionMaterialError):
            startup._startup_read_scopes(server=True, external_authority=authority)['postgresql-runtime'][1](payload)
        return
    reader = Mock(
        return_value=authority, side_effect=ValueError('missing') if scenario == 'missing-authority' else None
    )
    session = Mock()
    monkeypatch.setattr(startup, '_read_external_authority', reader)
    monkeypatch.setattr(checkpoint.requests, 'Session', session)
    with pytest.raises(ValueError):
        checkpoint.compare_material(cluster, scopes, dict.fromkeys(scopes, 1), expected, external_source='a' * 40)
    reader.assert_called_once_with(cluster, 'a' * 40)
    session.assert_not_called()
