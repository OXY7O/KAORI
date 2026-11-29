#!/bin/sh
set -eu

# PostgreSQL official entrypoint invokes this only during fresh initdb.
# 01-kaori-roles.sh must have already established canonical application roles.
[ "${KAORI_SECRET_STORE_FRESH:-}" = 1 ] || {
    echo 'ABORT: explicit fresh Secret Store target required' >&2
    exit 1
}
[ "${POSTGRES_USER:-}" = postgres ] && [ "${POSTGRES_DB:-}" = kaori ] || {
    echo 'ABORT: unexpected canonical PostgreSQL identities' >&2
    exit 1
}
case "${KAORI_SECRET_STORE_PASSWORD:-}" in
    ''|*[!0-9a-f]*) echo 'ABORT: missing fresh storage password' >&2; exit 1 ;;
esac
[ "${#KAORI_SECRET_STORE_PASSWORD}" -eq 64 ] || exit 1

psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres \
  -v kaori_secret_store_prepare=true \
  -f /opt/kaori-secret-store/prepare-storage-database.sql
psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
\getenv storage_password KAORI_SECRET_STORE_PASSWORD
ALTER ROLE kaori_secret_store LOGIN PASSWORD :'storage_password';
SQL
psql -X -v ON_ERROR_STOP=1 -U postgres -d kaori_secret_store \
  -f /opt/kaori-secret-store/provision-storage-schema.sql
psql -X -v ON_ERROR_STOP=1 -U postgres -d kaori_secret_store \
  -f /opt/kaori-secret-store/verify-storage-schema.sql

# Fresh-only: the temporary initdb server has no TCP listener. The final
# PostgreSQL process loads these settings at startup. Do not reload/alter
# the HBA or TLS configuration of a running existing deployment.
tls_dir="$PGDATA/kaori-secret-store-tls"
mkdir -m 0700 "$tls_dir"
install -m 0600 /run/kaori-fresh-pg-tls/server.key "$tls_dir/server.key"
install -m 0644 /run/kaori-fresh-pg-tls/server.crt "$tls_dir/server.crt"
install -m 0644 /run/kaori-fresh-pg-tls/ca.crt "$tls_dir/ca.crt"

hba=$(mktemp "$PGDATA/kaori-hba.XXXXXX")
{
    printf '%s\n' \
      'local all kaori_secret_store reject' \
      'hostssl kaori_secret_store kaori_secret_store samenet scram-sha-256' \
      'host all kaori_secret_store all reject'
    cat "$PGDATA/pg_hba.conf"
} > "$hba"
chmod 0600 "$hba"
mv "$hba" "$PGDATA/pg_hba.conf"

psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
ALTER SYSTEM SET ssl = 'on';
ALTER SYSTEM SET ssl_cert_file = 'kaori-secret-store-tls/server.crt';
ALTER SYSTEM SET ssl_key_file = 'kaori-secret-store-tls/server.key';
ALTER SYSTEM SET ssl_min_protocol_version = 'TLSv1.2';
SQL
echo 'PASS: fresh dedicated OpenBao storage prepared; final TLS session verification pending'
