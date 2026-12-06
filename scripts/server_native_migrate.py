"""Dedicated one-shot native server schema migration, not a runtime entrypoint."""

from __future__ import annotations

import os
import sys
from contextlib import closing

import psycopg2

from scripts.server_database_boundary import ensure_same_target, migrator_guard, parsed_url, runtime_database_url


def external_main(cluster_id: str, source: str) -> None:
    """Explicit fresh-only operator command; normal application remains fenced."""
    from app.security.protected_startup_material import parse_version, read_protected_material
    from app.security.runtime_connection_material import qualify_external_database_payload
    from scripts.devcontainer.provision_native_startup import _private_file, _read_external_authority
    from scripts.server_database_boundary import (
        _EXTERNAL_INPUTS,
        external_migration_profile,
        external_migrator_connection,
        external_runtime_admission,
        external_runtime_grants,
        external_virgin_application_guard,
    )

    if (
        os.getenv('APP_ENV') != 'production'
        or os.getenv('DATABASE_URL_SOURCE') != 'protected-file'
        or os.getenv('KAORI_CONFIG_ENV_MODE') != 'process'
        or any(
            name in os.environ
            for name in (
                'DATABASE_URL',
                'KAORI_DB_MIGRATION_URL',
                'POSTGRES_PASSWORD',
                'KAORI_MIGRATOR_PASSWORD',
            )
        )
        or any(path.exists() or path.is_symlink() for path in (_EXTERNAL_INPUTS[0], _EXTERNAL_INPUTS[2]))
    ):
        raise RuntimeError('External migration operator custody is unqualified')
    authority = _read_external_authority(cluster_id, source)
    system_id = authority['system_identifier']
    runtime_identity, migrator_identity, storage_identity = authority['identities']
    payload = read_protected_material(
        os.environ['DATABASE_MATERIAL_FILE'],
        version=parse_version(os.getenv('DATABASE_OPENBAO_VERSION')),
    )
    if os.getenv('DATABASE_OPENBAO_VERSION') != '1':
        raise RuntimeError('Fresh External migration requires exact version-1 runtime material')
    migration = _private_file(_EXTERNAL_INPUTS[1]).removesuffix('\n')
    runtime = qualify_external_database_payload(
        payload,
        expected_system_id=system_id,
        expected_identity=runtime_identity,
    )
    external_migration_profile(
        payload,
        migration,
        expected_system_id=system_id,
        expected_runtime_identity=runtime_identity,
        expected_migrator_identity=migrator_identity,
    )
    connection_options = dict(
        system_id=system_id,
        runtime_identity=runtime_identity,
        migrator_identity=migrator_identity,
        storage_database=storage_identity[2],
    )
    with closing(external_migrator_connection(migration, **connection_options)) as connection:
        with connection.cursor() as cursor:
            external_virgin_application_guard(cursor)
    from flask_migrate import upgrade

    from app import create_app

    app = create_app(
        'production',
        _migration_database_url=migration,
        _external_migration=(system_id, runtime_identity, migrator_identity, storage_identity[2]),
    )
    with app.app_context():
        upgrade()
        from app.extensions import db

        db.engine.dispose()
    with closing(external_migrator_connection(migration, **connection_options)) as connection:
        with connection.cursor() as cursor:
            external_runtime_grants(cursor, database=runtime_identity[2], runtime_user=runtime_identity[3])
        connection.commit()
    external_runtime_admission(
        runtime,
        system_id=system_id,
        runtime_identity=runtime_identity,
        storage_database=storage_identity[2],
        require_admin=False,
    )
    print('EXTERNAL_POSTGRES_MIGRATION=PASS; first administrator and normal runtime admission pending')


def main() -> None:
    if len(sys.argv) == 4 and sys.argv[1] == '--external':
        external_main(sys.argv[2], sys.argv[3])
        return
    if len(sys.argv) != 1:
        raise RuntimeError('Unsupported native migration arguments')
    if os.getenv('APP_ENV') != 'production' or os.getenv('DATABASE_URL_SOURCE') != 'protected-file':
        raise RuntimeError('Native server migration contract required')
    runtime = runtime_database_url()
    migration = parsed_url('KAORI_DB_MIGRATION_URL', 'kaori_migrator')
    ensure_same_target(runtime, migration)
    with closing(psycopg2.connect(migration, connect_timeout=5)) as connection:
        with connection.cursor() as cursor:
            migrator_guard(cursor)

    # The isolated migration subprocess has independent authority. Keep the
    # normal native factory's raw/privileged ENV denial intact.
    os.environ.pop('KAORI_DB_MIGRATION_URL', None)
    from flask_migrate import upgrade

    from app import create_app

    app = create_app('production', _migration_database_url=migration)
    with app.app_context():
        upgrade()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('ABORT: native server schema migration failed; inspect protected operator evidence.', file=sys.stderr)
        raise SystemExit(1) from None
