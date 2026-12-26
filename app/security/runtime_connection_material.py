"""Independent PostgreSQL and Redis client startup scopes (#5620).

No native I/O, credential generation, service bootstrap or role mutation.
"""

from __future__ import annotations

from collections.abc import Mapping

from flask import Flask

from app.security.protected_startup_material import parse_version, read_protected_material
from app.security.runtime_connection_contract import (
    DATABASE_DATA_PATH as DATABASE_DATA_PATH,
)
from app.security.runtime_connection_contract import (
    DATABASE_SCHEMA as DATABASE_SCHEMA,
)
from app.security.runtime_connection_contract import (
    EXTERNAL_DATABASE_SCHEMA as EXTERNAL_DATABASE_SCHEMA,
)
from app.security.runtime_connection_contract import (
    REDIS_DATA_PATH as REDIS_DATA_PATH,
)
from app.security.runtime_connection_contract import (
    REDIS_KEYS as REDIS_KEYS,
)
from app.security.runtime_connection_contract import (
    REDIS_SCHEMA as REDIS_SCHEMA,
)
from app.security.runtime_connection_contract import (
    RuntimeConnectionMaterialError as RuntimeConnectionMaterialError,
)
from app.security.runtime_connection_contract import (
    _deny as _deny,
)
from app.security.runtime_connection_contract import (
    _redis_url as _redis_url,
)
from app.security.runtime_connection_contract import (
    _text as _text,
)
from app.security.runtime_connection_contract import (
    external_database_identity as external_database_identity,
)
from app.security.runtime_connection_contract import (
    external_database_payload as external_database_payload,
)
from app.security.runtime_connection_contract import (
    parse_external_database_url as parse_external_database_url,
)
from app.security.runtime_connection_contract import (
    qualify_database_payload as qualify_database_payload,
)
from app.security.runtime_connection_contract import (
    qualify_external_database_payload as qualify_external_database_payload,
)
from app.security.runtime_connection_contract import (
    qualify_postgres_system_identifier as qualify_postgres_system_identifier,
)
from app.security.runtime_connection_contract import (
    qualify_redis_payload as qualify_redis_payload,
)
from app.security.runtime_connection_contract import (
    require_equivalent as require_equivalent,
)


def _read(config: Mapping[str, object], prefix: str) -> object:
    version = parse_version(config.get(f'{prefix}_OPENBAO_VERSION'))
    path = config.get(f'{prefix}_MATERIAL_FILE')
    if type(path) is not str:
        raise _deny()
    return read_protected_material(path, version=version)


def init_runtime_connections(
    app: Flask,
    *,
    external_migration: tuple[str, tuple[str, int, str, str, str]] | None = None,
) -> None:
    """Validate both selected scopes before publishing any configuration."""
    config = app.config
    db_source = config.get('DATABASE_URL_SOURCE', 'env')
    redis_source = config.get('REDIS_CONNECTION_SOURCE', 'env')
    budget_path = config.get('AUTH_LOGIN_BUDGET_MATERIAL_FILE')
    if db_source == redis_source == 'env' and budget_path in (None, ''):
        return
    try:
        if config.get('TESTING') or config.get('APP_ENV') not in ('development', 'production'):
            raise _deny()
        native_values: dict[str, str] | None = None
        if config.get('APP_ENV') == 'production':
            import os

            from app.security.native_server_startup import read_native_startup_material

            if db_source != 'protected-file' or redis_source != 'protected-file':
                raise _deny()
            for name in (
                'DATABASE_URL_SOURCE',
                'DATABASE_OPENBAO_VERSION',
                'DATABASE_MATERIAL_FILE',
                'REDIS_CONNECTION_SOURCE',
                'REDIS_OPENBAO_VERSION',
                'REDIS_MATERIAL_FILE',
            ):
                if config.get(name) != os.environ.get(name):
                    raise _deny()
            native_values = (
                read_native_startup_material(os.environ).values
                if external_migration is None
                else read_native_startup_material(os.environ, external_migration=external_migration).values
            )
        if db_source not in ('env', 'protected-file') or redis_source not in ('env', 'protected-file'):
            raise _deny()
        updates: dict[str, object] = {}
        if db_source == 'protected-file':
            if config.get('SQLALCHEMY_DATABASE_URI') not in (None, ''):
                raise _deny()
            updates['SQLALCHEMY_DATABASE_URI'] = (
                native_values['DATABASE_URL']
                if native_values is not None
                else qualify_database_payload(_read(config, 'DATABASE'))
            )
        if redis_source == 'protected-file':
            if any(config.get(key) not in (None, '') for key in REDIS_KEYS):
                raise _deny()
            celery = config.get('CELERY')
            if not isinstance(celery, dict) or any(
                celery.get(key) not in (None, '') for key in ('broker_url', 'result_backend')
            ):
                raise _deny()
            redis_values = (
                {name: native_values[name] for name in REDIS_KEYS}
                if native_values is not None
                else qualify_redis_payload(_read(config, 'REDIS'))
            )
            updates.update(redis_values)
            updates['CELERY'] = {
                **celery,
                'broker_url': redis_values['CELERY_BROKER_URL'],
                'result_backend': redis_values['CELERY_RESULT_BACKEND'],
            }
        if budget_path not in (None, ''):
            if (
                config.get('APP_ENV') != 'development' or redis_source != 'protected-file'
                or budget_path != '/run/kaori/startup/login-budget-overlap.json'
                or config.get('AUTH_LOGIN_BUDGET_PHASE') is not None or config.get('AUTH_LOGIN_BUDGET_KEY') is not None
                or not isinstance(updates.get('RATELIMIT_STORAGE_URI'), str)
                or not updates['RATELIMIT_STORAGE_URI'].startswith(('redis://', 'rediss://'))
                or not config.get('RATELIMIT_ENABLED')
                or any(config.get(flag) for flag in (
                    'RATELIMIT_SWALLOW_ERRORS', 'RATELIMIT_IN_MEMORY_FALLBACK_ENABLED',
                    'RATELIMIT_IN_MEMORY_FALLBACK',
                ))
            ):
                raise _deny()
            material = read_protected_material(
                budget_path, version=parse_version(config.get('REDIS_OPENBAO_VERSION')),
            )
            if (
                type(material) is not dict or set(material) != {'schema', 'budget_key'}
                or material['schema'] != 'kaori.login_budget.overlap.v1'
                or type(material['budget_key']) is not str or len(material['budget_key']) != 64
                or any(ch not in '0123456789abcdef' for ch in material['budget_key'])
            ):
                raise _deny()
            from hmac import compare_digest

            key = bytes.fromhex(material['budget_key'])
            secret = config.get('SECRET_KEY')
            if isinstance(secret, str):
                secret = secret.encode()
            if not isinstance(secret, bytes) or len(secret) < 16 or compare_digest(secret, key):
                raise _deny()
            updates.update(AUTH_LOGIN_BUDGET_PHASE='overlap', AUTH_LOGIN_BUDGET_KEY=key)
        config.update(updates)
    except Exception:
        raise _deny() from None
