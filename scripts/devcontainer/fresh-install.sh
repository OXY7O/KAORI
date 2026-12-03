#!/usr/bin/env bash
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"
[[ $# -eq 2 || ( $# -eq 3 && ( "$3" = --prepare-recovery || "$3" = --prepare-native-recovery || "$3" = --native ) ) ]] ||
  abort 'usage: fresh-install.sh PROJECT WEB_PORT [--prepare-recovery|--prepare-native-recovery|--native]'
mode=fresh
if [[ "${3:-}" = --prepare-recovery ]]; then mode=recovery; fi
if [[ "${3:-}" = --native ]]; then mode=native; fi
if [[ "${3:-}" = --prepare-native-recovery ]]; then mode=native-recovery; fi
fresh_context "$1"
port="$2"
check_port "$port"
[[ "$(id -u)" = 1000 && "$(id -g)" = 1000 ]] ||
  abort 'fresh local DevContainer requires host UID/GID 1000 for canonical vscode access'
[[ ! -e "$root/.env" && ! -L "$root/.env" && ! -e "$root/secrets" && ! -L "$root/secrets" ]] ||
  abort 'fresh checkout must not contain existing ENV or local secrets'
git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
  abort 'fresh/recovery target requires a clean tracked source checkout'
source_sha=$(git -C "$root" rev-parse HEAD)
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
trap 'echo "Fresh target retained for diagnosis; no automatic cleanup or reset." >&2' ERR

# Canonical initializer retains independent app/bootstrap/migrator roots.
init_options=()
if [[ "$mode" = native || "$mode" = native-recovery ]]; then
  init_options=(-e KAORI_DEV_FRESH_NATIVE=1)
  mkdir -m 0700 "$state/startup"
fi
volume="${project}_kaori_postgres_data"
docker_local volume create --label "com.docker.compose.project=$project" "$volume" >/dev/null
docker_local run --rm --user 1000:1000 \
  --mount "type=bind,source=$root,target=/workspace" \
  --mount "type=volume,source=$volume,target=/pgdata,readonly" \
  -e KAORI_DEV_DOCKER_INIT=1 "${init_options[@]}" python:3.12-alpine \
  python /workspace/.devcontainer/prepare-postgres-env.py
[[ -f "$root/.env" && -r "$root/secrets/devcontainer/postgres-bootstrap.env" &&
   -r "$root/secrets/devcontainer/postgres-migrate.env" ]] ||
  abort 'canonical initializer output is unreadable; no permission weakening'
if [[ "$mode" = fresh || "$mode" = native ]]; then
  docker_local run --rm --user 1000:1000 \
    --mount "type=bind,source=$root,target=/workspace,readonly" \
    python:3.12-alpine python /workspace/scripts/verify_environment_contract.py \
    --fresh-storage-env /workspace/.env
fi
sed -i "s|^KAORI_PUBLIC_BASE_URL=.*|KAORI_PUBLIC_BASE_URL=http://localhost:$port|" "$root/.env"
if [[ "$mode" = native ]]; then
  # Only the new restricted role password reaches the one-shot provisioner.
  # The independently held database superuser and migrator never enter it.
  grep "^KAORI_RUNTIME_PASSWORD=" "$root/secrets/devcontainer/postgres-bootstrap.env" > "$state/postgres-runtime.input"
  chmod 0600 "$state/postgres-runtime.input"
fi

# Local disposable CA and separate leaf identities. No CA key is mounted
# into a service; no existing trust material or secret is overwritten.
mkdir -m 0700 "$state/ca" "$state/pg-tls" "$state/config" "$state/config/tls" "$state/audit"
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 30 \
  -subj "/CN=$project local UAT CA" \
  -addext 'basicConstraints=critical,CA:TRUE' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout "$state/ca/ca.key" -out "$state/ca/ca.crt" >/dev/null 2>&1
issue_leaf() {
  local dns="$1" dir="$2"
  openssl req -new -newkey rsa:3072 -nodes -subj "/CN=$dns" \
    -keyout "$dir/server.key" -out "$state/ca/$dns.csr" >/dev/null 2>&1
  printf 'subjectAltName=DNS:%s\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' \
    "$dns" > "$state/ca/$dns.ext"
  openssl x509 -req -sha256 -days 14 -in "$state/ca/$dns.csr" \
    -CA "$state/ca/ca.crt" -CAkey "$state/ca/ca.key" -CAcreateserial \
    -extfile "$state/ca/$dns.ext" -out "$dir/server.crt" >/dev/null 2>&1
  cp "$state/ca/ca.crt" "$dir/ca.crt"
  chmod 0600 "$dir/server.key"
}
issue_leaf db "$state/pg-tls"
issue_leaf secret-store "$state/config/tls"
if [[ "$mode" = native || "$mode" = native-recovery ]]; then
  # Reuse the existing independent host-local DEV PKI.
  mkdir -m 0700 "$state/proxy-identities"
  for scope in registration checkpoint; do
    dir="$state/proxy-identities/$scope"
    mkdir -m 0700 "$dir"
    openssl req -new -newkey rsa:3072 -nodes -subj "/CN=$project-$scope" \
      -keyout "$dir/client.key" -out "$state/ca/$scope.csr" >/dev/null 2>&1
    printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=clientAuth\n' > "$state/ca/$scope.ext"
    openssl x509 -req -sha256 -days 14 -in "$state/ca/$scope.csr" \
      -CA "$state/ca/ca.crt" -CAkey "$state/ca/ca.key" -CAcreateserial \
      -extfile "$state/ca/$scope.ext" -out "$dir/client.crt" >/dev/null 2>&1
    openssl verify -purpose sslclient -CAfile "$state/ca/ca.crt" "$dir/client.crt" >/dev/null
    cp "$state/ca/ca.crt" "$dir/ca.crt"
    chmod 0600 "$dir/client.key"
    chmod 0644 "$dir/client.crt" "$dir/ca.crt"
  done
fi
cp "$state/ca/ca.crt" "$state/config/tls/client-ca.crt"
cp "$state/ca/ca.crt" "$state/config/tls/postgres-ca.pem"
cp "$state/ca/ca.crt" "$state/public-ca.crt"
chmod 0644 "$state/public-ca.crt"
cp "$root/deploy/server/secret-store/openbao.hcl.example" "$state/config/openbao.hcl"
password=$(openssl rand -hex 32)
printf 'KAORI_SECRET_STORE_PASSWORD=%s\n' "$password" > "$state/postgres-secret-store.env"
printf 'BAO_PG_CONNECTION_URL=postgresql://kaori_secret_store:%s@db:5432/kaori_secret_store?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem\n' \
  "$password" > "$state/secret-store.env"
unset password
chmod 0600 "$state/postgres-secret-store.env" "$state/secret-store.env"

# Discover ownership in the exact images; do not make key files world-readable.
docker_local image inspect "$image" >/dev/null 2>&1 || docker_local pull "$image"
docker_local run --rm --entrypoint bao "$image" version
docker_local run --rm --user 0 --entrypoint sh \
  --mount "type=bind,source=$state/pg-tls,target=/material" postgres:16 \
  -ec 'chown -R "$(id -u postgres):$(id -g postgres)" /material'
docker_local run --rm --user 0 --entrypoint sh \
  --mount "type=bind,source=$state/config,target=/material" \
  --mount "type=bind,source=$state/audit,target=/audit" "$image" \
  -ec 'chown -R "$(id -u openbao):$(id -g openbao)" /material /audit'

if [[ "$mode" = native || "$mode" = native-recovery ]]; then
  docker_local run --rm --user 0 --entrypoint sh \
    --mount "type=bind,source=$state/proxy-identities,target=/material" "$image" \
    -ec 'chown -R "$(id -u openbao):$(id -g openbao)" /material/registration /material/checkpoint'
fi
compose=(bash "$root/scripts/devcontainer/fresh-compose.sh" "$project")
"${compose[@]}" config --quiet
"${compose[@]}" up -d --wait db redis

# Require the final TCP/TLS server, not merely temporary initdb health.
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
echo 'PASS: dedicated PostgreSQL schema and verify-full TLS'
if [[ "$mode" = recovery || "$mode" = native-recovery ]]; then
  # Restore writes this volume before Compose starts workspace. Record the
  # same project/logical-volume ownership expected by Compose.
  docker_local volume create \
    --label "com.docker.compose.project=$project" \
    --label "com.docker.compose.volume=kaori_instance_data" \
    "${project}_kaori_instance_data" >/dev/null
  : > "$state/recovery-prepared"
  echo 'RECOVERY_TARGET_PREPARED=PASS; application schema and provider records remain empty.'
  exit 0
fi

if [[ "$mode" != native ]]; then
# Reuse canonical workspace ownership and virgin application bootstrap.
"${compose[@]}" up -d --no-deps workspace
ready=false
for _ in {1..30}; do
  if "${compose[@]}" exec -T -u vscode workspace test -w /workspace/kaori/instance; then
    ready=true; break
  fi
  sleep 2
done
[[ "$ready" = true ]] || abort 'workspace instance ownership not ready'
prepare_frontend
"${compose[@]}" run --rm --no-deps db-first-run
fi
"${compose[@]}" up -d --no-deps secret-store

# Native status is safe before initialization. Never automatically init,
# unseal, store recovery keys, change existing state, or pass a root token.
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
if [[ "$mode" = native ]]; then
  : > "$state/native-preinit"
  echo 'FRESH_NATIVE_PREINIT=PASS; application schema and workers not started.'
  echo 'Initialize/unseal natively, then lifecycle bootstrap PROJECT CLUSTER_ID. The approved audit device is declarative; bootstrap verifies it.'
  exit 0
fi
printf '%s\n' "$source_sha" > "$state/installed-source"
printf 'FRESH_OPENBAO_PREINIT=PASS project=%s web=http://localhost:%s\n' "$project" "$port"
echo 'Next: native operator initialization/unseal, lifecycle bootstrap and resume. Workers remain stopped.'
