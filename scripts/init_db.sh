#!/bin/sh
set -eu

# #1427: migration authority is NEVER the normal DATABASE_URL application login.
# The one-off DevContainer migration runner supplies this protected ephemeral URL.
if [ -z "${KAORI_DB_MIGRATION_URL:-}" ]; then
    echo 'ABORT: KAORI_DB_MIGRATION_URL is required for Alembic; do not migrate as application runtime.' >&2
    exit 1
fi

if [ "${1:-}" != "--schema-only" ]; then
    echo 'ABORT: Alembic-only entrypoint. Use the controlled db-bootstrap service for grants and application administrator.' >&2
    exit 2
fi

phase=ordinary
if [ "$#" -eq 2 ] && [ "$2" = --portable-6307 ] &&
   [ "${APP_ENV:-}" = development ] && [ "${DATABASE_URL_SOURCE:-}" = protected-file ]; then
    phase=before
elif [ "$#" -ne 1 ]; then
    echo 'ABORT: unexpected migration arguments or missing protected Development context.' >&2
    exit 2
fi

migration_readback() {
python - "$1" <<'PY'
import os
import sys
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

migration_url = make_url(os.environ['KAORI_DB_MIGRATION_URL'])
from scripts.wait_for_db import _current_migration_heads, _database_url, _expected_migration_heads
runtime_url = make_url(_database_url())
if (migration_url.username != 'kaori_migrator'
        or runtime_url.username != 'kaori_runtime'
        or migration_url.host != runtime_url.host
        or migration_url.database != runtime_url.database
        or migration_url.database != 'kaori'):
    sys.exit('ABORT: development migration target or role differs from the restricted runtime database')
try:
    with create_engine(migration_url).connect() as conn:
        row = conn.execute(text("""
            SELECT current_user, current_database(),
                   rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls,
                   (SELECT pg_get_userbyid(datdba)
                    FROM pg_database WHERE datname = current_database()),
                   has_schema_privilege(current_user, 'public', 'CREATE')
            FROM pg_roles WHERE rolname = current_user
        """)).one()
except Exception:
    sys.exit('ABORT: migration identity connection failed (credentials not printed)')
if (row[0] != 'kaori_migrator' or row[1] != 'kaori'
        or any(row[2:7]) or row[7] != 'kaori_migrator' or row[8] is not True):
    sys.exit('ABORT: non-elevated migrator must own the intended database and schema DDL authority')
phase = sys.argv[1]
if phase in ('before', 'after'):
    original = '20261203_integration_origins'
    target = '20261221_auth_action_proofs'
    wanted = original if phase == 'before' else target
    try:
        if (_expected_migration_heads() != {target}
                or _current_migration_heads(os.environ['KAORI_DB_MIGRATION_URL']) != {wanted}):
            raise ValueError('migration graph or recorded revision differs')
        with create_engine(migration_url).connect() as conn:
            table = conn.scalar(text("SELECT to_regclass('public.authentication_action_proofs')"))
        if (table is not None) != (phase == 'after'):
            raise ValueError('migration table readback differs')
    except Exception:
        sys.exit('ABORT: exact portable migration schema readback differs; stop for inspection')
print('PASS: trusted, non-superuser migration identity admitted')
PY
}

# The installer must independently hold the gates and a paired checkpoint.
# This one-shot, schema-only primitive neither grants privileges nor admits runtime.
migration_readback "$phase"
if [ "$phase" = before ]; then
    DATABASE_URL_SOURCE=env DATABASE_URL="$KAORI_DB_MIGRATION_URL" flask --app run:app db upgrade 20261221_auth_action_proofs
    migration_readback after
    echo 'PORTABLE_MIGRATION_READBACK=PASS'
else
    DATABASE_URL_SOURCE=env DATABASE_URL="$KAORI_DB_MIGRATION_URL" flask --app run:app db upgrade
fi

echo 'PASS: Alembic schema upgraded by kaori_migrator; application role grants and admin are not yet applied.'
