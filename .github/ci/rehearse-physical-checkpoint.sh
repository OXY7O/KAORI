#!/bin/sh
# PostgreSQL physical checkpoint mechanism rehearsal (#6295).
# Run only inside the disposable checkpoint-postgres CI service as postgres.
set -eu
umask 077

mode="${KAORI_CI_PHYSICAL_CHECKPOINT:-}"
case "$mode" in
    1|2) ;;
    *) exit 1 ;;
esac
[ "${POSTGRES_DB:-}" = checkpoint_fixture ]
[ "${POSTGRES_USER:-}" = postgres ]
[ "$(id -un)" = postgres ]
[ "${PGDATA:-}" = /var/lib/postgresql/data ]

source_sql() {
    PGOPTIONS='-c statement_timeout=3000 -c lock_timeout=1000' \
        psql -X -w -h /var/run/postgresql -p 5432 -U postgres -v ON_ERROR_STOP=1 "$@"
}

[ "$(source_sql -At -d checkpoint_fixture -c 'SELECT current_database()')" = checkpoint_fixture ]
[ "$(source_sql -At -d checkpoint_fixture -c 'SHOW server_version_num' | cut -c1-2)" = 17 ]
[ "$(source_sql -At -d checkpoint_fixture -c 'SELECT pg_is_in_recovery()')" = f ]
[ "$(source_sql -At -d checkpoint_fixture -c "SELECT count(*) FROM pg_stat_progress_basebackup")" = 0 ]

work="$(mktemp -d /tmp/kaori-physical-checkpoint.XXXXXX)"
backup_pid=
phase=setup
cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        printf 'FAIL: physical checkpoint phase=%s exit=%s\n' "$phase" "$status" >&2
    fi
    if [ -n "$backup_pid" ]; then
        kill "$backup_pid" 2>/dev/null || true
        wait "$backup_pid" 2>/dev/null || true
    fi
    if [ -f "$work/data/postmaster.pid" ]; then
        pg_ctl -D "$work/data" -m immediate -w -t 15 stop >/dev/null 2>&1 || return 1
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
mkdir "$work/socket" "$work/wal"

if [ "$mode" = 1 ]; then
[ "$(source_sql -At -d checkpoint_fixture -c 'SELECT count(*) FROM public.openbao_kv_store')" = 0 ]
# Unique synthetic databases are part of this disposable cluster only.
# Never mutate the provider's real encrypted storage table.
source_sql -d checkpoint_fixture <<'SQL'
CREATE ROLE checkpoint_physical_reader LOGIN REPLICATION;
CREATE DATABASE checkpoint_app_fixture;
CREATE SCHEMA physical_fixture;
CREATE TABLE physical_fixture.marker (id integer PRIMARY KEY, value integer NOT NULL);
INSERT INTO physical_fixture.marker VALUES (1, 10);
CREATE TABLE physical_fixture.continuity (id integer PRIMARY KEY, state text NOT NULL, witness text, provider_version integer CHECK (provider_version > 0));
INSERT INTO physical_fixture.continuity (id, state) VALUES (1, 'idle');
SQL
source_sql -d checkpoint_app_fixture <<'SQL'
CREATE TABLE public.marker (id integer PRIMARY KEY, value integer NOT NULL);
INSERT INTO public.marker VALUES (1, 10);
CREATE TABLE public.provider_observation (id integer PRIMARY KEY, witness text, provider_version integer CHECK (provider_version > 0));
INSERT INTO public.provider_observation (id) VALUES (1);
SQL
else
    # Wait for the opt-in pytest case to initialize and authenticate the actual
    # disposable provider. The worker cannot authorize or initialize OpenBao.
    phase=provider-request
    deadline=$(( $(date +%s) + 1200 ))
    until [ "$(source_sql -At -d checkpoint_fixture -c 'SELECT state FROM physical_fixture.continuity WHERE id = 1')" = requested ]; do
        [ "$(date +%s)" -lt "$deadline" ]
        sleep 1
    done
    [ "$(source_sql -At -d checkpoint_fixture -c 'SELECT count(*) FROM public.openbao_kv_store')" -gt 0 ]
fi

phase=online-capture
# Matching tools run inside the source image; rate limit makes the overlap
# observable, not a production performance recommendation.
timeout 90 pg_basebackup -w -h /var/run/postgresql -p 5432 -U checkpoint_physical_reader \
    -D "$work/data" --format=plain --wal-method=stream --checkpoint=fast \
    --manifest-checksums=SHA256 --max-rate=4M >"$work/capture.log" 2>&1 &
backup_pid=$!
observed=0
for attempt in $(seq 1 100); do
    if [ "$(source_sql -At -d checkpoint_fixture -c "SELECT count(*) FROM pg_stat_progress_basebackup WHERE phase = 'streaming database files'")" = 1 ]; then
        observed=1
        printf 'Observed backup streaming at poll %s\n' "$attempt"
        break
    fi
    kill -0 "$backup_pid"
    sleep 0.1
