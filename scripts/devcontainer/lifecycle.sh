#!/usr/bin/env bash
# Consolidated local lifecycle entrypoint (#5577). Never target production.
set +x
set +a
unset bootstrap_root init_json parsed material
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"
[[ $# -ge 2 ]] || abort 'usage: lifecycle.sh fresh|fresh-native|prepare-recovery|prepare-native-recovery|inspect|bootstrap|rotate-registration|registration-workload-enroll|registration-workload-cycle|registration-workload-status|registration-workload-schedule|start|stop|resume|web|backup|native-checkpoint|upgrade|restore|native-restore-data|native-recover-material|native-admit-recovery|native-stop-failed-upgrade|native-stop-failed-recovery|config-apply|config-rollback PROJECT [ARG]'
action="$1"
fresh_context "$2"
shift 2
source_sha=$(git -C "$root" rev-parse HEAD)

validate_native_backup() {
  local requested="$1" recovery_port="$2" file prefix version
  local -a manifest=(kaori.dump openbao.dump instance.tar source-sha cluster-id source-project provider-image checkpoint-format startup-versions web-port)
  [[ "$requested" = /* && -d "$requested" && ! -L "$requested" ]] ||
    abort 'native checkpoint directory unavailable or not absolute'
  backup=$(cd -- "$requested" && pwd -P) || abort 'native checkpoint directory unavailable'
  [[ "$requested" = "$backup" &&
     "$(stat -c %u "$backup")" = "$(id -u)" && "$(stat -c %a "$backup")" = 700 ]] ||
    abort 'native checkpoint requires a canonical absolute owner-only directory'
  for file in "${manifest[@]}" SHA256SUMS; do
    [[ -f "$backup/$file" && ! -L "$backup/$file" && -s "$backup/$file" &&
       "$(stat -c %u "$backup/$file")" = "$(id -u)" && "$(stat -c %a "$backup/$file")" = 600 ]] ||
      abort 'native checkpoint is incomplete or not private'
  done
  [[ $(find "$backup" -mindepth 1 -maxdepth 1 -printf '.\n' | wc -l) = 11 ]] ||
    abort 'unexpected native checkpoint files'
  (cd "$backup"; sha256sum "${manifest[@]}" | cmp -s - SHA256SUMS) ||
    abort 'native checkpoint checksum mismatch'
  [[ "$(cat "$backup/checkpoint-format")" = native-v1 &&
     "$(cat "$backup/provider-image")" = "$image" &&
     "$(cat "$backup/source-sha")" = "$source_sha" ]] ||
    abort 'native restore requires exact format, source and pinned provider image'
  source_project=$(cat "$backup/source-project")
  cluster_id=$(cat "$backup/cluster-id")
  [[ "$source_project" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ && "$source_project" != "$project" &&
     "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    abort 'invalid or same-target native recovery identity'
  check_port "$(cat "$backup/web-port")"
  check_port "$recovery_port"
  [[ "$(cat "$backup/web-port")" != "$recovery_port" ]] ||
    abort 'native recovery requires a separate loopback port'
  native_versions=$(cat "$backup/startup-versions")
  [[ $(wc -l <<< "$native_versions") = 4 ]] || abort 'invalid native version references'
  for prefix in FLASK INTEGRATION RESOLVER DATABASE; do
    [[ $(grep -Ec "^${prefix}_OPENBAO_VERSION=[1-9][0-9]{0,9}$" <<< "$native_versions") = 1 ]] ||
      abort 'invalid native version references'
    version=$(sed -n "s/^${prefix}_OPENBAO_VERSION=//p" <<< "$native_versions")
    (( version <= 2147483647 )) || abort 'native version reference exceeds supported range'
  done
  local running
  running=$(docker_local ps -q --filter "label=com.docker.compose.project=$source_project")
  [[ -z "$running" ]] || abort 'stop all source target containers before native recovery'
}

case "$action" in
  fresh|fresh-native|prepare-recovery|prepare-native-recovery)
    if [[ "$action" = prepare-native-recovery ]]; then
      [[ $# -eq 2 ]] || abort 'supply alternate loopback web port and absolute native checkpoint'
      git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
        abort 'native recovery preparation requires a clean exact source'
      validate_native_backup "$2" "$1"
    else
      [[ $# -eq 1 ]] || abort 'supply alternate loopback web port'
    fi
    options=()
    if [[ "$action" = prepare-recovery ]]; then options=(--prepare-recovery); fi
    if [[ "$action" = fresh-native ]]; then options=(--native); fi
    if [[ "$action" = prepare-native-recovery ]]; then options=(--prepare-native-recovery); fi
    exec bash "$root/scripts/devcontainer/fresh-install.sh" "$project" "$1" "${options[@]}"
    ;;
esac
[[ -d "$state" && ! -L "$state" && "$(cat "$state/checkout")" = "$root" ]] ||
  abort 'target state or checkout identity mismatch'
command -v flock >/dev/null || abort 'flock required for exclusive lifecycle command'
# Serialize reviewed installed/recovery actions across this host's targets.
# Raw Docker and older checkout scripts are not covered by this local lock.
exec 8>"$HOME/.kaori-dev/fresh/lifecycle.lock"
flock -n 8 || abort 'another local lifecycle action is active'
exec 9>"$state/lifecycle.lock"
if [[ "$action" = registration-workload-cycle || "$action" = registration-workload-status ]]; then
  # The global exclusive lock still serializes every cycle and peer check.
  # Only bounded registration observation/cycle may coexist with enrolled web.
  flock -sn 9 || abort 'exclusive target lifecycle action is active'
else
  flock -n 9 || abort 'another lifecycle command is active'
fi
compose=(bash "$root/scripts/devcontainer/fresh-compose.sh" "$project")
workers=(inventory-worker registry-security-worker maintenance-worker runtime-worker validation-worker
  analytics-worker reports-worker forecasting-worker resolver-execution-worker resolver-maintenance-worker beat)
writers=(workspace "${workers[@]}" db-first-run db-bootstrap secret-store)

require_clean() {
  git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
    abort 'tracked source must be clean; commit/review changes before lifecycle operation'
}

require_installed() {
  [[ ! -e "$state/upgrade-pending" && ! -e "$state/native-restore-pending" ]] ||
    abort 'incomplete upgrade or recovery; inspect paired checkpoint before activation'
  if [[ "$action" != config-rollback ]]; then
    [[ ! -e "$state/config-pending" && ! -L "$state/config-pending" ]] ||
      abort 'pending configuration transaction; inspect or use guarded configuration rollback'
  fi
  [[ -f "$state/installed-source" && -f "$state/cluster-id" ]] ||
    abort 'complete first bootstrap/registration before existing-state operation'
  installed_sha=$(cat "$state/installed-source")
  cluster_id=$(cat "$state/cluster-id")
  [[ "$installed_sha" =~ ^[0-9a-f]{40}$ &&
     "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    abort 'invalid installed source or cluster receipt'
}

require_same_source() {
  require_installed
  require_clean
  [[ "$source_sha" = "$installed_sha" ]] || abort 'source changed; use explicit upgrade or exact recovery source'
}

query() {
  "${compose[@]}" exec -T db psql -X -w -U postgres -d "$1" -At -v ON_ERROR_STOP=1 -c "$2"
}

verify_storage() {
  "${compose[@]}" exec -T db psql -X -w -v ON_ERROR_STOP=1 -U postgres \
    -d kaori_secret_store -f /opt/kaori-secret-store/verify-storage-schema.sql
  "${compose[@]}" exec -T db sh -ec '
    export PGPASSWORD="$KAORI_SECRET_STORE_PASSWORD" PGSSLMODE=verify-full
    export PGSSLROOTCERT="$PGDATA/kaori-secret-store-tls/ca.crt"
    psql -X -w -v ON_ERROR_STOP=1 -h db -U kaori_secret_store -d kaori_secret_store \
      -f /opt/kaori-secret-store/verify-storage-transport.sql
  '
}

verify_app() {
  # Reuse canonical migration-head/runtime admission check without its
  # unbounded wait loop. Never print a connection URL or raw exception.
  "${compose[@]}" exec -T -u vscode workspace python -c '
from scripts.wait_for_db import _current_migration_heads, _database_url, _expected_migration_heads, _runtime_database_admitted
try:
    url = _database_url()
    assert _current_migration_heads(url) == _expected_migration_heads()
    assert _runtime_database_admitted(url)
except Exception:
    raise SystemExit("ABORT: schema/head or runtime boundary not qualified") from None
print("PASS: current application schema and runtime ACL")
'
}

verify_peer_inactive() {
  # Detect known same-UUID peers, in either recovery direction. This is
  # local Docker/receipt admission, not a distributed fencing guarantee.
  local receipt peer running
  for receipt in "$HOME"/.kaori-dev/fresh/kaori-dev-fresh-*/cluster-id; do
    [[ -f "$receipt" && ! -L "$receipt" ]] || continue
    [[ "$(cat "$receipt")" = "$cluster_id" ]] || continue
    peer=$(basename "$(dirname "$receipt")")
    [[ "$peer" != "$project" ]] || continue
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$peer") ||
      abort 'same-cluster peer state unavailable; cannot establish exclusion'
    [[ -z "$running" ]] ||
      abort "same-cluster peer target $peer is running; stop it before activating $project"
  done
}

verify_native_ready() {
  local status rc
  status=$("${compose[@]}" exec -T secret-store env \
    BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt \
    bao status -format=json 2>/dev/null) && rc=0 || rc=$?
  if grep -Eq '"initialized"[[:space:]]*:[[:space:]]*false' <<< "$status"; then
    abort 'OpenBao is not initialized; never initialize a recovered target'
  fi
  if [[ "$rc" = 2 ]] && grep -Eq '"sealed"[[:space:]]*:[[:space:]]*true' <<< "$status"; then
    abort 'OpenBao is sealed; unseal using original shares, then retry'
  fi
  [[ "$rc" = 0 ]] &&
    grep -Eq '"initialized"[[:space:]]*:[[:space:]]*true' <<< "$status" &&
    grep -Eq '"sealed"[[:space:]]*:[[:space:]]*false' <<< "$status" ||
    abort 'OpenBao native TLS/status unavailable or unqualified'
  grep -Eq "\"cluster_id\"[[:space:]]*:[[:space:]]*\"$cluster_id\"" <<< "$status" ||
    abort 'OpenBao native cluster identity differs from expected receipt'
}

# Keep privileged operator-only Proxy services scoped to the current lifecycle.
native_proxy_service=''
cleanup_native_proxy() {
  local status=$?
  trap - EXIT
  if [[ -n "$native_proxy_service" ]] && ! "${compose[@]}" stop "$native_proxy_service"; then
    printf 'Native Proxy cleanup failed; inspect the isolated target before retrying.\n' >&2
    if (( status == 0 )); then status=1; fi
  fi
  exit "$status"
}
start_native_proxy() {
  [[ -z "$native_proxy_service" ]] || return 1
  case "$1" in native-registration-proxy|native-checkpoint-proxy) ;; *) return 1 ;; esac
  native_proxy_service="$1"
  trap cleanup_native_proxy EXIT
  "${compose[@]}" up -d --no-deps "$native_proxy_service"
}
stop_native_proxy() {
  [[ "$native_proxy_service" = "$1" ]] || return 1
  "${compose[@]}" stop "$native_proxy_service"
  native_proxy_service=''
  trap - EXIT
}

wait_registration_proxy() {
  local attempt
  for attempt in {1..30}; do
    if "${compose[@]}" run --rm --no-deps -T native-registration verify-secret-store --registration-proxy-cluster-id "$cluster_id" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  abort 'native registration Proxy not qualified'
}

verify_registration() {
  verify_peer_inactive
  verify_native_ready
  if [[ "$(cat "$state/install-mode")" = native ]]; then
    start_native_proxy native-registration-proxy
    wait_registration_proxy
    registration_result=$("${compose[@]}" run --rm --no-deps -T native-registration verify-internal-openbao-registration --cluster-id "$cluster_id") || abort 'registration verification failed'
    grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$registration_result" || abort 'native registration required'
    stop_native_proxy native-registration-proxy
  else
    registration_result=$("${compose[@]}" exec -T -u vscode workspace flask --app run:app verify-internal-openbao-registration --cluster-id "$cluster_id") || abort 'registration verification failed'
  fi
  printf '%s\n' "$registration_result"
}

registration_operator_preflight() {
    local phase="${1:-cycle}"
    require_same_source
    verify_peer_inactive
    verify_native_ready
    [[ "$(cat "$state/install-mode")" = native && "$(id -u)" = 1000 ]] ||
      abort 'isolated native target with admitted UID 1000 required'
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard)" ]] ||
      abort 'exact clean source required'
    if [[ "$phase" != status ]]; then
      [[ ! -e "$state/worker-recreate-pending" && ! -L "$state/worker-recreate-pending" ]] ||
        abort 'pending runtime replacement; no registration cycle'
    fi
    # The explicit job uses the exact local Compose workspace image. Do
    # not permit a rebuilt tag to silently diverge from the installed runtime.
    workspace_id=$(docker_local ps -q --no-trunc --filter "label=com.docker.compose.project=$project" \
      --filter "label=com.docker.compose.service=workspace") || abort 'cannot inspect workspace identity'
    [[ "$workspace_id" =~ ^[0-9a-f]{64}$ ]] || abort 'single running workspace required'
    installed_image=$(docker_local inspect --format '{{.Image}}' "$workspace_id") || abort 'cannot inspect workspace image'
    candidate_image=$(docker_local image inspect --format '{{.Id}}' "$project-workspace") || abort 'operator image unavailable'
    [[ "$installed_image" =~ ^sha256:[0-9a-f]{64}$ && "$installed_image" = "$candidate_image" ]] ||
      abort 'operator image differs from installed workspace'
}

registration_operator_custody() {
    keys="$state/runtime-registration-keys"
    receipts="$state/runtime-registration-state"
    for directory in "$keys" "$receipts"; do
      [[ -d "$directory" && ! -L "$directory" &&
        "$(readlink -f -- "$directory")" = "$directory" &&
        "$(stat -c %u:%a "$directory")" = 1000:700 ]] || abort 'unsafe independent workload custody'
    done
    for authority in registration registration-retirement inspection; do
      path="$keys/$authority.pem"
      [[ -f "$path" && ! -L "$path" && "$(stat -c %u:%a:%h "$path")" = 1000:600:1 ]] ||
        abort 'unsafe independent signing identity'
    done
    running=$(docker_local ps -aq --filter "label=com.docker.compose.project=$project" \
      --filter "label=com.docker.compose.service=native-registration-workload") || abort 'cannot inspect operator job'
    [[ -z "$running" ]] || abort 'existing registration workload job; reconcile first'
}

registration_operator_status() {
  registration_operator_preflight status
  registration_operator_custody
  "${compose[@]}" run --rm --no-deps --no-build --pull never -T native-registration-workload \
    --cluster-id "$cluster_id" --status
}

registration_admission_if_enrolled() {
  if grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "${registration_result:-}"; then
    [[ ! -e "$state/runtime-registration-state" && ! -e "$state/runtime-registration-keys" ]] || abort 'conflicting legacy registration receipts'
    echo 'REGISTRATION_LIFETIME=NATIVE_PROXY'
    return
  fi
  if grep -Fxq 'REGISTRATION_AUTH_METHOD=jwt' <<< "${registration_result:-}"; then
    [[ ! -e "$state/runtime-registration-state" && ! -L "$state/runtime-registration-state" &&
       ! -e "$state/runtime-registration-keys" && ! -L "$state/runtime-registration-keys" ]] || abort 'conflicting legacy registration receipts; review required'
    echo 'REGISTRATION_LIFETIME=NATIVE_REAUTH'
    return
  fi
  if [[ -e "$state/runtime-registration-state" || -L "$state/runtime-registration-state" ||
        -e "$state/runtime-registration-keys" || -L "$state/runtime-registration-keys" ]]; then
    local result
    # Called with existing exclusive lifecycle lock, never recursively acquire it.
    result=$(registration_operator_status) || abort 'registration lifetime observation failed'
    printf '%s\n' "$result"
    grep -Fxq 'REGISTRATION_LIFETIME=HEALTHY' <<< "$result" ||
      abort 'enrolled registration lifetime not healthy; reconcile with existing registration cycle/recovery before activation'
  else
    echo 'REGISTRATION_LIFETIME=NOT_ENROLLED; credential durability not admitted'
  fi
}

confirm() {
  local answer
  read -r -p "$1 [type $project]: " answer
  [[ "$answer" = "$project" ]] || abort 'operator confirmation did not match target'
}

ensure_quiescent() {
  local running
  running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' \
    --filter "label=com.docker.compose.project=$project")
  while IFS= read -r service; do
    case "$service" in ''|db|redis) ;; *) abort 'unexpected running writer or one-shot service' ;; esac
  done <<< "$running"
  [[ "$(query postgres "SELECT count(*) FROM pg_stat_activity WHERE datname IN ('kaori','kaori_secret_store')")" = 0 ]] ||
    abort 'database sessions remain; exclusive checkpoint not established'
}

