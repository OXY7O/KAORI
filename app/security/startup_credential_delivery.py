"""Operator-only first relocation of fixed startup credential scopes (#5622)."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from hmac import compare_digest
from pathlib import Path

from flask import current_app

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import (
    OpenBaoClient,
    _verify_inspection_authority,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import (
    read_exact_material,
    registered_target,
)
from app.security import flask_signing_key, integration_keyring_material, resolver_signing_key, runtime_connection_material
from app.security.credentials import normalize_keyring
from app.security.protected_startup_material import read_protected_material

_MAX_ENVELOPE_BYTES = 32768


@dataclass(frozen=True, slots=True)
class StartupScope:
    data_path: str
    source_key: str
    version_key: str
    file_key: str

    @property
    def metadata_path(self) -> str:
        return self.data_path.replace('/data/', '/metadata/', 1)


SCOPES = {
    'flask-signing': StartupScope(
        flask_signing_key.DATA_PATH, 'SECRET_KEY_SOURCE', 'FLASK_OPENBAO_VERSION', 'FLASK_SIGNING_KEY_FILE'
    ),
    'integration-keyring': StartupScope(
        integration_keyring_material.DATA_PATH, 'INTEGRATION_CREDENTIAL_KEY_SOURCE',
        'INTEGRATION_OPENBAO_VERSION', 'INTEGRATION_KEYRING_FILE'
    ),
    'resolver-signing': StartupScope(
        resolver_signing_key.DATA_PATH, 'RESOLVER_TOKEN_SIGNING_KEY_SOURCE',
        'RESOLVER_OPENBAO_VERSION', 'RESOLVER_SIGNING_KEY_FILE'
    ),
    'postgresql-runtime': StartupScope(
        runtime_connection_material.DATABASE_DATA_PATH, 'DATABASE_URL_SOURCE',
        'DATABASE_OPENBAO_VERSION', 'DATABASE_MATERIAL_FILE'
    ),
    'redis-clients': StartupScope(
        runtime_connection_material.REDIS_DATA_PATH, 'REDIS_CONNECTION_SOURCE',
        'REDIS_OPENBAO_VERSION', 'REDIS_MATERIAL_FILE'
    ),
}


def _deny() -> SecretProviderError:
    return SecretProviderError('Startup credential publication or delivery is unavailable or unqualified.')


def policy_name(scope: str, action: str) -> str:
    if scope not in SCOPES or action not in ('publish', 'compare', 'stage'):
        raise _deny()
    suffix = 'publish' if action == 'publish' else 'compare'
    return f'kaori-startup-{scope}-{suffix}'


def qualify_payload(scope: str, payload: object) -> dict[str, object]:
    if scope == 'flask-signing':
        key = flask_signing_key.qualify_signing_payload(payload)
        return {'schema': flask_signing_key.SCHEMA, 'key': key}
    if scope == 'resolver-signing':
        key = resolver_signing_key.qualify_signing_payload(payload).key
        return {'schema': resolver_signing_key.SCHEMA, 'key': key}
    if scope == 'integration-keyring':
        material = integration_keyring_material.qualify_keyring_payload(payload)
        return {'schema': integration_keyring_material.SCHEMA, 'current': material.current, 'previous': list(material.previous)}
    if scope == 'postgresql-runtime':
        return {
            'schema': runtime_connection_material.DATABASE_SCHEMA,
            'DATABASE_URL': runtime_connection_material.qualify_database_payload(payload),
        }
    if scope == 'redis-clients':
        return {
            'schema': runtime_connection_material.REDIS_SCHEMA,
            **runtime_connection_material.qualify_redis_payload(payload),
        }
    raise _deny()


def legacy_payload(scope: str, config: Mapping[str, object]) -> dict[str, object]:
    if scope not in SCOPES or config.get('APP_ENV') != 'development' or config.get('TESTING'):
        raise _deny()
    if config.get(SCOPES[scope].source_key, 'env') != 'env':
        raise _deny()
    if scope == 'flask-signing':
        payload = {'schema': flask_signing_key.SCHEMA, 'key': config.get('SECRET_KEY')}
    elif scope == 'resolver-signing':
        payload = {'schema': resolver_signing_key.SCHEMA, 'key': config.get('RESOLVER_TOKEN_SIGNING_KEY')}
    elif scope == 'integration-keyring':
        current, *previous = normalize_keyring(
            str(config.get('INTEGRATION_CREDENTIAL_KEY') or ''),
            str(config.get('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS') or ''),
        )
        payload = {'schema': integration_keyring_material.SCHEMA, 'current': current, 'previous': previous}
    elif scope == 'postgresql-runtime':
        payload = {'schema': runtime_connection_material.DATABASE_SCHEMA, 'DATABASE_URL': config.get('SQLALCHEMY_DATABASE_URI')}
    else:
        celery = config.get('CELERY')
        if not isinstance(celery, dict) or (
            celery.get('broker_url') != config.get('CELERY_BROKER_URL')
            or celery.get('result_backend') != config.get('CELERY_RESULT_BACKEND')
        ):
            raise _deny()
        payload = {
            'schema': runtime_connection_material.REDIS_SCHEMA,
            **{key: config.get(key) for key in runtime_connection_material.REDIS_KEYS},
        }
    return qualify_payload(scope, payload)


def _envelope(payload: dict[str, object], version: int) -> bytes:
    raw = json.dumps({'version': version, 'material': payload}, sort_keys=True, separators=(',', ':'),
                     ensure_ascii=False, allow_nan=False).encode('utf-8')
    if not 1 <= len(raw) <= _MAX_ENVELOPE_BYTES:
        raise _deny()
    return raw


def _equal(left: dict[str, object], right: dict[str, object], version: int) -> None:
    if not compare_digest(_envelope(left, version), _envelope(right, version)):
        raise _deny()


def _check_token(client: OpenBaoClient, token: str, policy: str) -> None:
    _verify_inspection_authority(client, token, max_ttl=3600)
    status, response = client._request('/v1/auth/token/lookup-self', token=token)
    data = response.get('data')
    if (
        status != 200 or not isinstance(data, dict) or data.get('policies') != [policy]
        or data.get('identity_policies') not in (None, [])
    ):
        raise _deny()


def _stage(scope: str, payload: dict[str, object], version: int) -> Path:
    raw = _envelope(payload, version)
    directory = Path(tempfile.mkdtemp(prefix='kaori-startup-', dir='/tmp'))
    path = directory / f'{scope}.json'
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        actual = qualify_payload(scope, read_protected_material(str(path), version=version))
        _equal(payload, actual, version)
        return path
    except Exception:
        path.unlink(missing_ok=True)
        directory.rmdir()
        raise _deny() from None


def operate(scope: str, *, action: str, provider_id: int, version: int, token: str) -> Path | None:
    """Publish once or compare exact current material; stage only after comparison."""
    try:
        policy = policy_name(scope, action)
        if type(provider_id) is not int or not 1 <= provider_id <= 2147483647:
            raise _deny()
        if type(version) is not int or not 1 <= version <= 2147483647:
            raise _deny()
        expected = legacy_payload(scope, current_app.config)
        _envelope(expected, version)
        spec = SCOPES[scope]
        row = registered_target(provider_id)
        client = OpenBaoClient(endpoint=row.endpoint, auth_mount=row.auth_mount, role_id='unused', secret_id='unused')
        _check_token(client, token, policy)
        _require_current_cluster(client, cluster_id=row.cluster_id)
        status, _ = client._request('/v1/' + spec.metadata_path, token=token)
        if status == 404 and action == 'publish' and version == 1:
            code, response = client._request(
                '/v1/' + spec.data_path, method='POST', token=token,
                payload={'options': {'cas': 0}, 'data': expected},
            )
            data = response.get('data')
            if code != 200 or not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1:
                raise _deny()
        elif status != 200:
            raise _deny()
        actual = read_exact_material(
            client, token, version, row.cluster_id, data_path=spec.data_path, metadata_path=spec.metadata_path,
            qualify=lambda payload: qualify_payload(scope, payload),
        )
        _equal(expected, actual, version)
        _check_token(client, token, policy)
        _equal(expected, legacy_payload(scope, current_app.config), version)
        if action == 'stage':
            return _stage(scope, actual, version)
        return None
    except Exception:
        raise _deny() from None