done
[ "$observed" = 1 ]
if [ "$mode" = 1 ]; then
    source_sql -d checkpoint_app_fixture -c 'UPDATE public.marker SET value = 20 WHERE id = 1'
    source_sql -d checkpoint_fixture -c 'UPDATE physical_fixture.marker SET value = 20 WHERE id = 1'
else
    phase=provider-observation
    # Require the test's committed observation while the backup is still active.
    deadline=$(( $(date +%s) + 30 ))
    until [ "$(source_sql -At -d checkpoint_fixture -c 'SELECT state FROM physical_fixture.continuity WHERE id = 1')" = observed ]; do
        [ "$(date +%s)" -lt "$deadline" ]
        kill -0 "$backup_pid"
        sleep 0.1
    done
    provider_witness="$(source_sql -At -d checkpoint_fixture -c 'SELECT witness FROM physical_fixture.continuity WHERE id = 1')"
    application_witness="$(source_sql -At -d checkpoint_app_fixture -c 'SELECT witness FROM public.provider_observation WHERE id = 1')"
    printf '%s\n' "$provider_witness" | grep -Eq '^[a-f0-9]{32}-2$'
    [ "$application_witness" = "$provider_witness" ]
    provider_version="$(source_sql -At -d checkpoint_fixture -c 'SELECT provider_version FROM physical_fixture.continuity WHERE id = 1')"
    application_version="$(source_sql -At -d checkpoint_app_fixture -c 'SELECT provider_version FROM public.provider_observation WHERE id = 1')"
    printf '%s\n' "$provider_version" | grep -Eq '^[1-9][0-9]*$'
    [ "$application_version" = "$provider_version" ]
fi
[ "$(source_sql -At -d checkpoint_fixture -c "SELECT count(*) FROM pg_stat_progress_basebackup WHERE phase = 'streaming database files'")" = 1 ]
wait "$backup_pid" || { cat "$work/capture.log"; exit 1; }
backup_pid=
if [ "$mode" = 1 ]; then
    printf '%s\n' 'PASS: committed synthetic writes during online base backup'
else
    printf '%s\n' 'PASS: actual provider observation committed during physical capture'
fi

phase=manifest-and-wal
# Verify the manifest and required WAL before ever starting the restored copy.
timeout 45 pg_verifybackup --exit-on-error "$work/data"
cp "$work/data/PG_VERSION" "$work/version"
printf '\ncorrupted\n' >> "$work/data/PG_VERSION"
if timeout 45 pg_verifybackup --exit-on-error "$work/data" >"$work/corrupt.log" 2>&1; then
    echo 'ERROR: corrupted backup accepted' >&2
    exit 1
else
    [ "$?" -eq 1 ]
fi
cp "$work/version" "$work/data/PG_VERSION"
# Remove the archived WAL segments temporarily and require a genuine verifier
# rejection, not a timeout. Restore all files before the second verification.
for segment in "$work/data/pg_wal/"????????????????????????; do
    [ -f "$segment" ] || continue
    mv "$segment" "$work/wal/"
done
[ "$(find "$work/wal" -type f | wc -l)" -gt 0 ]
if timeout 45 pg_verifybackup --exit-on-error "$work/data" >"$work/missing-wal.log" 2>&1; then
    echo 'ERROR: missing WAL accepted' >&2
    exit 1
else
    [ "$?" -eq 1 ]
fi
mv "$work/wal/"* "$work/data/pg_wal/"
timeout 45 pg_verifybackup --exit-on-error "$work/data"
printf '%s\n' 'PASS: manifest integrity and missing-WAL rejection'

phase=restore
# Changes after the backup end must not appear in the restored cluster.
if [ "$mode" = 1 ]; then
    source_sql -d checkpoint_app_fixture -c 'UPDATE public.marker SET value = 30 WHERE id = 1'
    source_sql -d checkpoint_fixture -c 'UPDATE physical_fixture.marker SET value = 30 WHERE id = 1'
else
    source_sql -d checkpoint_app_fixture -c "UPDATE public.provider_observation SET witness = 'source-only', provider_version = NULL WHERE id = 1"
    source_sql -d checkpoint_fixture -c "UPDATE physical_fixture.continuity SET state = 'captured', witness = 'source-only', provider_version = NULL WHERE id = 1 AND state = 'observed'"
fi
[ ! -e "$work/data/standby.signal" ]
[ ! -e "$work/data/recovery.signal" ]
restore_socket="$work/socket"
if [ "$mode" = 2 ]; then
    restore_socket=/checkpoint-restore/socket
    [ -d "$restore_socket" ]
    [ ! -e "$restore_socket/.s.PGSQL.55432" ]
fi
cat >"$work/restore-pg_hba.conf" <<'HBA'
local all postgres peer
local checkpoint_fixture checkpoint_provider scram-sha-256
HBA
pg_ctl -D "$work/data" -l "$work/restore.log" -w -t 30 \
    -o "-c listen_addresses='' -c unix_socket_directories=$restore_socket -c hba_file=$work/restore-pg_hba.conf -p 55432 -c archive_mode=off" start
