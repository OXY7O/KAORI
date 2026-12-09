"""Regression for fixed bootstrap resources; provider operations mocked (#5576)."""

from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap


def test_empty_plan_only_creates_reviewed_objects(monkeypatch):
    monkeypatch.setattr(bootstrap, '_verify_internal_audit', Mock())
    monkeypatch.setattr(bootstrap, '_read_metadata', lambda *args: {})
    monkeypatch.setattr(bootstrap, '_data', lambda *args: None)
    pending = bootstrap._plan(Mock(), 'fixture')
    assert len(pending) == len(bootstrap.KV_MOUNTS) + len(bootstrap.AUTH_MOUNTS) + len(bootstrap.POLICIES) + len(
        bootstrap.ROLES
    )
    assert {path for path, _ in pending} == (
        {f'/v1/sys/mounts/{name}' for name in bootstrap.KV_MOUNTS}
        | {f'/v1/sys/auth/{name}' for name in bootstrap.AUTH_MOUNTS}
        | {f'/v1/sys/policies/acl/{name}' for name in bootstrap.POLICIES}
        | {f'/v1/auth/{mount}/role/{name}' for mount, name in bootstrap.ROLES}
    )
    assert all('*' not in value for value in bootstrap.POLICIES.values())


def test_existing_conflict_rejected_before_provider_write(monkeypatch):
    monkeypatch.setattr(bootstrap, '_verify_internal_audit', Mock())
    monkeypatch.setattr(
        bootstrap, '_read_metadata', lambda *args: {'kaori-config/': {'type': 'kv', 'options': {'version': '1'}}}
    )
    transport = Mock()
    with pytest.raises(SecretProviderError):
        bootstrap._plan(transport, 'fixture')
    transport._request.assert_not_called()


