#!/bin/sh
# Explicit server storage operator job; no app ENV, no provider root token.
set +x
set -eu
umask 077
fail() { printf 'ABORT: native server storage: %s\n' "$*" >&2; exit 1; }
[ "$#" = 1 ] || fail 'select prepare or verify'
action="$1"
case "$action" in prepare|verify) ;; *) fail 'unsupported action' ;; esac
case "${KAORI_SERVER_NATIVE_TARGET:-}" in kaori-app-*) ;; *) fail 'distinct target required' ;; esac
[ "${POSTGRES_DB:-}" = kaori ] && [ -n "${POSTGRES_USER:-}" ] &&
  [ -n "${POSTGRES_PASSWORD:-}" ] || fail 'independent DBA authority required'
[ "$POSTGRES_USER" != kaori_runtime ] && [ "$POSTGRES_USER" != kaori_migrator ] &&
  [ "$POSTGRES_USER" != kaori_secret_store ] || fail 'unexpected DBA identity'
# Exact dedicated DSN from the independently held provider service root.
prefix='postgresql://kaori_secret_store:'
suffix='@postgres:5432/kaori_secret_store?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem'
case "${BAO_PG_CONNECTION_URL:-}" in "$prefix"*"$suffix") ;; *) fail 'unqualified provider storage DSN' ;; esac
storage_password=${BAO_PG_CONNECTION_URL#"$prefix"}
storage_password=${storage_password%"$suffix"}
case "$storage_password" in ''|*[!0-9a-f]*) fail 'unqualified provider storage root' ;; esac
[ "${#storage_password}" = 64 ] && [ "$storage_password" != "$POSTGRES_PASSWORD" ] ||
  fail 'independent provider storage root required'
export PGHOST=postgres PGPORT=5432 PGSSLMODE=verify-full PGSSLROOTCERT=/run/kaori/postgres-ca.crt
export PGPASSWORD="$POSTGRES_PASSWORD"
sql=/opt/kaori-secret-store
# Require actual TLS on the independent DBA connection before any DDL.
psql -X -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -At <<'SQL'
DO $$ BEGIN
  IF pg_is_in_recovery() OR NOT EXISTS (
    SELECT 1 FROM pg_stat_ssl WHERE pid=pg_backend_pid() AND ssl
      AND version IN ('TLSv1.2','TLSv1.3')
  ) OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=current_user AND rolsuper) THEN
    RAISE EXCEPTION 'Unqualified DBA session';
  END IF;
END $$;
SQL
if [ "$action" = prepare ]; then
  [ "${KAORI_BUNDLED_FRESH_BOOTSTRAP:-}" = true ] || fail 'explicit virgin bootstrap required'
  [ -t 0 ] || fail 'private interactive terminal required'
  printf 'Confirm distinct fresh server target %s: ' "$KAORI_SERVER_NATIVE_TARGET"
  IFS= read -r confirmation
  [ "$confirmation" = "$KAORI_SERVER_NATIVE_TARGET" ] || fail 'target confirmation rejected'
  psql -X -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
    -v kaori_secret_store_prepare=true -f "$sql/prepare-storage-database.sql"
  export KAORI_STORAGE_PASSWORD="$storage_password"
  # Do not display password SQL or diagnostics. Failure retains state for review.
  if ! psql -X -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres >/dev/null 2>&1 <<'SQL'
BEGIN;
SET LOCAL log_statement = 'none';
SET LOCAL log_min_error_statement = 'panic';
SET LOCAL log_parameter_max_length = 0;
SET LOCAL log_parameter_max_length_on_error = 0;
SET LOCAL password_encryption = 'scram-sha-256';
\getenv storage_password KAORI_STORAGE_PASSWORD
ALTER ROLE kaori_secret_store LOGIN PASSWORD :'storage_password';
COMMIT;
SQL
  then fail 'storage credential admission incomplete; preserve state'; fi
  unset KAORI_STORAGE_PASSWORD
  psql -X -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d kaori_secret_store \
    -f "$sql/provision-storage-schema.sql"
fi
psql -X -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d kaori_secret_store \
  -f "$sql/verify-storage-schema.sql"
export PGPASSWORD="$storage_password"
psql -X -w -v ON_ERROR_STOP=1 -U kaori_secret_store -d kaori_secret_store \
  -f "$sql/verify-storage-transport.sql"
if PGSSLMODE=disable psql -X -w -U kaori_secret_store -d kaori_secret_store \
    -c 'SELECT 1' >/dev/null 2>&1; then
  fail 'cleartext storage connection accepted'
fi
unset PGPASSWORD storage_password POSTGRES_PASSWORD BAO_PG_CONNECTION_URL
echo 'NATIVE_SERVER_STORAGE=PASS; dedicated schema, verify-full TLS and cleartext denial'
