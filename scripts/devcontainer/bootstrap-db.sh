#!/bin/sh
set -eu

# Explicit operator action OR guarded virgin-first-run delegation (#1528).
# Container identity is a one-shot DevContainer service; all web/workers/Beat
# retain only their existing canonical non-owner DATABASE_URL.
if [ "${APP_ENV:-}" != development ] || [ -z "${KAORI_MIGRATOR_PASSWORD:-}" ]; then
    echo 'ABORT: dev-only migrator credential ENV or development boundary unavailable' >&2
    exit 1
fi
case "${1:-}" in
    "") bootstrap_admin=true ;;
    --upgrade-only) bootstrap_admin=false ;;
    --portable-6307)
        [ "$#" -eq 1 ] && [ "${DATABASE_URL_SOURCE:-env}" = protected-file ] || exit 2
        bootstrap_admin=false
        ;;
    --fresh-native)
        [ "${DATABASE_URL_SOURCE:-env}" = protected-file ] && [ "${KAORI_NATIVE_FRESH_BOOTSTRAP:-}" = 1 ] || exit 1
        bootstrap_admin=true ;;
    *) echo 'Usage: bootstrap-db.sh [--upgrade-only|--fresh-native|--portable-6307]' >&2; exit 2 ;;
esac

if [ "${DATABASE_URL_SOURCE:-env}" = protected-file ] && [ "$bootstrap_admin" = true ] && [ "${1:-}" != --fresh-native ]; then
    echo 'ABORT: native runtime requires explicit --upgrade-only; first-admin bootstrap is independent' >&2
    exit 1
fi

migration_password="$KAORI_MIGRATOR_PASSWORD"
KAORI_DB_MIGRATION_URL="$(KAORI_MIGRATOR_PASSWORD="$migration_password" python - <<'PY'
import os
import sys
from sqlalchemy.engine import URL, make_url
from scripts.wait_for_db import _database_url
runtime = make_url(_database_url())
if runtime.username != 'kaori_runtime' or runtime.host != 'db' or runtime.database != 'kaori':
    sys.exit('ABORT: bootstrap requires canonical restricted DevContainer runtime database')
print(URL.create(
    'postgresql',
    username='kaori_migrator',
    password=os.environ['KAORI_MIGRATOR_PASSWORD'],
    host='db',
    port=5432,
    database='kaori',
).render_as_string(hide_password=False))
PY
)" || exit 1
export KAORI_DB_MIGRATION_URL
unset KAORI_MIGRATOR_PASSWORD

# Installer-owned portable phase, after the existing checkpoint/fence.
# Do not refresh global grants or seed RBAC during this schema-only step.
if [ "${1:-}" = --portable-6307 ]; then
    unset migration_password
    exec sh scripts/init_db.sh --schema-only --portable-6307
fi

# Preflight all credentials and migration identity before mutating schema.
sh scripts/init_db.sh --schema-only

# The same non-superuser schema OWNER grants DML only AFTER DDL is complete.
PGPASSWORD="$migration_password" PGAPPNAME=kaori-devcontainer-runtime-grants \
  psql -h db -U kaori_migrator -d kaori -X -v ON_ERROR_STOP=1 \
  -f scripts/devcontainer/grant_postgres_runtime.sql
unset migration_password KAORI_DB_MIGRATION_URL

# Native wizard checkpoints schema independently before prompting for admin.
if [ "${KAORI_NATIVE_SCHEMA_ONLY:-}" = 1 ]; then
    [ "${1:-}" = --fresh-native ] || exit 1
    echo "NATIVE_SCHEMA_ONLY=PASS"
    exit 0
fi

# First KAORI administrator and RBAC catalog are application-domain operations.
# This Flask process uses canonical DATABASE_URL as kaori_runtime, not migrator.
if [ "$bootstrap_admin" = true ]; then
  if [ "${1:-}" = --fresh-native ]; then
    flask --app run:app bootstrap-admin --prompt-password
  else
    flask --app run:app bootstrap-admin
  fi
else
  flask --app run:app seed-rbac
fi

python - <<'PY'
from run import app
from app.extensions.db import db
from app.kubernetes.tenant.capsule_handoff_start_writer import (
    _require_postgres_ledger_write_once_guards,
)
with app.app_context():
    assert db.engine.url.username == 'kaori_runtime'
    try:
        _require_postgres_ledger_write_once_guards(db.session)
    finally:
        db.session.rollback()
print('PASS: migrations, RBAC/admin and immutable Capsule runtime guard complete')
PY
