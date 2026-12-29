"""Tokenless, exact public issuer inspection through separate native purpose proxies.

The installer must independently qualify and isolate both proxies before the
managed workflow may be enabled. Never reuse registration or checkpoint auth.
No sign, token creation, material read, root recovery or arbitrary HTTP path.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import requests

from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    TransitIssuerObservation,
    qualify_transit_public_key,
    valid_transit_binding,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration as native

_ORIGINS = {'owner': 'http://127.0.0.1:8102', 'checker': 'http://127.0.0.1:8103'}
_KEY_PATH = 'kaori-x300-issuer/keys/kubespray-issuer'
_PATHS = frozenset(('sys/health', 'auth/token/lookup-self', _KEY_PATH))


def _deny() -> SecretProviderError:
    return SecretProviderError('Managed issuer inspection is unavailable or unqualified.')


def _read(session: requests.Session, purpose: str, path: str) -> dict[str, Any]:
    if purpose not in _ORIGINS or path not in _PATHS:
        raise _deny()
    try:
        with session.get(
            _ORIGINS[purpose] + '/v1/' + path,
            headers={'Accept': 'application/json', 'X-Vault-Request': 'true'},
            timeout=5,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise _deny()
            body = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                body.extend(chunk)
                if len(body) > 262_144:
                    raise _deny()
            result = json.loads(body)
    except (requests.RequestException, ValueError):
        raise _deny() from None
    if not isinstance(result, dict):
        raise _deny()
    return result


def _token(data: object, purpose: str) -> None:
    if not isinstance(data, dict) or (
        data.get('policies') != [f'kaori-issuer-{purpose}-native']
        or data.get('identity_policies') not in (None, [])
        or data.get('path') != f'auth/kaori-issuer-{purpose}-cert/login'
        or data.get('type') != 'service'
        or data.get('renewable') is not True
        or type(data.get('creation_ttl')) is not int
        or data['creation_ttl'] != native.TOKEN_TTL
        or type(data.get('explicit_max_ttl')) is not int
        or data['explicit_max_ttl'] != native.TOKEN_MAX_TTL
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= native.TOKEN_MAX_TTL
    ):
        raise _deny()


def observe_managed_issuer(binding: TransitIssuerBinding, *, purpose: str) -> TransitIssuerObservation:
    """Internal Development adapter; caller already validated exact Access and authority.

    The installed-product adapter must independently qualify its provider scope.
    The observation contains only public metadata, never the native token.
    """
    if (
        os.getenv('APP_ENV') != 'development'
        or purpose not in _ORIGINS
        or not valid_transit_binding(binding)
        or (
            binding.provider_key,
            binding.endpoint,
            binding.namespace,
            binding.transit_mount,
            binding.key_name,
            binding.key_version,
        )
        != ('openbao', 'https://secret-store:8200', '', 'kaori-x300-issuer', 'kubespray-issuer', 1)
    ):
        raise _deny()
    try:
        if str(UUID(binding.cluster_id)) != binding.cluster_id:
            raise _deny()
    except (ValueError, AttributeError):
        raise _deny() from None
    with requests.Session() as session:
        session.trust_env = False
        native._require_health(_read(session, purpose, 'sys/health'), binding.cluster_id)
        _token(_read(session, purpose, 'auth/token/lookup-self').get('data'), purpose)
        key = qualify_transit_public_key(_read(session, purpose, _KEY_PATH).get('data'), binding)
        if key is None:
            raise _deny()
        _token(_read(session, purpose, 'auth/token/lookup-self').get('data'), purpose)
        native._require_health(_read(session, purpose, 'sys/health'), binding.cluster_id)
        return TransitIssuerObservation(binding, key.hex(), datetime.now(UTC))
