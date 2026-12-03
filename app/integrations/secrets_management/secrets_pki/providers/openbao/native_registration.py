"""Read-only candidate registration observation through the private native Proxy.

The installer owns the network namespace, certificate delivery and policy
enrollment. Observation alone does not authorize registration or root retirement.
"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import requests

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError

PROXY_ORIGIN = 'http://127.0.0.1:8100'
REGISTRATION_POLICY = 'kaori-registration-native'
REGISTRATION_AUTH_MOUNT = 'kaori-registration-cert'
REGISTRATION_ROLE = 'registration'
TOKEN_TTL = 300
TOKEN_MAX_TTL = 900
_MAX_BODY = 262_144
_HEALTH = '/v1/sys/health'
_LOOKUP = '/v1/auth/token/lookup-self'


def _deny() -> SecretProviderError:
    return SecretProviderError('Native registration Proxy observation was not qualified.')


def _read(session: requests.Session, path: str) -> dict[str, Any]:
    if path not in (_HEALTH, _LOOKUP):
        raise _deny()
    try:
        with session.get(
            PROXY_ORIGIN + path,
            headers={'Accept': 'application/json', 'X-Vault-Request': 'true'},
            timeout=5, allow_redirects=False, stream=True,
        ) as response:
            if response.status_code != 200:
                raise _deny()
            content = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                content.extend(chunk)
                if len(content) > _MAX_BODY:
                    raise _deny()
            result = json.loads(content)
    except (requests.RequestException, ValueError):
        raise _deny() from None
    if not isinstance(result, dict):
        raise _deny()
    return result


def _require_health(data: dict[str, Any], cluster_id: str) -> None:
    if (
        data.get('initialized') is not True
        or data.get('sealed') is not False
        or data.get('standby') is not False
        or data.get('performance_standby', False) is not False
        or data.get('version') != '2.7.3'
        or data.get('cluster_id') != cluster_id
    ):
        raise _deny()


def _require_token(data: object) -> None:
    if not isinstance(data, dict) or (
        data.get('policies') != [REGISTRATION_POLICY]
        or data.get('identity_policies') not in (None, [])
        or data.get('path') != f'auth/{REGISTRATION_AUTH_MOUNT}/login'
        or data.get('type') != 'service'
        or data.get('renewable') is not True
        or type(data.get('creation_ttl')) is not int
        or data.get('creation_ttl') != TOKEN_TTL
        or type(data.get('explicit_max_ttl')) is not int
        or data.get('explicit_max_ttl') != TOKEN_MAX_TTL
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= TOKEN_MAX_TTL
    ):
        raise _deny()


def verify_native_registration_proxy(cluster_id: str) -> None:
    """Observe an exact cluster and bounded native identity; return no credential."""
    try:
        if str(UUID(cluster_id)) != cluster_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise _deny() from None
    with requests.Session() as session:
        # Never use ambient proxies, netrc or application auth.
        session.trust_env = False
        _require_health(_read(session, _HEALTH), cluster_id)
        _require_token(_read(session, _LOOKUP).get('data'))
        _require_health(_read(session, _HEALTH), cluster_id)
