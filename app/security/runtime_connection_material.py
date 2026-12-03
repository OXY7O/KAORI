"""Independent PostgreSQL and Redis client startup scopes (#5620).

No native I/O, credential generation, service bootstrap or role mutation.
"""

from __future__ import annotations

from collections.abc import Mapping
from hmac import compare_digest
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from flask import Flask
from sqlalchemy.engine import make_url

from app.security.protected_startup_material import parse_version, read_protected_material

DATABASE_SCHEMA = 'kaori.secrets.kv2.postgresql_runtime_connection.v1'
EXTERNAL_DATABASE_SCHEMA = 'kaori.secrets.kv2.postgresql_external_runtime_connection.v1'
DATABASE_DATA_PATH = 'kaori-config/data/application/postgresql-runtime'
REDIS_SCHEMA = 'kaori.secrets.kv2.redis_client_connections.v1'
REDIS_DATA_PATH = 'kaori-config/data/application/redis-clients'
REDIS_KEYS = ('REDIS_URL', 'CELERY_BROKER_URL', 'CELERY_RESULT_BACKEND', 'RATELIMIT_STORAGE_URI')


class RuntimeConnectionMaterialError(RuntimeError):
    """Sanitized connection startup admission failure."""


def _deny() -> RuntimeConnectionMaterialError:
    return RuntimeConnectionMaterialError('Runtime connection material is unavailable or unqualified.')


def _text(value: object) -> str:
    if type(value) is not str or not 1 <= len(value) <= 4096:
        raise _deny()
    if value != value.strip() or any(not char.isprintable() or char.isspace() for char in value):
        raise _deny()
    return value


def qualify_database_payload(payload: object) -> str:
    try:
        if type(payload) is not dict or set(payload) != {'schema', 'DATABASE_URL'}:
            raise _deny()
        if payload['schema'] != DATABASE_SCHEMA:
            raise _deny()
        raw = _text(payload['DATABASE_URL'])
        url = make_url(raw)
        if (
            url.drivername not in ('postgresql', 'postgresql+psycopg2', 'postgresql+psycopg')
            or url.username != 'kaori_runtime'
            or not url.password
            or not url.host
            or not url.database
            or any(key not in ('sslmode', 'sslrootcert', 'connect_timeout', 'application_name') for key in url.query)
        ):
            raise _deny()
        if url.port is not None and not 1 <= url.port <= 65535:
            raise _deny()
        return raw
    except Exception:
        raise _deny() from None


def qualify_postgres_system_identifier(value: object) -> str:
    if (
        not isinstance(value, str) or not 1 <= len(value) <= 20
        or not value.isascii() or not value.isdecimal() or value.startswith('0')
        or int(value) > 18446744073709551615
    ):
        raise _deny()
    return value


def parse_external_database_url(raw: str, *, runtime: bool = False) -> dict[str, str]:
    """One strict URI parser for external preflight and candidate envelope."""
    from psycopg2.extensions import parse_dsn

    try:
        raw = _text(raw)
        uri = urlsplit(raw)
        query = parse_qsl(uri.query, strict_parsing=True)
        allowed = {'sslmode', 'sslrootcert'}
        if runtime:
            allowed |= {'gssencmode', 'ssl_min_protocol_version'}
        if (
            uri.scheme != 'postgresql' or uri.fragment or not uri.hostname
            or not uri.username or not uri.password or not uri.path.startswith('/')
            or len(query) != len(allowed) or {key for key, _ in query} != allowed
        ):
            raise _deny()
        values = parse_dsn(raw)
        required = {'host', 'dbname', 'user', 'password', *allowed}
        if not required <= values.keys() or values.keys() - (required | {'port'}):
            raise _deny()
        if (
            values['sslmode'] != 'verify-full'
            or not Path(values['sslrootcert']).is_absolute()
            or not 1 <= int(values.get('port', '5432')) <= 65535
            or any(not values[key] for key in required)
            or any(not char.isprintable() for value in values.values() for char in value)
            or any(char in values['host'] for char in (',', '/', ' '))
            or values['dbname'] != unquote(uri.path[1:])
            or values['user'] != unquote(uri.username)
            or values['password'] != unquote(uri.password)
            or values['host'].lower() != uri.hostname.lower()
            or (runtime and (
                values['gssencmode'] != 'disable' or values['ssl_min_protocol_version'] != 'TLSv1.2'
            ))
        ):
            raise _deny()
        # Prove that SQLAlchemy and libpq interpret the same identity and query.
        url = make_url(raw)
        if (
            url.username != values['user'] or url.password != values['password']
            or url.database != values['dbname'] or not url.host
            or url.host.lower() != values['host'].lower()
            or (url.port or 5432) != int(values.get('port', '5432'))
            or dict(url.query) != dict(query)
        ):
            raise _deny()
        values['port'] = values.get('port', '5432')
        return values
    except Exception:
        raise _deny() from None


def external_database_payload(runtime_url: str, *, expected_system_id: str) -> dict[str, str]:
    """Construct the external candidate only after caller-owned live admission."""
    parse_external_database_url(runtime_url)
    system_id = qualify_postgres_system_identifier(expected_system_id)
    protected_url = runtime_url + '&gssencmode=disable&ssl_min_protocol_version=TLSv1.2'
    parse_external_database_url(protected_url, runtime=True)
    return {'schema': EXTERNAL_DATABASE_SCHEMA, 'DATABASE_URL': protected_url, 'system_identifier': system_id}


