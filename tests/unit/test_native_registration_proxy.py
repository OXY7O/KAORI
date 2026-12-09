"""Bounded native registration Proxy candidate contract (#5959)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
import requests

from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration as native

_CLUSTER = '12345678-1234-4234-9234-123456789abc'


def _health():
    return {'initialized': True, 'sealed': False, 'standby': False, 'version': '2.7.3', 'cluster_id': _CLUSTER}


def _token():
    return {
        'policies': [native.REGISTRATION_POLICY],
        'identity_policies': [],
        'path': f'auth/{native.REGISTRATION_AUTH_MOUNT}/login',
        'type': 'service',
        'renewable': True,
        'creation_ttl': 300,
        'explicit_max_ttl': 900,
        'ttl': 299,
    }


def _response(data, status=200):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status_code = status
    response.iter_content.return_value = [json.dumps(data).encode()]
    return response


def _session(monkeypatch, responses):
    session = MagicMock()
    session.__enter__.return_value = session
    session.get.side_effect = responses
    monkeypatch.setattr(native.requests, 'Session', lambda: session)
    return session


def test_exact_proxy_observation_never_supplies_or_returns_token(monkeypatch):
    session = _session(
        monkeypatch,
        [
            _response(_health()),
            _response({'data': _token()}),
            _response(_health()),
        ],
    )
    assert native.verify_native_registration_proxy(_CLUSTER) is None
    assert session.trust_env is False
    assert [call.args[0] for call in session.get.call_args_list] == [
        native.PROXY_ORIGIN + '/v1/sys/health',
        native.PROXY_ORIGIN + '/v1/auth/token/lookup-self',
        native.PROXY_ORIGIN + '/v1/sys/health',
    ]
    for call in session.get.call_args_list:
        assert call.kwargs['headers'] == {'Accept': 'application/json', 'X-Vault-Request': 'true'}
        assert call.kwargs['allow_redirects'] is False
        assert call.kwargs['stream'] is True
    session.post.assert_not_called()


@pytest.mark.parametrize(
    'changes',
    [
        {'cluster_id': 'wrong'},
        {'version': '2.7.4'},
        {'sealed': True},
        {'standby': True},
        {'performance_standby': True},
        {'initialized': False},
    ],
)
def test_wrong_cluster_or_health_denied_before_lookup(monkeypatch, changes):
    session = _session(monkeypatch, [_response({**_health(), **changes})])
    with pytest.raises(ValueError, match='not qualified'):
        native.verify_native_registration_proxy(_CLUSTER)
    assert session.get.call_count == 1


@pytest.mark.parametrize(
    'changes',
    [
        {'policies': ['root']},
        {'policies': ['default', native.REGISTRATION_POLICY]},
        {'identity_policies': ['extra']},
        {'path': 'auth/approle/login'},
        {'type': 'batch'},
        {'renewable': False},
        {'ttl': 0},
        {'ttl': True},
        {'ttl': 901},
        {'creation_ttl': 301},
        {'explicit_max_ttl': 0},
    ],
)
def test_inexact_native_identity_fails_without_fallback(monkeypatch, changes):
    session = _session(
        monkeypatch,
        [
            _response(_health()),
            _response({'data': {**_token(), **changes}}),
        ],
    )
    with pytest.raises(ValueError, match='not qualified'):
        native.verify_native_registration_proxy(_CLUSTER)
    assert session.get.call_count == 2


@pytest.mark.parametrize('failure', [301, 403, 503])
def test_unavailable_or_redirected_proxy_denies(monkeypatch, failure):
    session = _session(monkeypatch, [_response({'secret': 'private'}, failure)])
    with pytest.raises(ValueError, match='not qualified') as exc:
        native.verify_native_registration_proxy(_CLUSTER)
    assert 'private' not in str(exc.value)
    assert session.get.call_count == 1


def test_network_failure_denies_without_direct_login(monkeypatch):
    session = _session(monkeypatch, [requests.ConnectionError('private')])
    with pytest.raises(ValueError, match='not qualified') as exc:
        native.verify_native_registration_proxy(_CLUSTER)
    assert 'private' not in str(exc.value)
    assert session.get.call_count == 1


def test_cluster_change_after_lookup_denies(monkeypatch):
    _session(
        monkeypatch,
        [
            _response(_health()),
            _response({'data': _token()}),
            _response({**_health(), 'cluster_id': 'wrong'}),
        ],
    )
    with pytest.raises(ValueError, match='not qualified'):
        native.verify_native_registration_proxy(_CLUSTER)


def test_invalid_cluster_rejected_before_network(monkeypatch):
    session = _session(monkeypatch, [])
    with pytest.raises(ValueError, match='not qualified'):
        native.verify_native_registration_proxy('not-a-uuid')
    session.get.assert_not_called()


def test_oversized_response_denied(monkeypatch):
    response = _response({})
    response.iter_content.return_value = [b'x' * 262_145]
    _session(monkeypatch, [response])
    with pytest.raises(ValueError, match='not qualified'):
        native.verify_native_registration_proxy(_CLUSTER)
