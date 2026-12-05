"""Shared private receipt and native accessor retirement checks for file credentials."""

from __future__ import annotations

import json
import os
import stat
from typing import Any

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao.policy_contract import (
    _policy,
    _role,
    _role_matches,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import _ROLE_PATHS, _printable
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import _RUNTIME_POLICIES


def _deny() -> ValueError:
    return ValueError('Credential retirement unqualified; preserve private receipts for reconciliation.')


def candidate_retirement_policy(scope: str) -> tuple[str, str]:
    if scope not in _ROLE_PATHS:
        raise _deny()
    role = 'auth/' + _ROLE_PATHS[scope]
    return f'kaori-runtime-{scope}-retirement-candidate', _policy(
        ('auth/token/lookup-self', ('read',)),
        (role, ('read',)),
        (role + '/secret-id', ('list',)),
        (role + '/secret-id-accessor/lookup', ('update',)),
        (role + '/secret-id-accessor/destroy', ('update',)),
    )


def verify_retirement_token(transport: KV2HTTPTransport, token: str, *, scope: str) -> None:
    if scope not in _ROLE_PATHS:
        raise _deny()
    code, response = transport._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        code != 200
        or not isinstance(data, dict)
        or data.get('policies') != [f'kaori-runtime-{scope}-retirement-candidate']
        or data.get('identity_policies') not in (None, [])
        or data.get('renewable') is not False
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= 300
    ):
        raise _deny()


def _read(fd: int, name: str) -> dict[str, Any]:
    file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(file_fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or not 0 < info.st_size <= 16384
        ):
            raise _deny()
        raw = stream.read(16385)
    value = json.loads(raw)
    if not isinstance(value, dict) or raw != (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode(
        'ascii'
    ):
        raise _deny()
    return value


def _optional(fd: int, name: str) -> dict[str, Any] | None:
    try:
        return _read(fd, name)
    except FileNotFoundError:
        return None


def _native_role(
    transport: KV2HTTPTransport,
    *,
    cluster_id: str,
    token: str,
    scope: str,
) -> None:
    _require_current_cluster(transport, cluster_id=cluster_id)
    verify_retirement_token(transport, token, scope=scope)
    code, response = transport._request('/v1/auth/' + _ROLE_PATHS[scope], token=token)
    if (
        code != 200
        or not isinstance(response.get('data'), dict)
        or not _role_matches(response['data'], _role(_RUNTIME_POLICIES[scope], report=True))
    ):
        raise _deny()


def _accessors(transport: KV2HTTPTransport, token: str, *, scope: str) -> set[str]:
    if scope not in _ROLE_PATHS:
        raise _deny()
    code, response = transport._request('/v1/auth/' + _ROLE_PATHS[scope] + '/secret-id', method='LIST', token=token)
    data = response.get('data')
    keys = data.get('keys') if isinstance(data, dict) else None
    # Never infer absence from 404, denied lookup, malformed response or a
    # failed transport. A verified active successor ensures a nonempty list.
    if code != 200 or not isinstance(keys, list) or not keys or any(not _printable(key) for key in keys):
        raise _deny()
    if len(set(keys)) != len(keys):
        raise _deny()
    return set(keys)
