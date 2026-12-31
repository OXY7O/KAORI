#!/usr/bin/env bash
set +x
set +a
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"
source "$root/scripts/devcontainer/preinit-progress.sh"
[[ $# -eq 3 && ( "$3" = --prepare-native-recovery || "$3" = --native || "$3" = --native-managed-issuer ) ]] ||
  abort 'usage: fresh-install.sh PROJECT WEB_PORT --native|--native-managed-issuer|--prepare-native-recovery'
mode=native
if [[ "$3" = --prepare-native-recovery ]]; then mode=native-recovery; fi
fresh_context "$1"
managed_issuer=false
if [[ "$3" = --native-managed-issuer ]]; then
  [[ "${KAORI_PORTABLE_PROJECT:-}" = "$project" && "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
    abort 'managed issuer preparation requires the exact portable fresh installer'
  managed_issuer=true
fi
port="$2"
check_port "$port"
[[ "$(id -u)" = 1000 && "$(id -g)" = 1000 ]] ||
  abort 'fresh local DevContainer requires host UID/GID 1000 for canonical vscode access'
[[ ! -e "$root/.env" && ! -L "$root/.env" && ! -e "$root/secrets" && ! -L "$root/secrets" ]] ||
  abort 'fresh checkout must not contain existing ENV or local secrets'
git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
  abort 'fresh/recovery target requires a clean tracked source checkout'
source_sha=$(git -C "$root" rev-parse HEAD)
# A selected managed installer must bring its existing signed public-recipient
# enrollment before the virgin target is reserved. Unselected legacy
# Development remains unchanged. This is key readback, not init authority.
selected_recipient=false
if [[ -e /run/kaori/fresh-owner-exchange || -L /run/kaori/fresh-owner-exchange ||
      -e /run/kaori/fresh-lifecycle-exchange || -L /run/kaori/fresh-lifecycle-exchange ]]; then
  [[ "$mode" = native && "${KAORI_PORTABLE_PROJECT:-}" = "$project" ]] ||
    abort 'selected public recipient material requires the exact native portable target'
  (cd "$root"; python3 -B -m scripts.devcontainer.fresh_selected_recipient_material validate "$project") ||
    abort 'selected public recipient enrollment is incomplete; target not initialized'
  selected_recipient=true
fi
command -v openssl >/dev/null || abort 'host openssl is required for local PKI'
docker_local compose version >/dev/null
containers=$(docker_local ps -a --format '{{.Names}}' --filter "label=com.docker.compose.project=$project")
volumes=$(docker_local volume ls --format '{{.Name}}')
networks=$(docker_local network ls --format '{{.Name}}')
[[ -z "$containers" ]] || abort 'project containers already exist; preserve them'
if grep -q "^${project}_" <<< "$volumes" || grep -q "^${project}_" <<< "$networks"; then
  abort 'project volume or network already exists; preserve it'
fi
[[ ! -e "$state" && ! -L "$state" ]] || abort 'target state exists; inspect or choose a new target'
mkdir -p "$HOME/.kaori-dev/fresh"
mkdir -m 0700 "$state"
printf '%s\n' "$root" > "$state/checkout"
printf '%s\n' "$port" > "$state/web-port"
printf '%s\n' "$mode" > "$state/install-mode"
printf '%s\n' "$source_sha" > "$state/prepared-source"
phase=reservation
trap 'rc=$?; if (( rc != 0 )); then preinit_progress "$phase" failed || true; preinit_report; echo "Fresh target retained for diagnosis; no automatic cleanup or reset." >&2; fi' EXIT
stage() {
  phase="$1"
  preinit_progress "$phase" running
}
stage reservation

# Canonical initializer retains independent app/bootstrap/migrator roots.
stage redis-material
mkdir -m 0700 "$state/startup" "$state/redis" "$state/postgres-credentials"
: > "$state/redis/redis.env"
if [[ "$mode" = native ]]; then prepare_local_redis fresh; fi
stage postgres-volume
volume="${project}_kaori_postgres_data"
docker_local volume create --label "com.docker.compose.project=$project" "$volume" >/dev/null
stage environment
docker_local run --rm --user 1000:1000 \
  --mount "type=bind,source=$root,target=/workspace" \
  --mount "type=volume,source=$volume,target=/pgdata,readonly" \
  --mount "type=bind,source=$state/postgres-credentials,target=/run/kaori/postgres-credentials" \
  -e KAORI_DEV_DOCKER_INIT=1 -e KAORI_DEV_FRESH_NATIVE=1 python:3.12-alpine \
  python /workspace/.devcontainer/prepare-postgres-env.py
[[ -f "$root/.env" ]] || abort 'canonical initializer output is unreadable; no permission weakening'
require_native_db_credentials
stage environment-contract
if [[ "$mode" = native ]]; then
  docker_local run --rm --user 1000:1000 \
    --mount "type=bind,source=$root,target=/workspace,readonly" \
    python:3.12-alpine python /workspace/scripts/verify_environment_contract.py \
    --fresh-storage-env /workspace/.env
fi
sed -i "s|^KAORI_PUBLIC_BASE_URL=.*|KAORI_PUBLIC_BASE_URL=http://localhost:$port|" "$root/.env"
if [[ "$mode" = native ]]; then
  # Only the new restricted role password reaches the one-shot provisioner.
  # The independently held database superuser and migrator never enter it.
  grep "^KAORI_RUNTIME_PASSWORD=" "$state/postgres-credentials/postgres-bootstrap.env" > "$state/postgres-runtime.input"
  chmod 0600 "$state/postgres-runtime.input"
fi

# Shared disposable CA and distinct service identities, outside runtime mounts.
stage pki
pki_options=()
proxy_scopes=(registration checkpoint)
if [[ "$managed_issuer" = true ]]; then
  pki_options=(--managed-issuer)
  proxy_scopes+=(issuer-owner issuer-checker issuer-possession)
fi
mkdir -m 0700 "$state/config" "$state/audit"
bash "$root/scripts/setup/internal-pki.sh" "$project" "$state/ca" \
  "$state/pg-tls" db "$state/config/tls" "$state/proxy-identities" "${pki_options[@]}"
cp "$state/ca/ca.crt" "$state/config/tls/client-ca.crt"
cp "$state/ca/ca.crt" "$state/config/tls/postgres-ca.pem"
cp "$state/ca/ca.crt" "$state/public-ca.crt"
chmod 0644 "$state/public-ca.crt"
cp "$root/deploy/server/secret-store/openbao.hcl.example" "$state/config/openbao.hcl"
if [[ "$selected_recipient" = true ]]; then
  (cd "$root"; python3 -B -m scripts.devcontainer.fresh_selected_recipient_material install "$project") ||
    abort 'selected public recipient delivery refused; preserve target'
fi
# Deliver reviewed non-secret HCL alongside each private client identity.
# Never bind a host-checkout file directly to the non-root Proxy process.
for scope in "${proxy_scopes[@]}"; do
  install -m 0600 "$root/deploy/server/secret-store/$scope-proxy.hcl" "$state/proxy-identities/$scope/proxy.hcl"
done
password=$(openssl rand -hex 32)
printf 'KAORI_SECRET_STORE_PASSWORD=%s\n' "$password" > "$state/postgres-secret-store.env"
printf 'BAO_PG_CONNECTION_URL=postgresql://kaori_secret_store:%s@db:5432/kaori_secret_store?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem\n' \
  "$password" > "$state/secret-store.env"
unset password
chmod 0600 "$state/postgres-secret-store.env" "$state/secret-store.env"

# Discover ownership in the exact images; do not make key files world-readable.
stage image-ownership
docker_local image inspect "$image" >/dev/null 2>&1 || docker_local pull "$image"
docker_local run --rm --entrypoint bao "$image" version
docker_local run --rm --user 0 --entrypoint sh \
  --mount "type=bind,source=$state/pg-tls,target=/material" postgres:16 \
  -ec 'chown -R "$(id -u postgres):$(id -g postgres)" /material'
docker_local run --rm --user 0 --entrypoint sh \
  --mount "type=bind,source=$state/config,target=/material" \
  --mount "type=bind,source=$state/audit,target=/audit" "$image" \
  -ec 'chown -R "$(id -u openbao):$(id -g openbao)" /material /audit'

docker_local run --rm --user 0 --entrypoint sh \
  --mount "type=bind,source=$state/proxy-identities,target=/material" "$image" \
  -ec 'chown -R "$(id -u openbao):$(id -g openbao)" "$@"' -- "${proxy_scopes[@]/#//material/}"
# Prove the exact provider image's non-root identity can read the entire
# client configuration before initializing any database or provider.
for scope in "${proxy_scopes[@]}"; do
  docker_local run --rm --network none --user openbao --entrypoint sh \
    --mount "type=bind,source=$state/proxy-identities/$scope,target=/material,readonly" "$image" \
    -ec 'for asset in proxy.hcl ca.crt client.crt client.key; do
      test -s "/material/$asset" && test -r "/material/$asset" || exit 1
      head -c 1 "/material/$asset" >/dev/null
    done' || abort "native $scope Proxy material unreadable by provider identity"
done
if [[ "$managed_issuer" = true ]]; then
  # Record only after all native proxy files are readable by their exact
  # workload user. This flag never enables the UI or runtime controller.
  printf '%s\n' "$source_sha" > "$state/managed-issuer-prepared-source"
fi
stage compose-config
compose=(bash "$root/scripts/devcontainer/fresh-compose.sh" "$project")
"${compose[@]}" config --quiet
# Resolve and build the reviewed application images before any provider
# initialization or recovery-share ceremony. No services are started here.
if [[ -n "${KAORI_PORTABLE_PROJECT:-}" && "$mode" = native ]]; then
  stage application-image-build
  "${compose[@]}" build
  "${compose[@]}" automation-build
  cli_evidence 'Development images prepared' 'PORTABLE_APPLICATION_IMAGES=PASS'
fi
stage database-redis-start
if [[ "$mode" = native ]]; then
  "${compose[@]}" up -d --build --wait db redis
  verify_local_redis
else
  "${compose[@]}" up -d --build --wait db
fi

# Require the final TCP/TLS server, not merely temporary initdb health.
stage storage-verification
verified=false
for _ in {1..60}; do
  if "${compose[@]}" exec -T db sh -ec '
    export PGPASSWORD="$KAORI_SECRET_STORE_PASSWORD"
    export PGSSLMODE=verify-full
    export PGSSLROOTCERT="$PGDATA/kaori-secret-store-tls/ca.crt"
    psql -X -w -v ON_ERROR_STOP=1 -h db -U kaori_secret_store -d kaori_secret_store \
      -f /opt/kaori-secret-store/verify-storage-transport.sql
  ' >/dev/null 2>&1; then verified=true; break; fi
  sleep 2
done
[[ "$verified" = true ]] || abort 'final dedicated TLS connection failed'
"${compose[@]}" exec -T db psql -X -v ON_ERROR_STOP=1 -U postgres \
  -d kaori_secret_store -f /opt/kaori-secret-store/verify-storage-schema.sql
"${compose[@]}" exec -T db sh -ec '
  export PGPASSWORD="$KAORI_SECRET_STORE_PASSWORD" PGSSLMODE=disable
  if psql -X -w -h db -U kaori_secret_store -d kaori_secret_store \
    -c "SELECT 1" >/dev/null 2>&1; then
    echo "ABORT: dedicated role allowed cleartext" >&2; exit 1
  fi
  echo "PASS: dedicated role cleartext connection rejected"
'
cli_evidence 'PostgreSQL schema and encrypted connection verified' 'PASS: dedicated PostgreSQL schema and verify-full TLS'
if [[ "$mode" = native-recovery ]]; then
  # Restore writes this volume before Compose starts workspace. Record the
  # same project/logical-volume ownership expected by Compose.
  docker_local volume create \
    --label "com.docker.compose.project=$project" \
    --label "com.docker.compose.volume=kaori_instance_data" \
    "${project}_kaori_instance_data" >/dev/null
  : > "$state/recovery-prepared"
  preinit_progress complete passed
  echo 'RECOVERY_TARGET_PREPARED=PASS; application schema and provider records remain empty.'
  exit 0
fi

stage provider-start
"${compose[@]}" up -d --no-deps secret-store

# Native status is safe before initialization. Never automatically init,
# unseal, store recovery keys, change existing state, or pass a root token.
stage provider-status
uninitialized=false
for _ in {1..30}; do
  status=$("${compose[@]}" exec -T secret-store env \
    BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt \
    bao status -format=json 2>/dev/null) && rc=0 || rc=$?
  if [[ "$rc" = 2 ]] && grep -Eq '"initialized"[[:space:]]*:[[:space:]]*false' <<< "$status"; then
    uninitialized=true
    break
  fi
  if [[ "$rc" = 0 ]] || grep -Eq '"initialized"[[:space:]]*:[[:space:]]*true' <<< "$status"; then
    abort 'unexpected initialized provider; preserve and inspect target'
  fi
  sleep 2
done
[[ "$uninitialized" = true ]] || abort 'fresh provider status could not be qualified'
: > "$state/native-preinit"
preinit_progress complete passed
cli_evidence 'Infrastructure prepared; application initialization is next' 'FRESH_NATIVE_PREINIT=PASS; application schema and workers not started.'
echo 'Initialize/unseal natively, then lifecycle bootstrap PROJECT CLUSTER_ID. The approved audit device is declarative; bootstrap verifies it.'
