# Physical checkpoint candidate (#6317), sourced under the native lifecycle lock.
# The archive contains the whole disposable PostgreSQL cluster, including
# database role verifiers and the database TLS key. It is private operator
# evidence, not a portable offline checkpoint or an eligible rollback receipt.

require_native_physical_source() {
  [[ "$external_postgres" = false && "$report_active" = false && "$archive_active" = false &&
     "$report_database_profile" = false && -z "${KAORI_LOCAL_WEB_PORT:-}" &&
     "$KAORI_NETWORK_NAME" = "$project" && "$KAORI_COMPOSE_PROJECT" = "$project" ]] ||
    fail 'physical checkpoint requires a private bundled Local source'
  if [[ "$action" = --native-cloud-upgrade ]]; then
    [[ "$project" = kaori-app-cloud && "${cloud_upgrade_authorized:-false}" = true &&
       "$(grep -Fxc 'KAORI_PUBLIC_BASE_URL=https://app.kaori.cloud' "$KAORI_APP_ENV_FILE")" = 1 ]] ||
      fail 'Cloud physical capture requires reviewed upgrade admission'
  elif [[ "$action" = --native-cloud-stable-capture-internal ]]; then
    [[ "$project" = kaori-app-cloud && "${cloud_stable_capture_authorized:-false}" = true &&
       "$(grep -Fxc 'KAORI_PUBLIC_BASE_URL=https://app.kaori.cloud' "$KAORI_APP_ENV_FILE")" = 1 &&
       -f "$KAORI_STATE_DIR/native-stable-transition-pending" && ! -L "$KAORI_STATE_DIR/native-stable-transition-pending" ]] ||
      fail 'Cloud stable capture requires separate production intent'
  else
    [[ ( "$action" = --native-physical-checkpoint-qualification || "$action" = --native-physical-restore-proof ) &&
       "$project" =~ ^kaori-app-uat-recovery-source-[a-z0-9]{1,16}$ &&
       "$(grep -Fxc "KAORI_PUBLIC_BASE_URL=https://$project.invalid" "$KAORI_APP_ENV_FILE")" = 1 ]] ||
      fail 'physical checkpoint requires an isolated bundled Local recovery source'
  fi
}

physical_infrastructure_identity() {
  local service cid
  for service in postgres redis secret-store; do
    cid=$("${compose[@]}" ps -q "$service") || return 1
    [[ "$cid" =~ ^[0-9a-f]{12,64}$ ]] || return 1
    docker inspect --format '{{.Id}} {{.State.Running}} {{.State.StartedAt}} {{.RestartCount}}' "$cid" || return 1
  done
}

assert_native_physical_storage_only() {
  local inventory endpoints expected_endpoints
  inventory=$(docker ps --filter "label=com.docker.compose.project=$project" \
    --format '{{.Label "com.docker.compose.service"}}' | LC_ALL=C sort) ||
    fail 'physical checkpoint storage inventory unavailable'
  [[ "$inventory" = "$(printf '%s\n' postgres redis secret-store)" ]] ||
    fail 'physical checkpoint requires only PostgreSQL, Redis and OpenBao running'
  # Docker appends its own newline to the template's println output.
  # Remove empty records before sorting, never discard a nonempty endpoint.
  endpoints=$(docker network inspect --format '{{range $id, $_ := .Containers}}{{println $id}}{{end}}' "$KAORI_NETWORK_NAME" | sed '/^$/d' | LC_ALL=C sort) ||
    fail 'physical checkpoint network inventory unavailable'
  expected_endpoints=$(physical_infrastructure_identity | awk '{print $1}' | LC_ALL=C sort) ||
    fail 'physical checkpoint endpoint identity unavailable'
  [[ "$endpoints" = "$expected_endpoints" ]] || fail 'unexpected physical checkpoint network endpoint'
  [[ "$(query_db postgres "SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid() AND (datname IS DISTINCT FROM 'kaori_secret_store' OR usename IS DISTINCT FROM 'kaori_secret_store')")" = 0 ]] ||
    fail 'unexpected PostgreSQL client during physical checkpoint'
}

assert_native_physical_cluster() {
  local major
  major=$(query_db postgres "SELECT current_setting('server_version_num')::int / 10000") ||
    fail 'PostgreSQL major version unavailable'
  [[ "$major" = 16 || "$major" = 17 ]] ||
    fail 'physical checkpoint supports PostgreSQL 16 and 17 only'
  [[
     "$(query_db postgres 'SELECT pg_is_in_recovery()')" = f &&
     "$(query_db postgres 'SELECT datname FROM pg_database ORDER BY datname COLLATE "C"')" = "$(printf '%s\n' kaori kaori_secret_store postgres template0 template1)" &&
     "$(query_db postgres 'SELECT spcname FROM pg_tablespace ORDER BY spcname COLLATE "C"')" = "$(printf '%s\n' pg_default pg_global)" &&
     "$(query_db postgres 'SELECT count(*) FROM pg_stat_progress_basebackup')" = 0 &&
     "$(query_db postgres 'SELECT count(*) FROM pg_replication_slots')" = 0 ]] ||
    fail 'physical checkpoint requires a dedicated primary PostgreSQL cluster without foreign databases, tablespaces or replication'
}

# Replay the exact captured archive under the existing lifecycle lock.
# This is only PostgreSQL recovery proof; no OpenBao or app activation.
verify_native_physical_restore_candidate() {
  require_native_physical_source
  [[ "$action" = --native-cloud-upgrade || "$action" = --native-cloud-stable-capture-internal || ( -t 0 && -t 1 && -t 2 ) ]] || fail 'private operator terminal required'
  require_qualified
  assert_native_physical_storage_only
  assert_native_physical_cluster
  observe || fail 'provider unavailable'
  [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] ||
    fail 'original provider identity or seal differs'
  local physical digest extra original_system receipt current_infra available bytes
  receipt="$KAORI_STATE_DIR/native-physical-checkpoint-captured"
  private_checkpoint_file "$receipt"
  private_checkpoint_file "$KAORI_STATE_DIR/native-physical-checkpoint-pending"
  read -r physical digest extra < "$receipt"
  [[ "$physical" = "$KAORI_BACKUP_DIR"/physical-candidate.* && -z "$extra" &&
     "$digest" =~ ^[0-9a-f]{64}$ && -d "$physical" && ! -L "$physical" &&
     "$(readlink -f -- "$physical")" = "$physical" &&
     "$(dirname -- "$physical")" = "$KAORI_BACKUP_DIR" &&
     "$(stat -c %u:%a "$physical")" = 0:700 ]] || fail 'private captured archive required'
  local file
  local -a payload=(checkpoint-format source-binding infrastructure-images startup-versions proxy-fingerprints postgres-cluster.tar archive-recovery-catalog.json instance.tar)
  for file in "${payload[@]}" SHA256SUMS; do private_checkpoint_file "$physical/$file"; done
  [[ "$(find "$physical" -mindepth 1 -maxdepth 1 -printf '.\n' | wc -l)" = "$((${#payload[@]}+1))" &&
     "$(sha256sum "$physical/SHA256SUMS" | cut -d ' ' -f1)" = "$digest" ]] || fail 'physical archive inventory or receipt differs'
  (cd "$physical"; sha256sum "${payload[@]}" | cmp -s - SHA256SUMS) || fail 'physical archive checksum mismatch'
  original_system=$(query_db postgres 'SELECT system_identifier FROM pg_control_system()')
  [[ "$original_system" =~ ^[0-9]+$ &&
     "$(cat "$physical/checkpoint-format")" = native-server-physical-candidate-v1 &&
     "$(cat "$physical/source-binding")" = "$binding $cluster $original_system" &&
     "$(cat "$KAORI_STATE_DIR/native-physical-checkpoint-pending")" = "$binding $cluster $original_system" &&
     "$(cat "$physical/infrastructure-images")" = "$(printf '%s\n' "$KAORI_POSTGRES_IMAGE" "$KAORI_SECRET_STORE_IMAGE" "$KAORI_REDIS_IMAGE")" ]] ||
    fail 'physical archive source identity differs'
  version_refs
  [[ "$(cat "$physical/startup-versions")" = "$(printf '%s\n' "${refs[@]}")" ]] || fail 'physical archive startup selectors differ'
  [[ "$(cat "$physical/proxy-fingerprints")" = "$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER")" ]] ||
    fail 'physical archive proxy custody differs'
  validate_instance_archive "$physical/instance.tar"
  python3 - "$physical/postgres-cluster.tar" <<'PY'
import pathlib, sys, tarfile
with tarfile.open(sys.argv[1], "r:") as archive:
    seen = set()
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or path in seen or not (member.isfile() or member.isdir()):
            raise SystemExit("ABORT: unsupported physical archive member")
        seen.add(path)
    if not {pathlib.PurePosixPath(x) for x in ("PG_VERSION", "backup_manifest", "pg_wal")} <= seen:
        raise SystemExit("ABORT: incomplete physical archive")
PY
  local db_admin pg_major
  pg_major=$(query_db postgres "SELECT current_setting('server_version_num')::int / 10000") ||
    fail 'PostgreSQL major version unavailable'
  [[ "$pg_major" = 16 || "$pg_major" = 17 ]] || fail 'unsupported PostgreSQL replay major'
  db_admin=$("${compose[@]}" exec -T postgres sh -ec 'printf "%s" "$POSTGRES_USER"')
  [[ "$db_admin" =~ ^[a-z_][a-z0-9_]{0,62}$ ]] || fail 'unexpected database administrator identity'
  bytes=$(stat -c %s "$physical/postgres-cluster.tar")
  local docker_root
  docker_root=$(docker info --format '{{.DockerRootDir}}') || fail 'Docker storage location unavailable'
  [[ "$docker_root" = /* && -d "$docker_root" ]] || fail 'local Docker storage required'
  available=$(df -Pk "$docker_root" | awk 'NR==2 {print $4}')
  [[ "$bytes" =~ ^[1-9][0-9]*$ && "$available" =~ ^[0-9]+$ ]] || fail 'restore capacity unavailable'
  (( available > 3 * (bytes / 1024 + 1) + 1048576 )) || fail 'insufficient isolated restore storage'
  current_infra=$(physical_infrastructure_identity) || fail 'source infrastructure identity unavailable'
  if [[ "$action" != --native-cloud-upgrade && "$action" != --native-cloud-stable-capture-internal ]]; then
    confirm 'Replay captured archive and prepare independent recovery; the disposable source will stop after proof'
  fi
  record "$KAORI_STATE_DIR/native-physical-restore-proof-attempted" "$digest $original_system"
  local derived
  derived=$(mktemp -d "$KAORI_BACKUP_DIR/physical-recovery.XXXXXXXX")
  # No source mount, host socket, network, published port or provider
  # credential. All database diagnostics stay inside the disposable volume.
  docker run --rm -i --pull never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --log-driver none --user postgres \
    --mount type=volume,destination=/var/lib/postgresql/data \
    --tmpfs /tmp:rw,noexec,nosuid,size=16m \
    --entrypoint sh "$KAORI_POSTGRES_IMAGE" -ec '
      set +x
      umask 077
      test "$PGDATA" = /var/lib/postgresql/data
      work=$(mktemp -d "$PGDATA/restore-proof.XXXXXXXX")
      mkdir "$work/data" "$work/socket"
      cleanup() {
        if test -f "$work/data/postmaster.pid"; then
          pg_ctl -D "$work/data" -m immediate -w -t 15 stop >/dev/null 2>&1 || return 1
        fi
      }
      trap cleanup EXIT
      trap "exit 1" HUP INT TERM
      timeout -k 10 120 tar --no-same-owner -xf - -C "$work/data"
      timeout -k 10 120 pg_verifybackup --exit-on-error "$work/data" >"$work/verify.log" 2>&1
      test "$(cat "$work/data/PG_VERSION")" = "$4"
      test "$(postgres -V | cut -d" " -f3 | cut -d. -f1)" = "$4"
      test ! -e "$work/data/standby.signal"
      test ! -e "$work/data/recovery.signal"
      printf "local all %s trust\n" "$1" > "$work/hba"
      pg_ctl -D "$work/data" -l "$work/restore.log" -w -t 45 \
        -o "-c listen_addresses= -c unix_socket_directories=$work/socket -c unix_socket_permissions=0700 -c hba_file=$work/hba -c ssl=off -c archive_mode=off -c restore_command= -p 55432" start >/dev/null 2>&1
      sql() {
        dbuser="$1"; shift
        PGOPTIONS="-c statement_timeout=5000 -c default_transaction_read_only=on" \
          timeout 15 psql -X -w -h "$work/socket" -p 55432 -U "$dbuser" -At -v ON_ERROR_STOP=1 "$@"
      }
      test "$(sql "$1" -d postgres -c "SHOW listen_addresses")" = ""
      test "$(sql "$1" -d postgres -c "SELECT pg_is_in_recovery()")" = f
      test "$(sql "$1" -d postgres -c "SHOW server_version_num" | cut -c1-2)" = "$4"
      test "$(sql "$1" -d postgres -c "SELECT system_identifier FROM pg_control_system()")" = "$2"
      test "$(sql "$1" -d kaori -c "SELECT count(*) FROM public.alembic_version")" -gt 0
      test "$(sql "$1" -d kaori -c "SELECT cluster_id FROM public.openbao_instances WHERE internal_slot=chr(98)||chr(117)||chr(110)||chr(100)||chr(108)||chr(101)||chr(100)")" = "$3"
      test "$(sql "$1" -d kaori_secret_store -c "SELECT count(*) FROM public.openbao_kv_store")" -gt 0
      # Export both databases from the same replayed physical snapshot.
      mkdir "$work/export"
      timeout -k 10 180 pg_dump -w -h "$work/socket" -p 55432 -U "$1" \
        -d kaori --format=custom --no-owner --no-acl > "$work/export/kaori.dump"
      timeout -k 10 180 pg_dump -w -h "$work/socket" -p 55432 -U "$1" \
        -d kaori_secret_store --format=custom --data-only \
        --table=public.openbao_kv_store --no-owner --no-acl > "$work/export/openbao.dump"
      pg_restore --list "$work/export/kaori.dump" >/dev/null
      pg_restore --list "$work/export/openbao.dump" >/dev/null
      pg_ctl -D "$work/data" -m fast -w -t 15 stop >/dev/null 2>&1
      printf "%s\n" NATIVE_PHYSICAL_WAL_REPLAY=PASS > "$work/export/replay-result"
      timeout -k 10 120 tar -C "$work/export" -cf - kaori.dump openbao.dump replay-result
    ' proof "$db_admin" "$original_system" "$cluster" "$pg_major" \
    < "$physical/postgres-cluster.tar" > "$derived/replay-export.tar" 2>/dev/null ||
    fail 'isolated PostgreSQL restore proof failed; preserve attempt and archive'
  python3 - "$derived" <<'PY'
import os, pathlib, shutil, sys, tarfile
root = pathlib.Path(sys.argv[1])
expected = {"kaori.dump", "openbao.dump", "replay-result"}
with tarfile.open(root / "replay-export.tar", "r:") as archive:
    entries = archive.getmembers()
    if len(entries) != len(expected) or {item.name for item in entries} != expected:
        raise SystemExit("ABORT: replay payload inventory differs")
    for item in entries:
        if not item.isfile() or item.size <= 0:
            raise SystemExit("ABORT: invalid replay payload")
        fd = os.open(root / item.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out, archive.extractfile(item) as source:
            shutil.copyfileobj(source, out)
if (root / "replay-result").read_bytes() != b"NATIVE_PHYSICAL_WAL_REPLAY=PASS\n":
    raise SystemExit("ABORT: replay evidence differs")
PY
  private_checkpoint_file "$derived/kaori.dump"
  private_checkpoint_file "$derived/openbao.dump"
  rm -- "$derived/replay-export.tar" "$derived/replay-result"
  assert_native_physical_storage_only
  [[ "$(physical_infrastructure_identity)" = "$current_infra" ]] || fail 'source infrastructure changed'
  observe || fail 'source provider unavailable after proof'
  [[ "$sealed" = false && "$observed_cluster" = "$cluster" ]] || fail 'source provider continuity differs'
  (cd "$physical"; sha256sum "${payload[@]}" | cmp -s - SHA256SUMS) || fail 'physical archive changed'
  record "$KAORI_STATE_DIR/native-physical-restore-proof-verified" "$digest $original_system"
  # Distinct provenance; do not reinterpret this as an offline checkpoint.
  printf '%s\n' "$project" > "$derived/source-project"
  printf '%s\n' "$sha" > "$derived/source-sha"
  printf '%s\n' "$image" > "$derived/app-image"
  printf '%s\n' "$KAORI_SECRET_STORE_IMAGE" > "$derived/provider-image"
  printf '%s\n' "$KAORI_POSTGRES_IMAGE" > "$derived/postgres-image"
  printf '%s\n' "$KAORI_REDIS_IMAGE" > "$derived/redis-image"
  printf '%s\n' "$cluster" > "$derived/cluster-id"
  sha256sum "$KAORI_APP_ENV_FILE" | cut -d ' ' -f1 > "$derived/app-config.sha256"
  printf '%s\n' native-server-physical-derived-v1 > "$derived/checkpoint-format"
  printf '%s\n' "$digest" > "$derived/physical-parent.sha256"
  for file in startup-versions instance.tar archive-recovery-catalog.json; do
    cp -- "$physical/$file" "$derived/$file"
  done
  local -a derived_manifest=("${checkpoint_manifest_v1[@]}" archive-recovery-catalog.json physical-parent.sha256)
  for file in "${derived_manifest[@]}"; do private_checkpoint_file "$derived/$file"; done
  (cd "$derived"; sha256sum "${derived_manifest[@]}" > SHA256SUMS; sha256sum -c --status SHA256SUMS)
  private_checkpoint_file "$derived/SHA256SUMS"
  local derived_hash
  derived_hash=$(sha256sum "$derived/SHA256SUMS" | cut -d ' ' -f1)
  # Stop only the disposable rehearsal source after live capture/replay.
  if [[ "$action" != --native-cloud-upgrade && "$action" != --native-cloud-stable-capture-internal ]]; then
    "${compose[@]}" stop secret-store postgres redis
    [[ -z "$(docker ps -q --filter "label=com.docker.compose.project=$project")" ]] ||
      fail 'disposable source not fully stopped'
  fi
  record "$KAORI_STATE_DIR/native-checkpoint-certificates-$derived_hash" \
    "$project $cluster $derived_hash $(cat "$physical/proxy-fingerprints")"
  record "$KAORI_STATE_DIR/native-physical-recovery-pointer" "$derived"
  record "$KAORI_STATE_DIR/native-physical-recovery-lineage" "$digest $derived_hash"
  echo 'NATIVE_PHYSICAL_WAL_REPLAY=PASS; PROVIDER_RECOVERY=NOT_ADMITTED; RUNTIME=FENCED; RECOVERY_ELIGIBILITY=NOT_ADMITTED'
  printf 'Independent disposable recovery input: %s\n' "$derived"
}

capture_native_physical_checkpoint_candidate() {
  require_native_physical_source
  [[ "$action" = --native-cloud-upgrade || "$action" = --native-cloud-stable-capture-internal || ( -t 0 && -t 1 && -t 2 ) ]] || fail 'private operator terminal required'
  require_qualified
  verify_container_identity
  observe || fail 'provider unavailable'
  verify_all
  version_refs
  compare_startup_material
  assert_native_physical_cluster
  local original_infra original_certificates original_system estimate available scratch replication_system docker_root replay_available
  original_infra=$(physical_infrastructure_identity) || fail 'infrastructure identity unavailable'
  [[ "$(grep -c ' true ' <<< "$original_infra")" = 3 ]] || fail 'infrastructure not running'
  original_certificates=$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER") ||
    fail 'original proxy certificate custody not qualified'
  original_system=$(query_db postgres 'SELECT system_identifier FROM pg_control_system()')
  [[ "$original_system" =~ ^[0-9]+$ ]] || fail 'PostgreSQL identity unavailable'
  # Check the exact local replication connection used by pg_basebackup
  # before creating an attempt receipt or stopping any writer.
  replication_system=$("${compose[@]}" exec -T --user postgres postgres sh -ec '
    timeout 10 psql -X -w -At -v ON_ERROR_STOP=1 \
      "host=/var/run/postgresql user=$POSTGRES_USER replication=true" -c IDENTIFY_SYSTEM
  ') || fail 'local PostgreSQL replication connection is unavailable'
  [[ "${replication_system%%|*}" = "$original_system" ]] || fail 'replication connection identity differs'
  [[ -d "$KAORI_BACKUP_DIR" && ! -L "$KAORI_BACKUP_DIR" &&
     "$(readlink -f -- "$KAORI_BACKUP_DIR")" = "$KAORI_BACKUP_DIR" &&
     "$(stat -c %u:%a "$KAORI_BACKUP_DIR")" = 0:700 ]] || fail 'private backup directory required'
  # The source container scratch and host archive may share the same disk.
  # Conservative admission estimate, not a guarantee of available WAL space.
  estimate=$("${compose[@]}" exec -T --user postgres postgres sh -ec '
    test "$PGDATA" = /var/lib/postgresql/data
    du -sk "$PGDATA" | cut -f1
  ')
  available=$(df -Pk "$KAORI_BACKUP_DIR" | awk 'NR==2 {print $4}')
  scratch=$("${compose[@]}" exec -T --user postgres postgres df -Pk /tmp | awk 'NR==2 {print $4}')
  [[ "$estimate" =~ ^[1-9][0-9]*$ && "$available" =~ ^[0-9]+$ && "$scratch" =~ ^[0-9]+$ ]] ||
    fail 'physical checkpoint disk estimate unavailable'
  docker_root=$(docker info --format '{{.DockerRootDir}}') || fail 'Docker storage location unavailable'
  [[ "$docker_root" = /* && -d "$docker_root" ]] || fail 'local Docker storage required'
  replay_available=$(df -Pk "$docker_root" | awk 'NR==2 {print $4}')
  [[ "$replay_available" =~ ^[0-9]+$ ]] || fail 'replay capacity unavailable'
  # Capture, archive, replay and derived export may share one filesystem.
  # Reserve a conservative budget before draining, and recheck at replay.
  (( available > 8 * estimate + 1048576 && scratch > 8 * estimate + 1048576 &&
     replay_available > 8 * estimate + 1048576 )) ||
    fail 'insufficient physical checkpoint/replay capacity before drain'
  if [[ "$action" != --native-cloud-upgrade && "$action" != --native-cloud-stable-capture-internal ]]; then
    confirm 'Capture private disposable physical archive; external writers excluded, independent test custody and approved sensitive archive storage ready; application remains stopped'
  fi
  # A durable fence exists before stopping any application writer. Never
  # auto-retry, reactivate, or turn this archive into a logical checkpoint.
  record "$KAORI_STATE_DIR/native-physical-checkpoint-pending" "$binding $cluster $original_system"
  drain
  assert_no_writers
  assert_native_physical_storage_only
  assert_native_physical_cluster
  [[ "$(query_db kaori "SELECT cluster_id FROM openbao_instances WHERE internal_slot='bundled'")" = "$cluster" ]] ||
    fail 'canonical registration differs'
  local physical
  physical=$(mktemp -d "$KAORI_BACKUP_DIR/physical-candidate.XXXXXXXX")
  printf '%s\n' native-server-physical-candidate-v1 > "$physical/checkpoint-format"
  printf '%s\n' "$binding $cluster $original_system" > "$physical/source-binding"
  printf '%s\n' "$KAORI_POSTGRES_IMAGE" "$KAORI_SECRET_STORE_IMAGE" "$KAORI_REDIS_IMAGE" > "$physical/infrastructure-images"
  printf '%s\n' "${refs[@]}" > "$physical/startup-versions"
  printf '%s\n' "$original_certificates" > "$physical/proxy-fingerprints"
  # Matching PostgreSQL tools, existing private local DBA connection, no new
  # replication role, host port, credentials or change to HBA. The temporary
  # physical files stay within this disposable container until tar completes.
  # Never print raw backup/verification diagnostics into GitHub or chat.
  "${compose[@]}" exec -T --user postgres postgres sh -ec '
    set +x
    umask 077
    test "$PGDATA" = /var/lib/postgresql/data
    work=$(mktemp -d /tmp/kaori-native-physical.XXXXXXXX)
    trap "rm -rf -- \"\$work\"" EXIT
    trap "exit 1" HUP INT TERM
    timeout -k 10 300 pg_basebackup -w -h /var/run/postgresql -U "$POSTGRES_USER" \
      -D "$work/data" --format=plain --wal-method=stream --checkpoint=fast \
      --manifest-checksums=SHA256 >"$work/capture.log" 2>&1
    timeout -k 10 120 pg_verifybackup --exit-on-error "$work/data" >"$work/verify.log" 2>&1
    timeout -k 10 120 tar -C "$work/data" -cf - .
  ' > "$physical/postgres-cluster.tar" || fail 'physical backup or manifest verification failed; preserve fence'
  assert_native_physical_storage_only
  assert_native_physical_cluster
  [[ "$(physical_infrastructure_identity)" = "$original_infra" &&
     "$(query_db postgres 'SELECT system_identifier FROM pg_control_system()')" = "$original_system" ]] ||
    fail 'infrastructure continuity differs'
  observe || fail 'provider unavailable after physical capture'
  [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] ||
    fail 'provider identity or seal differs after physical capture'
  verify_registration
  compare_startup_material
  [[ "$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER")" = "$original_certificates" ]] ||
    fail 'proxy certificate custody changed'
  query_db kaori "$(cat "$SCRIPT_DIR/archive-recovery-catalog.sql")" > "$physical/archive-recovery-catalog.json"
  instance_archive > "$physical/instance.tar"
  validate_instance_archive "$physical/instance.tar"
  assert_native_physical_storage_only
  [[ "$(physical_infrastructure_identity)" = "$original_infra" ]] || fail 'infrastructure changed during capture'
  local file
  local -a payload=(checkpoint-format source-binding infrastructure-images startup-versions proxy-fingerprints postgres-cluster.tar archive-recovery-catalog.json instance.tar)
  for file in "${payload[@]}"; do private_checkpoint_file "$physical/$file"; done
  (cd "$physical"; sha256sum "${payload[@]}" > SHA256SUMS; sha256sum -c --status SHA256SUMS)
  private_checkpoint_file "$physical/SHA256SUMS"
  record "$KAORI_STATE_DIR/native-physical-checkpoint-captured" "$physical $(sha256sum "$physical/SHA256SUMS" | cut -d ' ' -f1)"
  echo 'NATIVE_PHYSICAL_CHECKPOINT_CAPTURE=PASS; RUNTIME=FENCED; RECOVERY_ELIGIBILITY=NOT_ADMITTED'
}
