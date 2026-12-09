"""Native production startup admission; deployment owns native provenance."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlparse

PLACEHOLDER_FRAGMENTS = {
    'change-me',
    'replace-me',
    'your-organization',
    'example.com',
}


def _contains_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(fragment in lowered for fragment in PLACEHOLDER_FRAGMENTS)


NATIVE_SOURCES = (
    'SECRET_KEY_SOURCE',
    'INTEGRATION_CREDENTIAL_KEY_SOURCE',
    'RESOLVER_TOKEN_SIGNING_KEY_SOURCE',
    'DATABASE_URL_SOURCE',
    'REDIS_CONNECTION_SOURCE',
)


def native_startup_selected(env: Mapping[str, str]) -> bool:
    """Any explicit non-ENV source requires the complete native contract."""
    return any(env.get(name, 'env') != 'env' for name in NATIVE_SOURCES)


@dataclass(frozen=True, slots=True, repr=False)
class NativeStartupMaterial:
    values: dict[str, str] = field(repr=False)


def read_native_startup_material(
    env: Mapping[str, str],
    *,
    external_migration: tuple[str, tuple[str, int, str, str, str]] | None = None,
) -> NativeStartupMaterial:
    """Read the five exact protected scopes; never mutate process ENV or log values."""
    from app.security.flask_signing_key import select_startup_signing_key as select_flask
    from app.security.integration_keyring_material import select_protected_keyring
    from app.security.protected_startup_material import parse_version, read_protected_material
    from app.security.resolver_signing_key import select_startup_signing_key as select_resolver
    from app.security.runtime_connection_contract import (
        REDIS_KEYS,
        qualify_database_payload,
        qualify_external_database_payload,
        qualify_redis_payload,
    )

    def require(condition: bool) -> None:
        if not condition:
            raise ValueError('Native production startup material is unqualified.')

    def read(scope: str) -> object:
        return read_protected_material(
            env[f'{scope}_MATERIAL_FILE'],
            version=parse_version(env.get(f'{scope}_OPENBAO_VERSION')),
        )

    try:
        require(env.get('APP_ENV') == 'production')
        require(env.get('KAORI_CONFIG_ENV_MODE') == 'process' and env.get('FLASK_SKIP_DOTENV') == '1')
        require(all(env.get(name) == 'protected-file' for name in NATIVE_SOURCES))
        # Independent bootstrap inputs are never a normal server runtime source.
        require(
            not any(
                env.get(name)
                for name in (
                    'SECRET_KEY',
                    'INTEGRATION_CREDENTIAL_KEY',
                    'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
                    'RESOLVER_TOKEN_SIGNING_KEY',
                    'DATABASE_URL',
                    *REDIS_KEYS,
                    'REDIS_PASSWORD',
                    'ADMIN_PASSWORD',
                    'POSTGRES_PASSWORD',
                    'KAORI_RUNTIME_PASSWORD',
                    'KAORI_MIGRATOR_PASSWORD',
                    'KAORI_DB_MIGRATION_URL',
                    'BAO_PG_CONNECTION_URL',
                    'REPORT_S3_ACCESS_KEY_ID',
                    'REPORT_S3_SECRET_ACCESS_KEY',
                    'ARCHIVE_S3_ACCESS_KEY_ID',
                    'ARCHIVE_S3_SECRET_ACCESS_KEY',
                    'KAORI_LDAP_BIND_PASSWORD',
                    'KAORI_GOOGLE_CLIENT_SECRET',
                    'KAORI_GITHUB_CLIENT_SECRET',
                )
            )
        )
        flask = select_flask(env)
        if not isinstance(flask, str):
            raise ValueError('Native production Flask signing material is unqualified.')
        keyring = select_protected_keyring(env)
        resolver = select_resolver(env)
        keys = (flask, keyring.current, *keyring.previous, resolver)
        require(all(len(key) >= 32 and not _contains_placeholder(key) for key in keys))
        require(len(set(keys)) == len(keys))
        if external_migration is None:
            database = qualify_database_payload(read('DATABASE'))
        else:
            system_id, identity = external_migration
            database = qualify_external_database_payload(
                read('DATABASE'),
                expected_system_id=system_id,
                expected_identity=identity,
            )
        require(not _contains_placeholder(database))
        redis = qualify_redis_payload(read('REDIS'))
        values = {
            'SECRET_KEY': flask,
            'INTEGRATION_CREDENTIAL_KEY': keyring.current,
            'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS': ','.join(keyring.previous),
            'RESOLVER_TOKEN_SIGNING_KEY': resolver,
            'DATABASE_URL': database,
        }
        for name in REDIS_KEYS:
            value = redis[name]
            if not isinstance(value, str) or not urlparse(value).password or _contains_placeholder(value):
                raise ValueError('Native production Redis authentication is unqualified.')
            values[name] = value
        return NativeStartupMaterial(values)
    except Exception:
        raise ValueError('Native production startup material is unqualified.') from None
