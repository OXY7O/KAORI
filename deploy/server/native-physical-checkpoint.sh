# Physical checkpoint candidate (#6317), sourced under the native lifecycle lock.
# The archive contains the whole disposable PostgreSQL cluster, including
# database role verifiers and the database TLS key. It is private operator
# evidence, not a portable offline checkpoint or an eligible rollback receipt.

require_native_physical_source() {
  [[ "$action" = --native-physical-checkpoint-qualification &&
     "$project" =~ ^kaori-app-uat-recovery-source-[a-z0-9]{1,16}$ &&
     "$external_postgres" = false && "$report_active" = false && "$archive_active" = false &&
     "$report_database_profile" = false && -z "${KAORI_LOCAL_WEB_PORT:-}" &&
     "$KAORI_NETWORK_NAME" = "$project" && "$KAORI_COMPOSE_PROJECT" = "$project" &&
     "$(grep -Fxc "KAORI_PUBLIC_BASE_URL=https://$project.invalid" "$KAORI_APP_ENV_FILE")" = 1 ]] ||
    fail 'physical checkpoint requires an isolated bundled Local recovery source'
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
  endpoints=$(docker network inspect --format '{{range $id, $_ := .Containers}}{{println $id}}{{end}}' "$KAORI_NETWORK_NAME" | LC_ALL=C sort) ||
    fail 'physical checkpoint network inventory unavailable'
  expected_endpoints=$(physical_infrastructure_identity | awk '{print $1}' | LC_ALL=C sort) ||
    fail 'physical checkpoint endpoint identity unavailable'
  [[ "$endpoints" = "$expected_endpoints" ]] || fail 'unexpected physical checkpoint network endpoint'
  [[ "$(query_db postgres "SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid() AND (datname IS DISTINCT FROM 'kaori_secret_store' OR usename IS DISTINCT FROM 'kaori_secret_store')")" = 0 ]] ||
    fail 'unexpected PostgreSQL client during physical checkpoint'
}

assert_native_physical_cluster() {
  [[ "$(query_db postgres "SELECT current_setting('server_version_num')::int / 10000")" = 17 &&
     "$(query_db postgres 'SELECT pg_is_in_recovery()')" = f &&
     "$(query_db postgres 'SELECT datname FROM pg_database ORDER BY datname COLLATE "C"')" = "$(printf '%s\n' kaori kaori_secret_store postgres template0 template1)" &&
     "$(query_db postgres 'SELECT spcname FROM pg_tablespace ORDER BY spcname COLLATE "C"')" = "$(printf '%s\n' pg_default pg_global)" &&
     "$(query_db postgres 'SELECT count(*) FROM pg_stat_progress_basebackup')" = 0 &&
     "$(query_db postgres 'SELECT count(*) FROM pg_replication_slots')" = 0 ]] ||
    fail 'physical checkpoint requires the dedicated PostgreSQL 17 cluster without foreign databases, tablespaces or replication'
}

capture_native_physical_checkpoint_candidate() {
  require_native_physical_source
  [[ -t 0 && -t 1 && -t 2 ]] || fail 'private operator terminal required'
  require_qualified
  verify_container_identity
  observe || fail 'provider unavailable'
  verify_all
  version_refs
  compare_startup_material
  assert_native_physical_cluster
  local original_infra original_certificates original_system estimate available scratch
  original_infra=$(physical_infrastructure_identity) || fail 'infrastructure identity unavailable'
  [[ "$(grep -c ' true ' <<< "$original_infra")" = 3 ]] || fail 'infrastructure not running'
  original_certificates=$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER") ||
    fail 'original proxy certificate custody not qualified'
  original_system=$(query_db postgres 'SELECT system_identifier FROM pg_control_system()')
  [[ "$original_system" =~ ^[0-9]+$ ]] || fail 'PostgreSQL identity unavailable'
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
  (( available > 3 * estimate + 1048576 && scratch > 3 * estimate + 1048576 )) ||
    fail 'insufficient physical checkpoint scratch/archive capacity'
  confirm 'Capture private disposable physical archive; external writers excluded, independent test custody and approved sensitive archive storage ready; application remains stopped'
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