def external_database_identity(connection: Mapping[str, str]) -> tuple[str, int, str, str, str]:
    """Non-secret target authority: host, port, database, login and CA path."""
    return (
        connection['host'].lower(), int(connection['port']), connection['dbname'],
        connection['user'], connection['sslrootcert'],
    )


def qualify_external_database_payload(
    payload: object, *, expected_system_id: str, expected_identity: tuple[str, int, str, str, str],
) -> str:
    """Explicit external candidate validator; not a selector for normal startup."""
    try:
        if type(payload) is not dict or set(payload) != {'schema', 'DATABASE_URL', 'system_identifier'}:
            raise _deny()
        if payload['schema'] != EXTERNAL_DATABASE_SCHEMA:
            raise _deny()
        if qualify_postgres_system_identifier(payload['system_identifier']) != qualify_postgres_system_identifier(
            expected_system_id
        ):
            raise _deny()
        raw = _text(payload['DATABASE_URL'])
        connection = parse_external_database_url(raw, runtime=True)
        if external_database_identity(connection) != expected_identity:
            raise _deny()
        return raw
    except Exception:
        raise _deny() from None


def _redis_url(value: object) -> str:
    raw = _text(value)
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in ('redis', 'rediss')
        or not parsed.hostname
        or parsed.fragment
        or parsed.query
        or not parsed.path.startswith('/')
        or not parsed.path[1:].isascii()
        or not parsed.path[1:].isdigit()
        or len(parsed.path) > 10
        or parsed.port is not None and not 1 <= parsed.port <= 65535
        or parsed.username is not None and not parsed.password
    ):
        raise _deny()
    return raw


def qualify_redis_payload(payload: object) -> dict[str, str | None]:
    try:
        if type(payload) is not dict or set(payload) != {'schema', *REDIS_KEYS}:
            raise _deny()
        if payload['schema'] != REDIS_SCHEMA:
            raise _deny()
        return {
            'REDIS_URL': None if payload['REDIS_URL'] is None else _redis_url(payload['REDIS_URL']),
            'CELERY_BROKER_URL': _redis_url(payload['CELERY_BROKER_URL']),
            'CELERY_RESULT_BACKEND': _redis_url(payload['CELERY_RESULT_BACKEND']),
            'RATELIMIT_STORAGE_URI': (
                'memory://' if payload['RATELIMIT_STORAGE_URI'] == 'memory://'
                else _redis_url(payload['RATELIMIT_STORAGE_URI'])
            ),
        }
    except Exception:
        raise _deny() from None


def require_equivalent(expected: str | None, actual: str | None) -> None:
    """Exact effective value comparison, never emit a value or digest."""
    if expected is None or actual is None:
        if expected is not actual:
            raise _deny()
    elif not compare_digest(expected.encode('utf-8'), actual.encode('utf-8')):
        raise _deny()


def _read(config: Mapping[str, object], prefix: str) -> object:
    version = parse_version(config.get(f'{prefix}_OPENBAO_VERSION'))
    path = config.get(f'{prefix}_MATERIAL_FILE')
    if type(path) is not str:
        raise _deny()
    return read_protected_material(path, version=version)


def init_runtime_connections(
    app: Flask, *, external_migration: tuple[str, tuple[str, int, str, str, str]] | None = None,
) -> None:
    """Validate both selected scopes before publishing any configuration."""
    config = app.config
    db_source = config.get('DATABASE_URL_SOURCE', 'env')
    redis_source = config.get('REDIS_CONNECTION_SOURCE', 'env')
    if db_source == redis_source == 'env':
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
                'DATABASE_URL_SOURCE', 'DATABASE_OPENBAO_VERSION', 'DATABASE_MATERIAL_FILE',
                'REDIS_CONNECTION_SOURCE', 'REDIS_OPENBAO_VERSION', 'REDIS_MATERIAL_FILE',
            ):
                if config.get(name) != os.environ.get(name):
                    raise _deny()
            native_values = (
                read_native_startup_material(os.environ).values if external_migration is None
                else read_native_startup_material(os.environ, external_migration=external_migration).values
            )
        if db_source not in ('env', 'protected-file') or redis_source not in ('env', 'protected-file'):
            raise _deny()
        updates: dict[str, object] = {}
        if db_source == 'protected-file':
            if config.get('SQLALCHEMY_DATABASE_URI') not in (None, ''):
                raise _deny()
            updates['SQLALCHEMY_DATABASE_URI'] = (
                native_values['DATABASE_URL'] if native_values is not None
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
                {name: native_values[name] for name in REDIS_KEYS} if native_values is not None
                else qualify_redis_payload(_read(config, 'REDIS'))
            )
            updates.update(redis_values)
            updates['CELERY'] = {
                **celery,
                'broker_url': redis_values['CELERY_BROKER_URL'],
                'result_backend': redis_values['CELERY_RESULT_BACKEND'],
            }
        config.update(updates)
    except Exception:
        raise _deny() from None