def test_matching_existing_native_registration_does_not_issue_secret_id(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(bootstrap, '_transport', lambda _: transport)
    monkeypatch.setattr(bootstrap, '_data', lambda *args: {'policies': ['root']})
    monkeypatch.setattr(bootstrap, '_registered', lambda _: Mock(auth_mount=bootstrap.REGISTRATION_AUTH_MOUNT))
    monkeypatch.setattr(bootstrap, '_require_native_registration_role', Mock())
    monkeypatch.setattr(bootstrap, 'verify_native_registration_values', Mock())
    monkeypatch.setattr(bootstrap, '_plan', lambda *args: [])
    monkeypatch.setattr(bootstrap, 'verify_registered_internal', lambda _: 12)
    assert bootstrap.apply_bootstrap('fixture', 'token', native_proxy=True) == (12, 0)
    transport._request.assert_not_called()


def test_existing_registration_missing_objects_fails_closed(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(bootstrap, '_transport', lambda _: transport)
    monkeypatch.setattr(bootstrap, '_data', lambda *args: {'policies': ['root']})
    monkeypatch.setattr(bootstrap, '_registered', lambda _: Mock(auth_mount=bootstrap.REGISTRATION_AUTH_MOUNT))
    monkeypatch.setattr(bootstrap, '_require_native_registration_role', Mock())
    monkeypatch.setattr(bootstrap, 'verify_native_registration_values', Mock())
    monkeypatch.setattr(bootstrap, '_plan', lambda *args: [('/v1/sys/mounts/kaori-config', {})])
    with pytest.raises(SecretProviderError):
        bootstrap.apply_bootstrap('fixture', 'token', native_proxy=True)
    transport._request.assert_not_called()


def test_native_registration_candidate_does_not_generate_or_persist_signer(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(bootstrap, '_transport', lambda _: transport)
    monkeypatch.setattr(bootstrap, '_data', lambda *args: {'policies': ['root']})
    monkeypatch.setattr(bootstrap, '_registered', lambda _: None)
    monkeypatch.setattr(bootstrap, '_plan', lambda *args: [])
    monkeypatch.setattr(bootstrap, '_require_current_cluster', Mock())
    monkeypatch.setattr(bootstrap, '_require_native_registration_role', Mock())
    monkeypatch.setattr(bootstrap, 'verify_native_registration_values', Mock())
    register = Mock(return_value=Mock(integration_instance_id=12))
    monkeypatch.setattr(bootstrap, 'register_native_proxy', register)
    signer = Mock(side_effect=AssertionError('must not generate signer'))
    monkeypatch.setattr(bootstrap.rsa, 'generate_private_key', signer)
    assert bootstrap.apply_bootstrap('fixture', 'root-fixture', native_proxy=True) == (12, 0)
    values = register.call_args.args[0]
    assert values.auth_mount == bootstrap.REGISTRATION_AUTH_MOUNT
    assert values.role_id == bootstrap.REGISTRATION_PROXY_ROLE
    assert values.secret_id == ''
    assert values.ownership == 'internal'
    signer.assert_not_called()
    transport._request.assert_not_called()


def test_native_registration_denies_before_writes_when_proxy_unqualified(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(bootstrap, '_transport', lambda _: transport)
    monkeypatch.setattr(bootstrap, '_data', lambda *args: {'policies': ['root']})
    monkeypatch.setattr(bootstrap, '_registered', lambda _: None)
    monkeypatch.setattr(bootstrap, '_require_native_registration_role', Mock())
    monkeypatch.setattr(bootstrap, 'verify_native_registration_values', Mock(side_effect=SecretProviderError('denied')))
    plan = Mock()
    monkeypatch.setattr(bootstrap, '_plan', plan)
    with pytest.raises(SecretProviderError):
        bootstrap.apply_bootstrap('fixture', 'root-fixture', native_proxy=True)
    plan.assert_not_called()
    transport._request.assert_not_called()


def test_native_registration_has_no_direct_authentication_fallback():
    from app.integrations.secrets_management.secrets_pki.providers.openbao import service

    values = service.OpenBaoConnectionInput(
        'KAORI Internal Secret Store',
        'internal',
        bootstrap.ENDPOINT,
        'fixture',
        bootstrap.REGISTRATION_AUTH_MOUNT,
        bootstrap.REGISTRATION_PROXY_ROLE,
        '',
    )
    with pytest.raises(SecretProviderError, match='does not expose'):
        service.authenticate_connection(values)
    with pytest.raises(SecretProviderError, match='installer authority'):
        service.register_connection(values, actor_id=1)


def test_bootstrap_requires_explicit_native_proxy(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(bootstrap, '_transport', transport)
    with pytest.raises(SecretProviderError):
        bootstrap.apply_bootstrap('fixture', 'root-fixture')
    transport.assert_not_called()


def test_bootstrap_does_not_provision_legacy_registration():
    assert 'kaori-automation-approle' not in bootstrap.AUTH_MOUNTS
    assert 'kaori-registration' not in bootstrap.POLICIES
    assert all(role != 'kaori-registration' for _, role in bootstrap.ROLES)
    assert bootstrap.REGISTRATION_PROXY_ROLE == 'registration'


@pytest.mark.parametrize(
    'change',
    [
        {'token_policies': ['root']},
        {'token_no_default_policy': False},
        {'token_explicit_max_ttl': 0},
        {'token_type': 'batch'},
        {'token_period': 300},
        {'token_num_uses': 1},
        {'certificate': ''},
    ],
)
def test_native_registration_role_limits_are_exact(change):
    role = {
        'token_policies': [bootstrap.REGISTRATION_POLICY],
        'token_no_default_policy': True,
        'token_type': 'service',
        'token_ttl': 300,
        'token_max_ttl': 900,
        'token_explicit_max_ttl': 900,
        'token_period': 0,
        'token_num_uses': 0,
        'certificate': 'fixture-public-certificate',
    }
    assert bootstrap._role_matches_native_registration(role)
    assert not bootstrap._role_matches_native_registration({**role, **change})


def test_native_certificate_enrollment_is_create_only(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(bootstrap, 'registration_leaf', lambda: 'public-leaf')
    monkeypatch.setattr(bootstrap, '_transport', lambda _: transport)
    monkeypatch.setattr(bootstrap, '_registered', lambda _: None)
    monkeypatch.setattr(bootstrap, '_read_metadata', lambda *args: {})
    monkeypatch.setattr(
        bootstrap, '_data', lambda *args: {'policies': ['root']} if args[-1].endswith('lookup-self') else None
    )
    monkeypatch.setattr(bootstrap, '_require_current_cluster', Mock())
    monkeypatch.setattr(bootstrap, '_require_native_registration_role', Mock())
    write = Mock()
    monkeypatch.setattr(bootstrap, '_write', write)
    bootstrap.enroll_native_registration_proxy('fixture', 'root-fixture')
    assert write.call_count == 3
    assert write.call_args_list[1].args[-1] == {'type': 'cert'}
    assert write.call_args_list[2].args[-1]['certificate'] == 'public-leaf'
    assert write.call_args_list[2].args[-1]['token_policies'] == [bootstrap.REGISTRATION_POLICY]


def test_native_certificate_enrollment_denies_conflicting_mount(monkeypatch):
    monkeypatch.setattr(bootstrap, 'registration_leaf', lambda: 'public-leaf')
    monkeypatch.setattr(bootstrap, '_transport', lambda _: Mock())
    monkeypatch.setattr(bootstrap, '_registered', lambda _: None)
    monkeypatch.setattr(bootstrap, '_data', lambda *args: {'policies': ['root']})
    monkeypatch.setattr(bootstrap, '_read_metadata', lambda *args: {bootstrap.REGISTRATION_JWT_MOUNT + '/': {}})
    write = Mock()
    monkeypatch.setattr(bootstrap, '_write', write)
    with pytest.raises(SecretProviderError):
        bootstrap.enroll_native_registration_proxy('fixture', 'root-fixture')
    write.assert_not_called()


@pytest.mark.parametrize(
    'change',
    [
        {'tls_ca_pem': 'external-public-ca'},
        {'secret_id': 'unexpected-credential'},
        {'ownership': 'external'},
    ],
)
def test_combined_native_proxy_rejects_external_trust_and_credentials(monkeypatch, change):
    from dataclasses import replace

    from app.integrations.secrets_management.secrets_pki.providers.openbao import service

    monkeypatch.setattr(service, 'internal_provider_enabled', lambda: True)
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'openbao')
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT', bootstrap.ENDPOINT)
    monkeypatch.setenv(service.OpenBaoClient.ca_bundle_env, '/fixture/installer-ca.pem')
    observe = Mock()
    monkeypatch.setattr(service, 'verify_native_registration_proxy', observe)
    values = service.OpenBaoConnectionInput(
        'KAORI Internal Secret Store',
        'internal',
        bootstrap.ENDPOINT,
        'fixture',
        bootstrap.REGISTRATION_AUTH_MOUNT,
        bootstrap.REGISTRATION_PROXY_ROLE,
        '',
    )
    with pytest.raises(SecretProviderError, match='identity is not qualified'):
        service.verify_native_registration_values(replace(values, **change))
    observe.assert_not_called()


def test_combined_native_proxy_requires_installer_ca(monkeypatch):
    from app.integrations.secrets_management.secrets_pki.providers.openbao import service

    monkeypatch.setattr(service, 'internal_provider_enabled', lambda: True)
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'openbao')
    monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT', bootstrap.ENDPOINT)
    monkeypatch.delenv(service.OpenBaoClient.ca_bundle_env, raising=False)
    observe = Mock()
    monkeypatch.setattr(service, 'verify_native_registration_proxy', observe)
    values = service.OpenBaoConnectionInput(
        'KAORI Internal Secret Store',
        'internal',
        bootstrap.ENDPOINT,
        'fixture',
        bootstrap.REGISTRATION_AUTH_MOUNT,
        bootstrap.REGISTRATION_PROXY_ROLE,
        '',
    )
    with pytest.raises(SecretProviderError, match='identity is not qualified'):
        service.verify_native_registration_values(values)
    observe.assert_not_called()
