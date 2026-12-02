#!/bin/sh
# Fresh PostgreSQL initdb only; never reconfigure an existing server.
set +x
set -eu
umask 077
[ "${KAORI_BUNDLED_FRESH_BOOTSTRAP:-}" = true ] &&
  [ "${POSTGRES_DB:-}" = kaori ] || {
    echo 'ABORT: explicit fresh native server TLS initialization required' >&2
    exit 1
}
case "${KAORI_SERVER_NATIVE_TARGET:-}" in
    kaori-app-*) ;;
    *) echo 'ABORT: distinct native server target required' >&2; exit 1 ;;
esac
tls_dir="$PGDATA/kaori-secret-store-tls"
[ ! -e "$tls_dir" ] && [ ! -L "$tls_dir" ] || exit 1
mkdir -m 0700 "$tls_dir"
install -m 0600 /run/kaori/postgres-tls/server.key "$tls_dir/server.key"
install -m 0644 /run/kaori/postgres-tls/server.crt "$tls_dir/server.crt"
install -m 0644 /run/kaori/postgres-tls/ca.crt "$tls_dir/ca.crt"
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
psql -X -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres <<'SQL'
ALTER SYSTEM SET ssl = 'on';
ALTER SYSTEM SET ssl_cert_file = 'kaori-secret-store-tls/server.crt';
ALTER SYSTEM SET ssl_key_file = 'kaori-secret-store-tls/server.key';
ALTER SYSTEM SET ssl_min_protocol_version = 'TLSv1.2';
SQL
echo 'NATIVE_SERVER_FRESH_TLS_CONFIG=PASS; final TCP/TLS admission pending'
