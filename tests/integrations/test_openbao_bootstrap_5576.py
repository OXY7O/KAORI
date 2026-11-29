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
    assert len(pending) == len(bootstrap.KV_MOUNTS) + len(bootstrap.AUTH_MOUNTS) + len(bootstrap.POLICIES) + len(bootstrap.ROLES)
    assert {path for path, _ in pending} == (
        {f'/v1/sys/mounts/{name}' for name in bootstrap.KV_MOUNTS}
        | {f'/v1/sys/auth/{name}' for name in bootstrap.AUTH_MOUNTS}
        | {f'/v1/sys/policies/acl/{name}' for name in bootstrap.POLICIES}
        | {f'/v1/auth/{mount}/role/{name}' for mount, name in bootstrap.ROLES}
    )
    assert all('*' not in value for value in bootstrap.POLICIES.values())


def test_existing_conflict_rejected_before_provider_write(monkeypatch):
    monkeypatch.setattr(bootstrap, '_verify_internal_audit', Mock())
    monkeypatch.setattr(bootstrap, '_read_metadata', lambda *args: {'kaori-config/': {'type': 'kv', 'options': {'version': '1'}}})
    transport = Mock()
    with pytest.raises(SecretProviderError):
        bootstrap._plan(transport, 'fixture')
    transport._request.assert_not_called()


def test_matching_existing_registration_does_not_issue_secret_id(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(bootstrap, '_transport', lambda _: transport)
    monkeypatch.setattr(bootstrap, '_data', lambda *args: {'policies': ['root']})
    monkeypatch.setattr(bootstrap, '_registered', lambda _: Mock())
    monkeypatch.setattr(bootstrap, '_plan', lambda *args: [])
    monkeypatch.setattr(bootstrap, 'verify_registered_internal', lambda _: 12)
    assert bootstrap.apply_bootstrap('fixture', 'token') == (12, 0)
    transport._request.assert_not_called()


def test_existing_registration_missing_objects_fails_closed(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(bootstrap, '_transport', lambda _: transport)
    monkeypatch.setattr(bootstrap, '_data', lambda *args: {'policies': ['root']})
    monkeypatch.setattr(bootstrap, '_registered', lambda _: Mock())
    monkeypatch.setattr(bootstrap, '_plan', lambda *args: [('/v1/sys/mounts/kaori-config', {})])
    with pytest.raises(SecretProviderError):
        bootstrap.apply_bootstrap('fixture', 'token')
    transport._request.assert_not_called()