stop_writers() {
  # Caller must drain pending jobs, disconnect editors and stop web first.
  # Stop Beat before workers; retain all data and do not remove containers.
  "${compose[@]}" stop beat
  "${compose[@]}" stop "${writers[@]}"
  ensure_quiescent
}

checkpoint() {
  local backup_dir
  local -a manifest=(kaori.dump openbao.dump instance.tar source-sha cluster-id source-project provider-image)
  ensure_quiescent
  verify_storage >&2
  # Identity is an application reference only, verified against the native
  # provider at resume. Never select provider encrypted KV rows to the console.
  [[ "$(query kaori "SELECT cluster_id FROM openbao_instances WHERE internal_slot='bundled'")" = "$cluster_id" ]] ||
    abort 'recorded cluster differs from canonical application identity'
  mkdir -p "$state/backups"
  backup_dir=$(mktemp -d "$state/backups/checkpoint.XXXXXXXX")
  printf '%s\n' "$installed_sha" > "$backup_dir/source-sha"
  printf '%s\n' "$cluster_id" > "$backup_dir/cluster-id"
  printf '%s\n' "$project" > "$backup_dir/source-project"
  printf '%s\n' "$image" > "$backup_dir/provider-image"
  if [[ "$(cat "$state/install-mode")" = native ]]; then
    # Native provider storage is authoritative. Never archive arbitrary ENV,
    # startup envelopes, role passwords or independent recovery shares.
    # Local delivery versions are references, not native readback proof.
    printf '%s\n' 'native-v1' > "$backup_dir/checkpoint-format"
    printf '%s\n' "$native_versions" > "$backup_dir/startup-versions"
    local web_port
    web_port=$(cat "$state/web-port")
    check_port "$web_port"
    printf '%s\n' "$web_port" > "$backup_dir/web-port"
    manifest+=(checkpoint-format startup-versions web-port)
  else
    # Retain the existing ENV-compatible recovery contract unchanged.
    cp "$root/.env" "$backup_dir/application.env"
    chmod 0600 "$backup_dir/application.env"
    manifest=(application.env "${manifest[@]}")
  fi
  "${compose[@]}" exec -T db pg_dump -U postgres -d kaori \
    --format=custom --no-owner --no-acl > "$backup_dir/kaori.dump"
  "${compose[@]}" exec -T db pg_dump -U postgres -d kaori_secret_store \
    --format=custom --data-only --table=public.openbao_kv_store --no-owner --no-acl \
    > "$backup_dir/openbao.dump"
  "${compose[@]}" exec -T db pg_restore --list < "$backup_dir/kaori.dump" >/dev/null
  "${compose[@]}" exec -T db pg_restore --list < "$backup_dir/openbao.dump" >/dev/null
  # Preserve local persistent artifacts, not transient worker/broker state.
  docker_local volume inspect "${project}_kaori_instance_data" >/dev/null
  docker_local run --rm --network none \
    --mount "type=volume,source=${project}_kaori_instance_data,target=/data,readonly" \
    python:3.12-alpine tar -C /data -cf - . > "$backup_dir/instance.tar"
  ensure_quiescent
  local file
  for file in "${manifest[@]}"; do
    [[ -f "$backup_dir/$file" && ! -L "$backup_dir/$file" && -s "$backup_dir/$file" &&
       "$(stat -c %u "$backup_dir/$file")" = "$(id -u)" && "$(stat -c %a "$backup_dir/$file")" = 600 ]] ||
      abort 'checkpoint file is incomplete or not private'
  done
  (cd "$backup_dir"; sha256sum "${manifest[@]}" > SHA256SUMS; sha256sum -c --status SHA256SUMS)
  local pointer
  pointer=$(mktemp "$state/latest-checkpoint.XXXXXXXX")
  printf '%s\n' "$backup_dir" > "$pointer"
  mv -T -- "$pointer" "$state/latest-checkpoint"
  printf '%s\n' "$backup_dir"
}

