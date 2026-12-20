"""Private native checkpoint Proxy: bounded exact-version startup comparison."""

from __future__ import annotations

import os
from typing import Any
from uuid import UUID

import requests

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration as native

MOUNT = 'kaori-checkpoint-cert'
ROLE = 'checkpoint'
POLICY = 'kaori-checkpoint-native'
ORIGIN = 'http://127.0.0.1:8101'
PUBLIC_LEAF = '/run/kaori/checkpoint-public/client.crt'


def _deny() -> SecretProviderError:
    return SecretProviderError('Native checkpoint Proxy is unqualified.')


def _get(session: requests.Session, path: str, *, version: int | None = None) -> dict[str, Any]:
    import json

    try:
        with session.get(
            ORIGIN + '/v1/' + path,
            headers={'Accept': 'application/json', 'X-Vault-Request': 'true'},
            params=None if version is None else {'version': version},
            timeout=5,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise _deny()
            content = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                content.extend(chunk)
                if len(content) > 262_144:
                    raise _deny()
            result = json.loads(content)
    except (requests.RequestException, ValueError):
        raise _deny() from None
    if not isinstance(result, dict):
        raise _deny()
    return result


def _identity(session: requests.Session, cluster_id: str) -> None:
    native._require_health(_get(session, 'sys/health'), cluster_id)
    data = _get(session, 'auth/token/lookup-self').get('data')
    if not isinstance(data, dict) or (
        data.get('policies') != [POLICY]
        or data.get('identity_policies') not in (None, [])
        or data.get('path') != f'auth/{MOUNT}/login'
        or data.get('type') != 'service'
        or data.get('renewable') is not True
        or type(data.get('creation_ttl')) is not int
        or data.get('creation_ttl') != native.TOKEN_TTL
        or type(data.get('explicit_max_ttl')) is not int
        or data.get('explicit_max_ttl') != native.TOKEN_MAX_TTL
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= native.TOKEN_MAX_TTL
    ):
        raise _deny()


def read_local_deployment_issuer(cluster_id: str):
    """Observe only the pinned public issuer from the private local installer proxy."""
    import base64
    from datetime import UTC, datetime
    from hashlib import sha256

    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
        TransitIssuerBinding,
        TransitIssuerObservation,
        qualify_transit_public_key,
    )
    from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import ENDPOINT
    from scripts.devcontainer.provision_native_startup import (
        LOCAL_ISSUER_KEY,
        LOCAL_ISSUER_MOUNT,
        LOCAL_ISSUER_READ_PATH,
    )

    if os.getenv('APP_ENV') != 'development' or str(UUID(cluster_id)) != cluster_id:
        raise _deny()
    with requests.Session() as session:
        session.trust_env = False
        _identity(session, cluster_id)
        data = _get(session, LOCAL_ISSUER_READ_PATH).get('data')
        try:
            raw = base64.b64decode(data['keys']['1']['public_key'], validate=True)
        except (KeyError, TypeError, ValueError):
            raise _deny() from None
        binding = TransitIssuerBinding(
            'openbao', ENDPOINT, cluster_id, '', LOCAL_ISSUER_MOUNT, LOCAL_ISSUER_KEY, 1, sha256(raw).hexdigest(),
        )
        if qualify_transit_public_key(data, binding) is None:
            raise _deny()
        _identity(session, cluster_id)
    return TransitIssuerObservation(binding, raw.hex(), datetime.now(UTC))


def _metadata(session: requests.Session, path: str, version: int) -> None:
    data = _get(session, path).get('data')
    versions = data.get('versions') if isinstance(data, dict) else None
    entry = versions.get(str(version)) if isinstance(versions, dict) else None
    if (
        not isinstance(data, dict)
        or type(data.get('current_version')) is not int
        or data['current_version'] != version
        or not isinstance(entry, dict)
        or entry.get('destroyed') is not False
        or entry.get('deletion_time') != ''
    ):
        raise _deny()


def compare_material(
    cluster_id: str,
    scopes: dict,
    versions: dict[str, int],
    expected: dict,
    *,
    external_source: str | None = None,
    recovery: bool = False,
) -> None:
    """Only the canonical startup scopes passed by the operator checkpoint job."""
    from scripts.devcontainer.provision_native_startup import (
        _read_external_authority,
        _read_external_recovery_authority,
        _startup_read_scopes,
    )

    if recovery and external_source is None:
        raise _deny()
    if external_source is not None:
        authority = (
            _read_external_recovery_authority(cluster_id, external_source)
            if recovery
            else _read_external_authority(cluster_id, external_source)
        )
        allowed = _startup_read_scopes(server=True, external_authority=authority)
    else:
        environment = os.getenv('APP_ENV')
        if environment not in ('development', 'production'):
            raise _deny()
        allowed = _startup_read_scopes(server=environment == 'production')
    if (
        str(UUID(cluster_id)) != cluster_id
        or set(scopes) != set(allowed)
        or set(versions) != set(allowed)
        or set(expected) != set(allowed)
    ):
        raise _deny()
    if any(scopes[key][0] != allowed[key][0] for key in allowed):
        raise _deny()
    with requests.Session() as session:
        session.trust_env = False
        _identity(session, cluster_id)
        for scope, (path, qualify) in allowed.items():
            version = versions[scope]
            if type(version) is not int or not 1 <= version <= 2_147_483_647:
                raise _deny()
            metadata = path.replace('/data/', '/metadata/')
            _metadata(session, metadata, version)
            data = _get(session, path, version=version).get('data')
            if not isinstance(data, dict):
                raise _deny()
            meta = data.get('metadata')
            if (
                not isinstance(meta, dict)
                or type(meta.get('version')) is not int
                or meta['version'] != version
                or meta.get('destroyed') is not False
                or meta.get('deletion_time') != ''
            ):
                raise _deny()
            if qualify(data.get('data')) != qualify(expected[scope]) or data.get('data') != expected[scope]:
                raise _deny()
            _metadata(session, metadata, version)
            _identity(session, cluster_id)
        native._require_health(_get(session, 'sys/health'), cluster_id)
