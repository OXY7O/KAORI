#!/bin/sh
# Verify final TCP server and KAORI's bootstrap identity, not just socket liveness.
set -eu
[ -n "${POSTGRES_PASSWORD:-}" ] || exit 1
export PGPASSWORD="$POSTGRES_PASSWORD" PGCONNECT_TIMEOUT=3
query() {
    psql -X -w -qAt -v ON_ERROR_STOP=1 -h 127.0.0.1 -U postgres -d "$1" -c "$2" 2>/dev/null
}
# The official image's temporary initdb server is socket-only. A partial
# initialization that restarts without executing the role scripts stays unhealthy.
pg_isready -q -h 127.0.0.1 -U postgres -d kaori || exit 1
roles=$(query kaori "
SELECT (
    (SELECT count(*) FROM pg_roles
     WHERE rolname IN ('kaori_migrator', 'kaori_runtime')
       AND rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)) = 2
    AND EXISTS (SELECT 1 FROM pg_database WHERE datname = 'kaori' AND pg_get_userbyid(datdba) = 'kaori_migrator')
    AND EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'public' AND pg_get_userbyid(nspowner) = 'kaori_migrator')
);") || { echo 'KAORI PostgreSQL application readiness query failed'; exit 1; }
[ "$roles" = t ] || { echo 'KAORI PostgreSQL application roles or ownership not ready'; exit 1; }
if [ "${KAORI_SECRET_STORE_FRESH:-}" = 1 ]; then
    storage=$(query kaori_secret_store "
SELECT (
    current_setting('ssl') = 'on'
    AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kaori_secret_store' AND rolcanlogin
                AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))
    AND EXISTS (SELECT 1 FROM pg_database WHERE datname = 'kaori_secret_store'
                AND pg_get_userbyid(datdba) = 'kaori_secret_store_owner')
    AND to_regclass('public.openbao_kv_store') IS NOT NULL
);") || { echo 'KAORI PostgreSQL dedicated storage readiness query failed'; exit 1; }
    [ "$storage" = t ] || { echo 'KAORI PostgreSQL dedicated storage or TLS not ready'; exit 1; }
fi