validate_backup() {
  backup=$(cd -- "$1" && pwd -P)
  [[ -d "$backup" && ! -L "$1" && "$(stat -c %u "$backup")" = "$(id -u)" &&
     "$(stat -c %a "$backup")" = 700 ]] || abort 'backup must be an owner-only checkpoint directory'
  [[ ! -e "$backup/checkpoint-format" && ! -L "$backup/checkpoint-format" ]] ||
    abort 'native checkpoint is not an ENV restore input; use independently admitted native recovery'
  local file
  for file in application.env kaori.dump openbao.dump instance.tar source-sha \
    cluster-id source-project provider-image SHA256SUMS; do
    [[ -f "$backup/$file" && ! -L "$backup/$file" && -s "$backup/$file" &&
       "$(stat -c %u "$backup/$file")" = "$(id -u)" && "$(stat -c %a "$backup/$file")" = 600 ]] ||
      abort 'checkpoint is incomplete or contains a symlink'
  done
  (cd "$backup"; sha256sum application.env kaori.dump openbao.dump instance.tar \
    source-sha cluster-id source-project provider-image | cmp -s - SHA256SUMS) ||
    abort 'checkpoint checksum mismatch'
  [[ "$(cat "$backup/provider-image")" = "$image" && "$(cat "$backup/source-sha")" = "$source_sha" ]] ||
    abort 'restore requires exact source and pinned provider image'
  source_project=$(cat "$backup/source-project")
  cluster_id=$(cat "$backup/cluster-id")
  [[ "$source_project" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ && "$source_project" != "$project" &&
     "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    abort 'invalid or same-target recovery identity'
  [[ -z "$(docker_local ps -q --filter "label=com.docker.compose.project=$source_project")" ]] ||
    abort 'stop the source target before restoring its provider identity'
}

restore_keys() {
  # Keep the new target DB authentication and port. Preserve exact key
  # assignments from the checkpoint without printing or passing values in argv.
  local key tmp
  tmp=$(mktemp "$root/.env.recover.XXXXXXXX")
  grep -Ev '^(SECRET_KEY|INTEGRATION_CREDENTIAL_KEY|INTEGRATION_CREDENTIAL_PREVIOUS_KEYS)=' \
    "$root/.env" > "$tmp"
  for key in SECRET_KEY INTEGRATION_CREDENTIAL_KEY INTEGRATION_CREDENTIAL_PREVIOUS_KEYS; do
    [[ "$(grep -c "^$key=" "$backup/application.env" || true)" -le 1 ]] ||
      abort 'duplicate recovery key assignment'
    if [[ "$key" != INTEGRATION_CREDENTIAL_PREVIOUS_KEYS ]]; then
      grep -q "^$key=." "$backup/application.env" || abort 'required recovery key missing'
    fi
    grep "^$key=" "$backup/application.env" >> "$tmp" || [[ "$key" = INTEGRATION_CREDENTIAL_PREVIOUS_KEYS ]]
  done
  chmod 0600 "$tmp"
  mv -- "$tmp" "$root/.env"
}

restore_payloads() {
    ensure_quiescent
    verify_storage
    [[ "$(query kaori "SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace")" = 0 &&
       "$(query kaori "SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace")" = 0 &&
       "$(query kaori "SELECT count(*) FROM pg_type WHERE typnamespace='public'::regnamespace")" = 0 &&
       "$(query kaori "SELECT count(*) FROM pg_namespace WHERE nspname NOT IN ('public','pg_catalog','information_schema') AND nspname NOT LIKE 'pg_%'")" = 0 &&
       "$(query kaori "SELECT count(*) FROM pg_extension WHERE extname <> 'plpgsql'")" = 0 &&
       "$(query kaori_secret_store "SELECT count(*) FROM public.openbao_kv_store")" = 0 ]] ||
      abort 'recovery databases are not empty; refuse overwrite'
    "${compose[@]}" exec -T db pg_restore --list < "$backup/kaori.dump" >/dev/null
    "${compose[@]}" exec -T db pg_restore --list < "$backup/openbao.dump" >/dev/null
    # Inspect the entire local archive before database mutation; reject
    # symlinks, hardlinks, devices and traversal rather than following them.
    docker_local run --rm -i --network none python:3.12-alpine python -c '
import pathlib, sys, tarfile
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|*") as archive:
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
            raise SystemExit("ABORT: unsupported instance archive member")
' < "$backup/instance.tar"
    # Prepare owns this explicitly created volume; refuse implicit creation.
    docker_local volume inspect "${project}_kaori_instance_data" >/dev/null
    docker_local run --rm --network none \
      --mount "type=volume,source=${project}_kaori_instance_data,target=/data" \
      python:3.12-alpine sh -ec 'test -z "$(ls -A /data)"'
    if [[ "$action" = native-restore-data ]]; then
      # Fence both directions before any database writes. A partial attempt
      # remains blocked and must never be retried against populated storage.
      : > "$state/native-restore-pending"
      printf '%s\n' "$cluster_id" > "$state/cluster-id"
      printf '%s\n' "$source_project" > "$state/recovery-source-project"
      printf '%s\n' "$native_versions" > "$state/recovery-startup-versions"
    else
      # Legacy restore only: preserve existing encryption/session key roots.
      restore_keys
    fi
    "${compose[@]}" exec -T db pg_restore -U postgres -d kaori --role=kaori_migrator \
      --no-owner --no-acl --single-transaction --exit-on-error < "$backup/kaori.dump"
    "${compose[@]}" exec -T db pg_restore -U postgres -d kaori_secret_store --role=kaori_secret_store_owner \
      --data-only --no-owner --no-acl --single-transaction --exit-on-error < "$backup/openbao.dump"
    "${compose[@]}" exec -T db env PGAPPNAME=kaori-devcontainer-runtime-grants \
      psql -X -U postgres -d kaori -v ON_ERROR_STOP=1 -c 'SET ROLE kaori_migrator' -f - \
      < "$root/scripts/devcontainer/grant_postgres_runtime.sql"
    # Restore local persistent instance data only to an empty volume.
    docker_local run --rm -i --network none \
      --mount "type=volume,source=${project}_kaori_instance_data,target=/data" \
      python:3.12-alpine python -c '
import pathlib, sys, tarfile
root = pathlib.Path("/data")
if any(root.iterdir()):
    raise SystemExit("ABORT: recovery instance volume not empty")
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|*") as archive:
    for member in archive:
        if member.name.lstrip("./").split("/")[0] in ("celery-beat",):
            continue
        if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
            raise SystemExit("ABORT: unsupported instance archive member")
        archive.extract(member, path=root, filter="data")
' < "$backup/instance.tar"
    verify_storage
    [[ "$(query kaori "SELECT cluster_id FROM openbao_instances WHERE internal_slot='bundled'")" = "$cluster_id" ]] ||
      abort 'restored canonical identity does not match checkpoint'
}

unseal_existing_native() {
  local status rc attempt
    for ((attempt=0; attempt<15; attempt++)); do
      status=$("${compose[@]}" exec -T secret-store env \
        BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt \
        bao status -format=json 2>/dev/null) && rc=0 || rc=$?
      [[ "$rc" = 0 || "$rc" = 2 ]] && break
      sleep 2
    done
    for ((attempt=0; attempt<5; attempt++)); do
      [[ "$rc" = 0 || "$rc" = 2 ]] &&
        grep -Eq '"initialized"[[:space:]]*:[[:space:]]*true' <<< "$status" ||
        abort 'restored OpenBao must be initialized; never initialize recovery storage'
      if [[ "$rc" = 0 ]]; then break; fi
      grep -Eq '"sealed"[[:space:]]*:[[:space:]]*true' <<< "$status" ||
        abort 'unqualified recovery seal state'
      echo 'Use an original authorized recovery share in the hidden native prompt.'
      if ! "${compose[@]}" exec secret-store env \
        BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt bao operator unseal; then
        abort 'unseal failed; do not initialize or replay restore. Recovery may resume only at a verified boundary; pending upgrades require independent rollback.'
      fi
      status=$("${compose[@]}" exec -T secret-store env \
        BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt \
        bao status -format=json 2>/dev/null) && rc=0 || rc=$?
    done
    verify_native_ready
}

qualify_native_checkpoint_material() {
    # Reject retired application inputs; arbitrary ENV is never archived.
    [[ -f "$root/.env" && ! -L "$root/.env" && -r "$root/.env" ]] ||
      abort 'native application configuration unavailable'
    if grep -Eq '^[[:space:]]*(export[[:space:]]+)?(SECRET_KEY|INTEGRATION_CREDENTIAL_KEY|INTEGRATION_CREDENTIAL_PREVIOUS_KEYS|RESOLVER_TOKEN_SIGNING_KEY|DATABASE_URL|ADMIN_PASSWORD|REPORT_S3_ACCESS_KEY_ID|REPORT_S3_SECRET_ACCESS_KEY|ARCHIVE_S3_ACCESS_KEY_ID|ARCHIVE_S3_SECRET_ACCESS_KEY|KAORI_LDAP_BIND_PASSWORD|KAORI_GOOGLE_CLIENT_SECRET|KAORI_GITHUB_CLIENT_SECRET)[[:space:]]*=' "$root/.env"; then
      abort 'retired application secret assignments present in native ENV'
    fi
    native_versions=$("${compose[@]}" exec -T -u vscode workspace python -c '
from run import app
from app.security.protected_startup_material import parse_version, read_protected_material
from app.security.flask_signing_key import qualify_signing_payload as flask_key
from app.security.integration_keyring_material import qualify_keyring_payload
from app.security.resolver_signing_key import qualify_signing_payload as resolver_key
from app.security.runtime_connection_material import qualify_database_payload
scopes = (
    ("FLASK", "FLASK_SIGNING_KEY_FILE", flask_key),
    ("INTEGRATION", "INTEGRATION_KEYRING_FILE", qualify_keyring_payload),
    ("RESOLVER", "RESOLVER_SIGNING_KEY_FILE", resolver_key),
    ("DATABASE", "DATABASE_MATERIAL_FILE", qualify_database_payload),
)
try:
    for prefix, path_key, qualify in scopes:
        version = parse_version(app.config[prefix + "_OPENBAO_VERSION"])
        qualify(read_protected_material(app.config[path_key], version=version))
        print(f"{prefix}_OPENBAO_VERSION={version}")
except Exception:
    raise SystemExit("ABORT: native startup delivery is unqualified") from None
')
    # Require exactly one reference for each scope, no extra output.
    [[ $(wc -l <<< "$native_versions") = 4 ]] || abort 'unexpected native version reference output'
    for prefix in FLASK INTEGRATION RESOLVER DATABASE; do
      [[ $(grep -Ec "^$prefix"_OPENBAO_VERSION'=[1-9][0-9]*$' <<< "$native_versions") = 1 ]] ||
        abort 'unexpected native version reference output'
    done
    mapfile -t version_refs <<< "$native_versions"
    if [[ "${1:-}" = native_proxy ]] || grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "${registration_result:-}"; then
      start_native_proxy native-checkpoint-proxy
      local attempt
      for attempt in {1..30}; do
        if "${compose[@]}" run --rm --no-deps -T native-startup-proxy-compare --proxy-compare "$cluster_id" "${version_refs[@]}"; then
          stop_native_proxy native-checkpoint-proxy
          return 0
        fi
        sleep 2
      done
      abort 'native checkpoint Proxy comparison failed'
    elif grep -Fxq 'REGISTRATION_AUTH_METHOD=jwt' <<< "${registration_result:-}"; then
      "${compose[@]}" run --rm --no-deps -T native-startup-compare --compare "$cluster_id" "${version_refs[@]}"
    elif grep -Fxq 'REGISTRATION_AUTH_METHOD=approle' <<< "${registration_result:-}"; then
      [[ -t 0 && -t 1 && -t 2 ]] || abort 'legacy checkpoint requires independent operator authority'
      "${compose[@]}" run --rm --no-deps native-startup-compare --legacy-compare "$cluster_id" "${version_refs[@]}"
    else
      abort 'registration authentication method unqualified'
    fi
}

if [[ "$(cat "$state/install-mode")" = native ]]; then
  case "$action" in
    backup|restore) abort "native paired recovery/upgrade must be separately admitted; do not use ENV checkpoint/restore" ;;
  esac
fi

case "$action" in
  inspect)
    [[ $# -eq 0 ]] || abort 'inspect takes no additional arguments'
    "${compose[@]}" ps -a
    ;;
  bootstrap)
    if [[ "$(cat "$state/install-mode")" = native && ! -f "$state/installed-source" ]]; then
      [[ ( $# -eq 1 || ( $# -eq 2 && "$2" = --installer-stdin ) ) &&
         -f "$state/native-preinit" && "$(cat "$state/prepared-source")" = "$source_sha" ]] || abort 'native pre-init source/cluster argument missing'
      [[ ! -e "$state/native-schema-ready" ]] || abort 'partial native bootstrap; inspect rather than replay'
      if [[ "${2:-}" = --installer-stdin ]]; then
        IFS= read -r -u 7 bootstrap_root || abort 'fresh installer authority unavailable'
        exec 7<&-
      else
        [[ -t 0 && -t 1 ]] || abort 'private bootstrap terminal required'
        IFS= read -r -s -p 'Transient native bootstrap root token: ' bootstrap_root
        printf '\n'
      fi
      [[ -n "$bootstrap_root" ]] || abort 'fresh installer authority unavailable'
      require_clean
      cluster_id="$1"
      [[ "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || abort "invalid native cluster UUID"
      verify_peer_inactive
      verify_native_ready
      verify_storage
      if [[ ! -e "$state/native-schema-ready" ]]; then
        [[ "$(query kaori "SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f','S')")" = 0 ]] || abort 'partial schema without receipt; operator inspection required'
        [[ -f "$state/postgres-runtime.input" && -z "$(find "$state/startup" -mindepth 1 -maxdepth 1 -print -quit)" ]] ||
          abort 'partial native provisioning; operator inspection required'
        confirm "Confirm native startup provisioning and virgin schema bootstrap"
        printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps -T native-startup-provision "$cluster_id" --proxy-installer-stdin
        rm -- "$state/postgres-runtime.input"
        "${compose[@]}" up -d --no-deps workspace
        prepare_frontend
        "${compose[@]}" run --rm --no-deps -e KAORI_NATIVE_FRESH_BOOTSTRAP=1 -e KAORI_NATIVE_SCHEMA_ONLY=1 db-first-run
        printf "%s %s\n" "$source_sha" "$cluster_id" > "$state/native-schema-ready.tmp"
        mv -- "$state/native-schema-ready.tmp" "$state/native-schema-ready"
      fi
      [[ ! -L "$state/native-schema-ready" && "$(cat "$state/native-schema-ready")" = "$source_sha $cluster_id" &&
         ! -e "$state/postgres-runtime.input" ]] || abort 'native schema receipt or custody mismatch'
      running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' --filter "label=com.docker.compose.project=$project")
      while IFS= read -r service; do
        case "$service" in ''|db|redis|secret-store|workspace) ;; *) abort 'unexpected running service during bootstrap resume' ;; esac
      done <<< "$running"
      admin_state=$("${compose[@]}" exec -T -u vscode workspace python -c '
from run import app
from app.models import User
from app.extensions.db import db
from scripts.wait_for_db import _database_url, _current_migration_heads, _expected_migration_heads, _runtime_database_admitted
from app.kubernetes.tenant.capsule_handoff_start_writer import _require_postgres_ledger_write_once_guards
try:
    with app.app_context():
        url = _database_url()
        if _current_migration_heads(url) != _expected_migration_heads() or not _runtime_database_admitted(url, require_admin=False):
            raise ValueError()
        _require_postgres_ledger_write_once_guards(db.session)
        total = User.query.count()
        if total == 0:
            print("missing")
        elif total == 1 and User.query.filter_by(is_super_admin=True, must_change_password=True, account_is_active=True, auth_source="database").count() == 1:
            print("ready")
        else:
            raise ValueError()
        db.session.rollback()
except Exception:
    raise SystemExit("ABORT: native schema or administrator boundary not qualified") from None
')
      case "$admin_state" in
        missing) "${compose[@]}" exec -u vscode workspace flask --app run:app bootstrap-admin --prompt-password ;;
        ready) echo 'Initial administrator already admitted; no password reset' ;;
        *) abort 'unexpected administrator state' ;;
      esac
      verify_app
      qualify_native_checkpoint_material native_proxy
      start_native_proxy native-registration-proxy
      printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps -T native-registration bootstrap-secret-store --apply --cluster-id "$cluster_id" --installer-stdin --enroll-native-proxy
      wait_registration_proxy
      printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps -T native-registration bootstrap-secret-store --apply --cluster-id "$cluster_id" --installer-stdin --native-proxy
      unset bootstrap_root
      stop_native_proxy native-registration-proxy
      verify_registration
      printf "%s\n" "$cluster_id" > "$state/cluster-id"
      printf "%s\n" "$source_sha" > "$state/installed-source"
      echo "FRESH_NATIVE_BOOTSTRAP=PASS; resume and complete first login/UAT."
      exit 0
    fi
    [[ $# -eq 1 && ( "$(cat "$state/install-mode")" = fresh || "$(cat "$state/install-mode")" = native ) && -f "$state/installed-source" ]] ||
      abort 'bootstrap requires a completed fresh pre-init target and native cluster UUID'
    require_clean
    [[ "$(cat "$state/installed-source")" = "$source_sha" ]] || abort 'source differs from installed target'
    cluster_id="$1"
    [[ "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
      abort 'invalid native cluster UUID'
    verify_peer_inactive
    verify_native_ready
    if [[ -f "$state/cluster-id" ]]; then
      [[ "$(cat "$state/cluster-id")" = "$cluster_id" ]] || abort 'cluster identity changed'
      verify_registration
    else
      "${compose[@]}" exec -u vscode workspace flask --app run:app \
        bootstrap-secret-store --apply --cluster-id "$cluster_id"
      verify_registration
      printf '%s\n' "$cluster_id" > "$state/cluster-id"
    fi
    ;;
  registration-workload-enroll|registration-workload-cycle|registration-workload-status)
    qualification=false
    if [[ "$action" = registration-workload-cycle && $# -eq 1 && "$1" = --qualification-rotate ]]; then
      [[ -t 0 && -t 1 ]] || abort 'private qualification terminal required'
      qualification=true
      shift
    fi
    [[ $# -eq 0 ]] || abort 'registration workload action takes no additional arguments'
    if [[ "$action" = registration-workload-status ]]; then
      registration_operator_preflight status
    else
      registration_operator_preflight
    fi
    keys="$state/runtime-registration-keys"
    receipts="$state/runtime-registration-state"
    if [[ "$action" = registration-workload-enroll ]]; then
      [[ -t 0 && -t 1 ]] || abort 'private enrollment terminal required'
      confirm 'Enroll independent registration identity on the isolated target; no normal scheduler activation'
      [[ ! -e "$keys" && ! -L "$keys" && ! -e "$receipts" && ! -L "$receipts" ]] ||
        abort 'existing enrollment custody; preserve for reconciliation'
      mkdir -m 0700 -- "$keys" "$receipts"
      for authority in registration registration-retirement inspection; do
        openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$keys/$authority.pem" 2>/dev/null
        chmod 600 "$keys/$authority.pem"
      done
    fi
    registration_operator_custody
    if [[ "$action" = registration-workload-enroll ]]; then
      "${compose[@]}" run --rm --no-deps --no-build --pull never native-registration-workload \
        --cluster-id "$cluster_id" --enroll
    elif [[ "$action" = registration-workload-status ]]; then
      "${compose[@]}" run --rm --no-deps --no-build --pull never -T native-registration-workload \
        --cluster-id "$cluster_id" --status
    elif [[ "$qualification" = true ]]; then
      "${compose[@]}" run --rm --no-deps --no-build --pull never native-registration-workload \
        --cluster-id "$cluster_id" --qualification-rotate
    else
      "${compose[@]}" run --rm --no-deps --no-build --pull never -T native-registration-workload \
        --cluster-id "$cluster_id"
    fi
    ;;
  registration-workload-schedule)
    [[ $# -eq 1 && "$1" =~ ^(enable|disable|status)$ ]] || abort 'select one registration schedule action'
    # The host's existing cron service is the executor. No app worker owns
    # signing keys or receives a Docker socket. Only the exact managed line
    # for this isolated target may be added or removed.
    command -v crontab >/dev/null && command -v logger >/dev/null ||
      abort 'host cron and logger required'
    [[ "$(id -u)" = 1000 && "$root" =~ ^/[a-zA-Z0-9_./-]+$ &&
       "$HOME" =~ ^/[a-zA-Z0-9_./-]+$ ]] || abort 'canonical Linux host user and paths required'
    [[ -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${DOCKER_TLS_VERIFY:-}${DOCKER_CONFIG:-}" &&
       "$(docker_local context inspect --format '{{.Endpoints.docker.Host}}')" = unix:///var/run/docker.sock ]] ||
      abort 'scheduled operation requires the default local Docker daemon'
    marker="# KAORI_REGISTRATION_SCHEDULE:$project"
    entry="*/5 * * * * /usr/bin/env -i HOME=$HOME PATH=/usr/local/bin:/usr/bin:/bin /bin/bash $root/kaori registration-cycle --project $project >/dev/null 2>&1 && /usr/bin/logger -t kaori-registration '$project cycle completed' || /usr/bin/logger -t kaori-registration '$project cycle blocked; inspect registration-status' $marker"
    read_crontab() {
      local output
      if output=$(LC_ALL=C crontab -l 2>&1); then
        printf '%s' "$output"
      elif [[ "$output" = "no crontab for $(id -un)" ]]; then
        return 0
      else
        return 1
      fi
    }
    table=$(read_crontab) || abort 'cannot read existing user crontab'
    managed=$(printf '%s\n' "$table" | grep -F "$marker" || true)
    if [[ -n "$managed" && "$managed" != "$entry" ]]; then
      abort 'conflicting schedule entry; preserve and reconcile manually'
    fi
    if [[ "$1" = status ]]; then
      if [[ "$managed" = "$entry" ]]; then echo 'REGISTRATION_SCHEDULE=CONFIGURED'; else echo 'REGISTRATION_SCHEDULE=DISABLED'; fi
      exit 0
    fi
    [[ -t 0 && -t 1 && -t 2 ]] || abort 'private schedule approval terminal required'
    if [[ "$1" = enable ]]; then
      require_same_source
      command -v systemctl >/dev/null &&
        { systemctl is-active --quiet cron.service || systemctl is-active --quiet crond.service; } ||
        abort 'host cron daemon is not running; do not claim automatic execution'
      status=$(registration_operator_status) || abort 'native registration evidence unavailable'
      printf '%s\n' "$status"
      grep -Fxq 'REGISTRATION_LIFETIME=HEALTHY' <<< "$status" &&
        grep -Fxq 'REGISTRATION_ROTATION_EVIDENCE=PASS' <<< "$status" ||
        abort 'actual completed registration replacement and healthy native lifetime required'
      confirm 'Confirm accepted isolated registration continuity, retirement and scheduler UAT; enable the host schedule'
      [[ -z "$managed" ]] || { echo 'REGISTRATION_SCHEDULE=CONFIGURED'; exit 0; }
      if [[ -n "$table" ]]; then updated=$(printf '%s\n%s\n' "$table" "$entry"); else updated="$entry"; fi
    else
      confirm 'Disable only this isolated target registration schedule'
      [[ -n "$managed" ]] || { echo 'REGISTRATION_SCHEDULE=DISABLED'; exit 0; }
      updated=$(printf '%s\n' "$table" | grep -Fvx -- "$entry" || true)
    fi
    # Compare again before writing; other crontab editors are outside this
    # lifecycle lock, so external edits must be excluded during this action.
    [[ "$(read_crontab)" = "$table" ]] || abort 'crontab changed; no schedule write'
    printf '%s\n' "$updated" | crontab -
    [[ "$(read_crontab)" = "$updated" ]] || abort 'schedule readback differs; inspect without retry'
    if [[ "$1" = enable ]]; then echo 'REGISTRATION_SCHEDULE=CONFIGURED; actual tick evidence still required'; else echo 'REGISTRATION_SCHEDULE=DISABLED'; fi
    ;;
  rotate-registration)
    [[ $# -eq 0 ]] || abort 'rotation takes no additional arguments'
    require_same_source
    verify_peer_inactive
    verify_native_ready
    for worker in "${workers[@]}"; do
      running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$worker") || abort 'cannot inspect recovery writer state'
      [[ -z "$running" ]] || abort 'workers must be drained and stopped before registration recovery'
    done
    confirm 'Confirm exclusive native recovery authority, stopped foreground web and fenced external writers'
    "${compose[@]}" exec -u vscode workspace flask --app run:app \
      rotate-internal-openbao-registration --cluster-id "$cluster_id"
    verify_registration
    ;;
  stop)
    [[ $# -eq 0 ]] || abort 'stop takes no additional arguments'
    require_same_source
    confirm 'Confirm web stopped, queues drained, and external writers disconnected'
    stop_writers
    "${compose[@]}" stop redis db
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    [[ -z "$running" ]] ||
      abort 'unexpected running target services; inspect before continuing'
    echo 'TARGET_STOPPED=PASS; containers, volumes and recovery custody preserved.'
    ;;
  start)
    [[ $# -eq 0 ]] || abort 'start takes no additional arguments'
    require_same_source
    verify_peer_inactive
    # Start existing DB/provider/workspace only; never run init or migrations.
    "${compose[@]}" up -d --no-recreate --wait db redis
    verify_storage
    "${compose[@]}" up -d --no-deps --no-recreate workspace secret-store
    prepare_frontend
    echo 'EXISTING_STARTED: inspect native seal status; unseal if required, then resume.'
    ;;
  resume)
    [[ $# -eq 0 ]] || abort 'resume takes no additional arguments'
    require_same_source
    if [[ -f "$state/recovery-source-project" ]]; then
      recovery_source=$(cat "$state/recovery-source-project")
      [[ "$recovery_source" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ && "$recovery_source" != "$project" ]] ||
        abort 'invalid recovery source receipt'
      running=$(docker_local ps -q --filter "label=com.docker.compose.project=$recovery_source")
      [[ -z "$running" ]] || abort 'original recovered provider target is active'
    fi
    verify_peer_inactive
    verify_native_ready
    verify_storage
    verify_app
    verify_registration
    registration_admission_if_enrolled
    prepare_frontend
    confirm 'Confirm external configuration, job state, source identity and intended worker activation'
    if [[ -f "$state/worker-recreate-pending" ]]; then
      "${compose[@]}" up -d --no-deps --build --force-recreate "${workers[@]}"
      rm -f -- "$state/worker-recreate-pending"
    else
      "${compose[@]}" up -d --no-deps --no-recreate "${workers[@]}"
    fi
    echo 'WORKERS_STARTED: actual UI, queue and provider UAT still required.'
    ;;
  web)
    [[ $# -eq 0 ]] || abort 'web takes no additional arguments'
    require_same_source
    verify_registration
    registration_admission_if_enrolled
    verify_storage
    verify_app
    for worker in "${workers[@]}"; do
      [[ -n "$(docker_local ps -q --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$worker")" ]] ||
        abort "worker $worker is not running; complete resume first"
    done
    prepare_frontend
    echo 'WEB_ADMISSION=PASS; local development server only.'
    # Keep target exclusion during foreground web. Only an already
    # enrolled native candidate may downgrade to a shared target lock.
    # The global lock is still held during conversion, preventing another
    # reviewed lifecycle action from entering during flock conversion.
    # All mutations except the bounded registration cycle remain exclusive.
    if [[ "$(cat "$state/install-mode")" = native &&
          -f "$state/runtime-registration-state/registration.active.json" &&
          ! -L "$state/runtime-registration-state/registration.active.json" ]]; then
      flock -s 9 || abort 'cannot establish shared web lifecycle lock'
    fi
    flock -u 8
    exec 8>&-
    "${compose[@]}" exec -u vscode workspace flask --app run:app run --host=0.0.0.0 --port=5000
    ;;

  config-apply|config-rollback)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 && "$(cat "$state/install-mode")" = native ]] ||
      abort 'configuration transaction requires a completed native target and private terminal'
    require_same_source
    [[ ! -e "$state/worker-recreate-pending" && ! -L "$state/worker-recreate-pending" ]] ||
      abort 'complete pending application upgrade before configuration'
    config=(bash "$root/scripts/devcontainer/configuration.sh")
    # This is the existing exact-profile validator; no arbitrary ENV sourcing.
    profile=$("${config[@]}" validate --project "$project")
    candidate=$(sed -n 's/^Candidate: //p' <<< "$profile")
    baseline=$(sed -n 's/^Enrolled baseline: //p' <<< "$profile")
    valid_config_value() {
      [[ "$1" =~ ^(0|[1-9][0-9]{0,2})$ ]] && (( $1 <= 300 ))
    }
    valid_config_value "$candidate" && valid_config_value "$baseline" ||
      abort 'validated configuration and enrolled baseline required'
    pending="$state/config-pending"
    running_id() {
      local id
      id=$(docker_local ps -q --no-trunc --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$1") || abort 'container discovery failed'
      [[ "$id" =~ ^[0-9a-f]{64}$ ]] || abort "expected one running service: $1"
      printf '%s' "$id"
    }
    infrastructure_ids() {
      local db_id redis_id store_id
      db_id=$(running_id db) || return 1
      redis_id=$(running_id redis) || return 1
      store_id=$(running_id secret-store) || return 1
      printf '%s %s %s' "$db_id" "$redis_id" "$store_id"
    }
    infra=$(infrastructure_ids)
    verify_peer_inactive
    verify_native_ready
    verify_storage
    app_services=(workspace "${workers[@]}")
    task_workers=("${workers[@]:0:10}")
    if [[ "$action" = config-apply ]]; then
      [[ "$candidate" != "$baseline" ]] || abort 'configuration unchanged'
      "${config[@]}" verify-baseline --project "$project"
      verify_app
      verify_registration
      old="$baseline"
      new="$candidate"
      confirm 'Confirm stopped web, approved configuration diff, drained broker and excluded external writers'
      # Write pending receipt before the first service mutation. No secrets.
      temporary=$(mktemp "$state/config-pending.XXXXXXXX")
      printf '%s %s %s %s %s\n' "$source_sha" "$cluster_id" "$old" "$new" "$infra" > "$temporary"
      ln -- "$temporary" "$pending" || abort 'configuration transaction already exists'
      rm -- "$temporary"
      desired="$new"
    else
      [[ -f "$pending" && ! -L "$pending" &&
         "$(stat -c %u "$pending")" = "$(id -u)" && "$(stat -c %a "$pending")" = 600 ]] ||
        abort 'private pending configuration receipt required'
      read -r saved_sha saved_cluster old new db_id redis_id store_id extra < "$pending"
      [[ "$saved_sha" = "$source_sha" && "$saved_cluster" = "$cluster_id" && -z "$extra" &&
         "$infra" = "$db_id $redis_id $store_id" &&
         ( "$baseline" = "$old" || "$baseline" = "$new" ) &&
         ( "$candidate" = "$old" || "$candidate" = "$new" ) ]] &&
        valid_config_value "$old" && valid_config_value "$new" && [[ "$old" != "$new" ]] &&
        cmp -s "$pending" <(printf '%s %s %s %s %s\n' "$source_sha" "$cluster_id" "$old" "$new" "$infra") ||
        abort 'configuration rollback receipt mismatch; preserve target for inspection'
      confirm 'Confirm stopped web, rollback to previous admitted value, drained broker and excluded external writers'
      desired="$old"
    fi
    printf 'CONFIG_TRANSACTION_PENDING: %s -> %s; preserve receipt on failure.\n' "$baseline" "$desired"
    # Reject unexpected services; no cross-project or infrastructure changes.
    running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' --filter "label=com.docker.compose.project=$project")
    while IFS= read -r service; do
      case "$service" in ''|db|redis|secret-store|workspace|beat) continue ;; esac
      [[ " ${task_workers[*]} " = *" $service "* ]] || abort 'unexpected active service during configuration'
    done <<< "$running"
    "${compose[@]}" stop beat
    count=0
    for service in "${task_workers[@]}"; do
      id=$(docker_local ps -q --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=$service")
      if [[ -n "$id" ]]; then
        [[ "$id" =~ ^[0-9a-f]{12,64}$ ]] || abort 'ambiguous worker state'
        count=$((count+1))
      fi
    done
    if [[ "$count" = 10 ]]; then
      running_id workspace >/dev/null
      "${compose[@]}" exec -T -u vscode workspace python -c '
from celery_worker import celery_app
try:
    inspect = celery_app.control.inspect(timeout=5)
    replies = [inspect.active(), inspect.reserved(), inspect.scheduled()]
    assert all(isinstance(r, dict) and len(r) == 10 and all(v == [] for v in r.values()) for r in replies)
    assert all(set(r) == set(replies[0]) for r in replies)
except Exception:
    raise SystemExit("ABORT: worker drain not verified; preserve pending configuration") from None
print("CONFIG_WORKER_DRAIN=PASS 10/10")
'
    elif [[ "$count" = 0 && "$action" = config-rollback ]]; then
      echo 'CONFIG_WORKERS_STOPPED=PASS; operator must confirm broker and external writer exclusion'
    else
      abort 'partial worker availability; inspect before any further configuration recreation'
    fi
    # No automatic queue purge. Ready broker messages are not attested by
    # worker inspect; the explicit operator confirmation covers that boundary.
    "${compose[@]}" stop "${app_services[@]}"
    if [[ "$action" = config-rollback && "$candidate" != "$desired" ]]; then
      # Candidate was validated against the default non-secret profile.
      # Change only the exact selected assignment; preserve all other lines.
      temporary=$(mktemp "$root/.env.config.XXXXXXXX")
      sed "s/^REPORT_STORAGE_STATUS_CACHE_SECONDS=.*/REPORT_STORAGE_STATUS_CACHE_SECONDS=$desired/" "$root/.env" > "$temporary"
      chmod 0600 "$temporary"
      mv -T -- "$temporary" "$root/.env"
    fi
    profile=$("${config[@]}" validate --project "$project")
    [[ "$(sed -n 's/^Candidate: //p' <<< "$profile")" = "$desired" ]] ||
      abort 'configuration changed during transaction'
    "${compose[@]}" config --quiet
    "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate workspace
    prepare_frontend
    verify_app
    verify_registration
    verify_storage
    "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate "${task_workers[@]}"
    "${compose[@]}" exec -T -u vscode workspace python -c '
import time
from celery_worker import celery_app
for _ in range(12):
    replies = celery_app.control.ping(timeout=5)
    if len(replies) == 10 and all(len(r) == 1 and next(iter(r.values())).get("ok") == "pong" for r in replies) and len({next(iter(r)) for r in replies}) == 10:
        print("WORKER_ADMISSION=PASS 10/10")
        break
    time.sleep(3)
else:
    raise SystemExit("ABORT: worker admission failed")
'
    "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate beat
    "${config[@]}" verify-candidate --project "$project"
    [[ "$(infrastructure_ids)" = "$infra" ]] || abort 'infrastructure container identity changed'
    verify_registration
    # Commit the new selected value only after the runtime checks pass.
    temporary=$(mktemp "$state/config-baseline.XXXXXXXX")
    printf '%s %s %s\n' "$source_sha" "$cluster_id" "$desired" > "$temporary"
    mv -T -- "$temporary" "$state/config-baseline"
    # Retain the previous and resulting non-secret values for an explicitly
    # reviewed reversal after success. The pending receipt is cleared last.
    temporary=$(mktemp "$state/config-last-transition.XXXXXXXX")
    printf '%s %s %s %s %s\n' "$source_sha" "$cluster_id" "$old" "$new" "$desired" > "$temporary"
    mv -T -- "$temporary" "$state/config-last-transition"
    rm -- "$pending"
    if [[ "$action" = config-apply ]]; then
      echo 'CONFIG_APPLY=PASS; application consumers recreated; database, Redis and Secret Store preserved.'
    else
      echo 'CONFIG_ROLLBACK=PASS; previous selected value restored.'
    fi
    echo 'Foreground web remains stopped. Use start and doctor; verify browser and actual scheduled tasks.'
    ;;

  native-checkpoint)
    [[ $# -eq 0 && "$(cat "$state/install-mode")" = native ]] ||
      abort 'native-checkpoint requires a completed native target'
    require_same_source
    verify_registration
    verify_storage
    verify_app
    confirm 'Confirm web stopped, job drain, external writer exclusion and private checkpoint custody'
    qualify_native_checkpoint_material
    stop_writers
    checkpoint
    echo 'NATIVE_CHECKPOINT_CAPTURED=PASS; independent native restore qualification remains pending.'
    ;;
  backup)
    [[ $# -eq 0 ]] || abort 'backup takes no additional arguments'
    require_same_source
    verify_registration
    confirm 'Confirm job drain, external writer exclusion and protected checkpoint custody'
    stop_writers
    checkpoint
    ;;
  upgrade)
    [[ $# -eq 1 && "$1" =~ ^[0-9a-f]{40}$ ]] || abort 'upgrade requires exact reviewed target SHA'
    require_same_source
    target_sha="$1"
    [[ "$target_sha" != "$installed_sha" ]] || abort 'same source; use existing-state path'
    if git -C "$root" symbolic-ref -q HEAD >/dev/null; then
      abort 'upgrade requires the isolated detached worktree; no branch checkout mutation'
    fi
    git -C "$root" cat-file -e "$target_sha^{commit}" ||
      abort 'target source is unavailable; fetch reviewed source first'
    git -C "$root" merge-base --is-ancestor "$installed_sha" "$target_sha" ||
      abort 'upgrade source must descend from recorded installation'
    native_upgrade=false
    if [[ "$(cat "$state/install-mode")" = native ]]; then
      native_upgrade=true
      [[ -t 0 && -t 1 && -t 2 ]] || abort 'native upgrade requires private terminal'
      # Bounded application/schema upgrade, not a deployment/provider transition.
      git -C "$root" diff --quiet "$installed_sha" "$target_sha" -- \
        .devcontainer deploy scripts/devcontainer scripts/init_db.sh scripts/wait_for_db.py \
        Dockerfile docker compose.yml .env.example .env.production.example requirements kaori \
        app/security app/config app/integrations/secrets_management/secrets_pki/providers/openbao ||
        abort 'native upgrade changes deployment or startup authority; separate admission required'
      git -C "$root" diff --quiet --diff-filter=DMRTUXB "$installed_sha" "$target_sha" -- migrations ||
        abort 'existing migration history changed; separate admission required'
    fi
    verify_storage
    verify_app
    verify_registration
    confirm 'Confirm job drain, reviewed app upgrade and retained paired checkpoint'
    if [[ "$native_upgrade" = true ]]; then qualify_native_checkpoint_material; fi
    stop_writers
    # Do not use a command substitution: failures inside checkpoint must
    # propagate under errexit before any migration or source transition.
    checkpoint
    backup=$(cat "$state/latest-checkpoint")
    printf 'Pre-upgrade paired checkpoint: %s\n' "$backup"
    if [[ "$native_upgrade" = true ]]; then
      printf '%s\n' "$installed_sha" > "$state/upgrade-source-before"
      printf '%s\n' "$backup" > "$state/upgrade-checkpoint"
    fi
    printf '%s\n' "$target_sha" > "$state/upgrade-pending"
    git -C "$root" switch --detach "$target_sha"
    "${compose[@]}" config --quiet
    if [[ "$native_upgrade" = true ]]; then
      # Git ancestry alone does not establish Alembic ancestry. Inspect the
      # candidate graph and recorded database heads before running any DDL.
      "${compose[@]}" run --rm --no-deps --build --entrypoint python db-bootstrap -c '
from alembic.config import Config
from alembic.script import ScriptDirectory
from scripts.wait_for_db import MIGRATIONS_DIR, _current_migration_heads, _database_url
try:
    config = Config(str(MIGRATIONS_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    graph = ScriptDirectory.from_config(config)
    current = _current_migration_heads(_database_url())
    heads = graph.get_heads()
    ancestry = {revision.revision for revision in graph.walk_revisions()}
    assert current and len(heads) == 1 and current <= ancestry
except Exception:
    raise SystemExit("ABORT: native upgrade migration graph is unqualified") from None
print("NATIVE_MIGRATION_GRAPH=PASS")
'
      # Keep the original provider available for the reviewed migration.
      "${compose[@]}" up -d --no-deps --no-recreate secret-store
      unseal_existing_native
    fi
    "${compose[@]}" run --rm --no-deps --build db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only
    "${compose[@]}" up -d --no-deps --build --force-recreate workspace
    prepare_frontend
    verify_app
    if [[ "$native_upgrade" = true ]]; then
      # Re-verify original identity after migration before publishing source.
      verify_native_ready
      verify_registration
      verify_storage
      verify_app
      printf '%s %s\n' "$target_sha" "$cluster_id" > "$state/native-upgrade-admitted"
    fi
    printf '%s\n' "$target_sha" > "$state/installed-source.tmp"
    mv -- "$state/installed-source.tmp" "$state/installed-source"
    : > "$state/worker-recreate-pending"
    rm -f -- "$state/upgrade-pending"
    echo 'APP_UPGRADE=PASS; OpenBao version unchanged. Run start, then verify actual worker and web UAT.'
    ;;
  native-stop-failed-recovery)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       -f "$state/recovery-prepared" && ! -L "$state/recovery-prepared" &&
       "$(cat "$state/prepared-source")" = "$source_sha" &&
       ( "$(cat "$state/install-mode")" = native-recovery ||
         ( "$(cat "$state/install-mode")" = native && -f "$state/native-restore-pending" ) ) ]] ||
      abort 'partial native recovery shutdown requires exact prepared source and recovery receipt'
    require_clean
    confirm 'Confirm partial recovery shutdown; retain data and all receipts for inspection'
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    if [[ -n "$running" ]]; then
      mapfile -t ids <<< "$running"
      docker_local stop "${ids[@]}"
    fi
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    [[ -z "$running" ]] || abort 'partial recovery target still active'
    echo 'PARTIAL_RECOVERY_STOPPED=PASS; no retry or deletion authorized.'
    ;;
  native-stop-failed-upgrade)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       "$(cat "$state/install-mode")" = native &&
       -f "$state/upgrade-pending" && -f "$state/upgrade-source-before" &&
       -f "$state/upgrade-checkpoint" ]] ||
      abort 'failed native upgrade shutdown requires retained upgrade receipts'
    before=$(cat "$state/upgrade-source-before")
    pending=$(cat "$state/upgrade-pending")
    [[ "$before" =~ ^[0-9a-f]{40}$ && "$pending" =~ ^[0-9a-f]{40}$ &&
       ( "$source_sha" = "$before" || "$source_sha" = "$pending" ) ]] ||
      abort 'failed upgrade source identity mismatch'
    require_clean
    confirm 'Confirm failed upgrade shutdown for independent rollback; retain all data and receipts'
    # Use reviewed project labels rather than the potentially changed
    # application model. Stop only containers carrying the exact target.
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    if [[ -n "$running" ]]; then
      mapfile -t ids <<< "$running"
      docker_local stop "${ids[@]}"
    fi
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    [[ -z "$running" ]] || abort 'failed upgrade target still active'
    printf 'Rollback checkpoint: %s\n' "$(cat "$state/upgrade-checkpoint")"
    echo 'FAILED_UPGRADE_STOPPED=PASS; restore into a new target at checkpoint source; no in-place downgrade.'
    ;;
  native-admit-recovery)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       "$(cat "$state/install-mode")" = native-recovery &&
       -f "$state/native-restore-pending" && -f "$state/native-material-ready" &&
       ! -e "$state/native-admission-attempted" && ! -e "$state/installed-source" ]] ||
      abort 'native admission requires completed material recovery and private terminal'
    require_clean
    cluster_id=$(cat "$state/cluster-id")
    recovery_source=$(cat "$state/recovery-source-project")
    [[ "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
       "$recovery_source" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ &&
       "$recovery_source" != "$project" &&
       "$(cat "$state/native-material-ready")" = "$source_sha $cluster_id" &&
       "$(cat "$state/native-restore-data-ready")" = "$source_sha $cluster_id" ]] ||
      abort 'native recovery admission receipt mismatch'
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$recovery_source")
    [[ -z "$running" ]] || abort 'original recovery source must remain stopped'
    verify_peer_inactive
    verify_native_ready
    verify_storage
    running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' \
      --filter "label=com.docker.compose.project=$project")
    while IFS= read -r service; do
      case "$service" in ''|db|redis|secret-store) ;; *) abort 'unexpected active recovery service' ;; esac
    done <<< "$running"
    [[ -f "$root/.env" && ! -L "$root/.env" && "$(stat -c %u "$root/.env")" = "$(id -u)" &&
       "$(stat -c %a "$root/.env")" = 600 &&
       -f "$state/recovery-startup-versions" && ! -L "$state/recovery-startup-versions" ]] ||
      abort 'private native selectors unavailable'
    mapfile -t versions < "$state/recovery-startup-versions"
    [[ "${#versions[@]}" = 4 ]] || abort 'native recovery version count mismatch'
    for prefix in FLASK INTEGRATION RESOLVER DATABASE; do
      [[ $(grep -Ec "^${prefix}_OPENBAO_VERSION=[1-9][0-9]*$" "$state/recovery-startup-versions") = 1 &&
         $(grep -Ec "^${prefix}_OPENBAO_VERSION=[1-9][0-9]*$" "$root/.env") = 1 ]] ||
        abort 'invalid native version selectors'
    done
    db_version=$(sed -n 's/^DATABASE_OPENBAO_VERSION=//p' "$state/recovery-startup-versions")
    confirm 'Confirm recovered runtime role reconciliation and independent configuration review'
    : > "$state/native-admission-attempted"
    "${compose[@]}" run --rm --no-deps native-runtime-reconcile --reconcile-runtime "$db_version"
    # Only numeric selectors are replaced; no credential is copied to ENV.
    selector_tmp=$(mktemp "$root/.env.recovery.XXXXXXXX")
    cp -- "$root/.env" "$selector_tmp"
    for reference in "${versions[@]}"; do
      sed -i "s/^${reference%%=*}=.*/$reference/" "$selector_tmp"
    done
    chmod 0600 "$selector_tmp"
    mv -T -- "$selector_tmp" "$root/.env"
    "${compose[@]}" config --quiet
    "${compose[@]}" up -d --no-deps workspace
    prepare_frontend
    verify_app
    verify_registration
    verify_peer_inactive
    # Finish the ordinary native lifecycle only after actual schema/ACL and
    # registration gates pass. A pending receipt blocks partial publication.
    printf '%s %s\n' "$source_sha" "$cluster_id" > "$state/native-recovery-admitted"
    printf '%s\n' native > "$state/install-mode.tmp"
    mv -- "$state/install-mode.tmp" "$state/install-mode"
    printf '%s\n' "$source_sha" > "$state/installed-source.tmp"
    mv -- "$state/installed-source.tmp" "$state/installed-source"
    rm -- "$state/native-restore-pending"
    echo 'NATIVE_RECOVERY_ADMISSION=PASS; workers remain stopped until resume and human UAT.'
    ;;
  native-recover-material)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       "$(cat "$state/install-mode")" = native-recovery &&
       -f "$state/native-restore-pending" && -f "$state/native-restore-data-ready" &&
       ! -e "$state/installed-source" && ! -e "$state/native-material-attempted" &&
       ! -e "$state/native-material-ready" ]] ||
      abort 'native recovery material requires a verified data restore and private terminal'
    require_clean
    cluster_id=$(cat "$state/cluster-id")
    recovery_source=$(cat "$state/recovery-source-project")
    [[ "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
       "$recovery_source" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ &&
       "$recovery_source" != "$project" &&
       "$(cat "$state/native-restore-data-ready")" = "$source_sha $cluster_id" ]] ||
      abort 'native data restore receipt mismatch'
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$recovery_source")
    [[ -z "$running" ]] || abort 'original recovery source must remain stopped'
    verify_peer_inactive
    running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' \
      --filter "label=com.docker.compose.project=$project")
    while IFS= read -r service; do
      case "$service" in ''|db|redis|secret-store) ;; *) abort 'unexpected active recovery service' ;; esac
    done <<< "$running"
    [[ -d "$state/startup" && ! -L "$state/startup" &&
       -z "$(find "$state/startup" -mindepth 1 -maxdepth 1 -print -quit)" ]] ||
      abort 'native recovery startup directory is not empty'
    [[ -f "$state/recovery-startup-versions" && ! -L "$state/recovery-startup-versions" ]] ||
      abort 'native recovery version receipt unavailable'
    mapfile -t versions < "$state/recovery-startup-versions"
    [[ "${#versions[@]}" = 4 ]] || abort 'native recovery version count mismatch'
    for prefix in FLASK INTEGRATION RESOLVER DATABASE; do
      [[ $(grep -Ec "^${prefix}_OPENBAO_VERSION=[1-9][0-9]*$" "$state/recovery-startup-versions") = 1 ]] ||
        abort 'invalid native recovery version reference'
    done
    confirm 'Confirm original unseal shares, recovery root custody and continued source exclusion'
    verify_storage
    "${compose[@]}" up -d --no-deps --no-recreate secret-store
    unseal_existing_native
    verify_peer_inactive
    : > "$state/native-material-attempted"
    "${compose[@]}" run --rm --no-deps native-startup-recover --recover "$cluster_id" "${versions[@]}"
    printf '%s %s\n' "$source_sha" "$cluster_id" > "$state/native-material-ready.tmp"
    mv -- "$state/native-material-ready.tmp" "$state/native-material-ready"
    echo 'NATIVE_RECOVERY_MATERIAL=PASS; role reconciliation and application admission still pending.'
    ;;
  native-restore-data)
    [[ $# -eq 1 && "$(cat "$state/install-mode")" = native-recovery &&
       -f "$state/recovery-prepared" && ! -e "$state/native-restore-pending" &&
       ! -e "$state/installed-source" && ! -e "$state/cluster-id" ]] ||
      abort 'native restore requires a separately prepared virgin native recovery target'
    require_clean
    [[ "$(cat "$state/prepared-source")" = "$source_sha" ]] || abort 'prepared source changed'
    validate_native_backup "$1" "$(cat "$state/web-port")"
    verify_peer_inactive
    confirm 'Confirm isolated native data restore, original recovery custody and stopped source'
    restore_payloads
    printf '%s %s\n' "$source_sha" "$cluster_id" > "$state/native-restore-data-ready.tmp"
    mv -- "$state/native-restore-data-ready.tmp" "$state/native-restore-data-ready"
    echo 'NATIVE_RESTORE_DATA=PASS; provider and application remain stopped.'
    echo 'Native unseal, startup material re-delivery and role reconciliation are not admitted yet.'
    ;;
  restore)
    [[ $# -eq 1 && -f "$state/recovery-prepared" && ! -e "$state/installed-source" &&
       "$(cat "$state/install-mode")" = recovery ]] || abort 'restore requires separately prepared empty recovery target'
    require_clean
    [[ "$(cat "$state/prepared-source")" = "$source_sha" ]] || abort 'prepared source changed'
    validate_backup "$1"
    verify_peer_inactive
    confirm 'Confirm isolated recovery, original Shamir custody and trusted private checkpoint'
    restore_payloads
    "${compose[@]}" up -d --no-deps workspace
    prepare_frontend
    verify_app
    printf '%s\n' "$source_sha" > "$state/installed-source"
    printf '%s\n' "$cluster_id" > "$state/cluster-id"
    printf '%s\n' "$source_project" > "$state/recovery-source-project"
    : > "$state/recovery-restored"
    "${compose[@]}" up -d --no-deps secret-store
    echo 'PAIRED_RESTORE=PASS (DB/schema/instance only); native unseal with ORIGINAL shares and verify before resume.'
    ;;
  *) abort 'unsupported lifecycle operation' ;;
esac