restore_sql() {
    PGOPTIONS='-c statement_timeout=3000' \
        psql -X -w -h "$restore_socket" -p 55432 -U postgres -v ON_ERROR_STOP=1 "$@"
}
[ "$(restore_sql -At -d checkpoint_fixture -c 'SHOW listen_addresses')" = '' ]
[ "$(restore_sql -At -d checkpoint_fixture -c 'SELECT pg_is_in_recovery()')" = f ]
[ "$(restore_sql -At -d checkpoint_fixture -c 'SELECT system_identifier FROM pg_control_system()')" = "$(source_sql -At -d checkpoint_fixture -c 'SELECT system_identifier FROM pg_control_system()')" ]
if [ "$mode" = 1 ]; then
    [ "$(restore_sql -At -d checkpoint_app_fixture -c 'SELECT value FROM public.marker WHERE id = 1')" = 20 ]
    [ "$(restore_sql -At -d checkpoint_fixture -c 'SELECT value FROM physical_fixture.marker WHERE id = 1')" = 20 ]
else
    [ "$(restore_sql -At -d checkpoint_fixture -c 'SELECT state FROM physical_fixture.continuity WHERE id = 1')" = observed ]
    [ "$(restore_sql -At -d checkpoint_app_fixture -c 'SELECT witness FROM public.provider_observation WHERE id = 1')" = "$provider_witness" ]
    [ "$(restore_sql -At -d checkpoint_fixture -c 'SELECT witness FROM physical_fixture.continuity WHERE id = 1')" = "$provider_witness" ]
    restore_application_version="$(restore_sql -At -d checkpoint_app_fixture -c 'SELECT provider_version FROM public.provider_observation WHERE id = 1')"
    [ "$restore_application_version" = "$provider_version" ]
    [ "$(restore_sql -At -d checkpoint_fixture -c 'SELECT provider_version FROM physical_fixture.continuity WHERE id = 1')" = "$provider_version" ]
    [ "$(source_sql -At -d checkpoint_app_fixture -c 'SELECT witness FROM public.provider_observation WHERE id = 1')" = source-only ]
    [ "$(source_sql -At -d checkpoint_fixture -c 'SELECT witness FROM physical_fixture.continuity WHERE id = 1')" = source-only ]
    printf '%s\n' 'PASS: correlated application and provider observations replayed from the same capture'
    [ "$(restore_sql -At -d checkpoint_fixture -c 'SELECT count(*) FROM public.openbao_kv_store')" -gt 0 ]
    [ "$(restore_sql -At -d checkpoint_app_fixture -c 'SELECT value FROM public.marker WHERE id = 1')" = 30 ]
    [ "$(restore_sql -At -d checkpoint_fixture -c 'SELECT value FROM physical_fixture.marker WHERE id = 1')" = 30 ]
fi
[ "$(source_sql -At -d checkpoint_app_fixture -c 'SELECT value FROM public.marker WHERE id = 1')" = 30 ]
[ "$(source_sql -At -d checkpoint_fixture -c 'SELECT value FROM physical_fixture.marker WHERE id = 1')" = 30 ]
[ "$(restore_sql -At -d checkpoint_fixture -c "SELECT rolreplication AND NOT rolsuper FROM pg_roles WHERE rolname = 'checkpoint_physical_reader'")" = t ]
if [ "$mode" = 2 ]; then
    phase=provider-restore-proof
    [ "$(source_sql -qAt -d checkpoint_fixture -c "UPDATE physical_fixture.continuity SET state = 'restore-ready', provider_version = $restore_application_version WHERE id = 1 AND state = 'captured' RETURNING state")" = restore-ready ]
    deadline=$(( $(date +%s) + 75 ))
    until [ "$(source_sql -At -d checkpoint_fixture -c 'SELECT state FROM physical_fixture.continuity WHERE id = 1')" = restored-proven ]; do
        [ "$(date +%s)" -lt "$deadline" ]
        sleep 0.1
    done
    printf '%s\n' 'PASS: isolated OpenBao unsealed with original synthetic custody and authenticated the captured witness'
    printf '%s\n' 'PASS: captured KV version matched the restored application reference; newer source version was absent'
    printf '%s\n' 'PASS: recovered-only writes isolated; restored provider sealed; source continuity verified'
fi
phase=restore-cleanup
pg_ctl -D "$work/data" -m fast -w -t 15 stop
[ ! -S "$restore_socket/.s.PGSQL.55432" ]
[ "$(source_sql -At -d checkpoint_fixture -c 'SELECT pg_is_in_recovery()')" = f ]
printf '%s\n' 'PASS: socket-only restore, WAL replay across two databases, source separation and role scope'
if [ "$mode" = 2 ]; then
    source_sql -d checkpoint_fixture -c "UPDATE physical_fixture.continuity SET state = 'verified' WHERE id = 1 AND state = 'restored-proven'"
    printf '%s\n' 'PASS: actual-provider physical archive verified and socket-only PostgreSQL restore completed'
fi
