"""Dedicated one-shot native server schema migration, not a runtime entrypoint."""
from __future__ import annotations

import os
import sys
from contextlib import closing

import psycopg2

from scripts.server_database_boundary import ensure_same_target, migrator_guard, parsed_url, runtime_database_url


def main() -> None:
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
    from app import create_app
    from flask_migrate import upgrade

    app = create_app('production', _migration_database_url=migration)
    with app.app_context():
        upgrade()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('ABORT: native server schema migration failed; inspect protected operator evidence.', file=sys.stderr)
        raise SystemExit(1) from None
