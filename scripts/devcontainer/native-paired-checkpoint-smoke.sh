#!/usr/bin/env bash
# Synthetic replay of the native checkpoint payload, never a deployment command.
set -euo pipefail
shopt -s inherit_errexit
umask 077
[[ "$(id -u)" != 0 ]] || { echo "Use the non-root local review account" >&2; exit 1; }
root=$(git rev-parse --show-toplevel)
cd "$root"
review_head=$(git rev-parse HEAD)
checkpoint_source=${KAORI_QA_INSTALLED_SOURCE:-$review_head}
[[ "$checkpoint_source" =~ ^[a-f0-9]{40}$ ]]
git merge-base --is-ancestor "$checkpoint_source" "$review_head"
# Only replay a same-schema historical source in this fixture. This is not
# an installed marker or permission to change deployment authority.
git diff --quiet "$checkpoint_source" "$review_head" -- migrations scripts/devcontainer/provision_native_startup.py
pg=$(docker image inspect --format '{{.Id}}' "${KAORI_QA_POSTGRES_IMAGE:?Supply cached PostgreSQL image}")
runner=$(docker image inspect --format '{{.Id}}' "${KAORI_QA_WORKSPACE_IMAGE:?Supply the cached KAORI development image}")
case "${1:-}" in
  '') full=false ;;
  --full-schema)
    full=true
    worker=${KAORI_QA_WORKER_IMAGE:?Supply the cached official worker digest}
    [[ "$worker" =~ ^ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}$ ]]
    docker image inspect "$worker" redis:7-alpine >/dev/null ;;
  *) echo 'Usage: native-paired-checkpoint-smoke.sh [--full-schema]' >&2; exit 2 ;;
esac
transition_source=${KAORI_QA_TRANSITION_SOURCE:-}
if [[ -n "$transition_source" ]]; then
  [[ "$full" = true && "$transition_source" =~ ^[a-f0-9]{40}$ && "$checkpoint_source" != "$transition_source" ]]
  git merge-base --is-ancestor "$checkpoint_source" "$transition_source"
  git diff --quiet "$transition_source" -- app migrations Dockerfile requirements \
    scripts/devcontainer/grant_postgres_runtime.sql scripts/devcontainer/verify_postgres_runtime_grants.sql \
    scripts/devcontainer/provision_native_startup.py scripts/wait_for_db.py
  [[ "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$runner")" = "$transition_source" ]]
fi
source scripts/devcontainer/fresh-common.sh
docker image inspect "$image" python:3.12-alpine >/dev/null
work=$(mktemp -d /tmp/kaori-checkpoint-qa.XXXXXXXX)
suffix=$(basename "$work" | cut -d. -f2 | tr '[:upper:]' '[:lower:]')
src="kaori-dev-fresh-qa-src-$suffix"
dst="kaori-dev-fresh-qa-dst-$suffix"
net="kaori-checkpoint-qa-$suffix"
cleanup() {
  for target in "$src" "$dst"; do
    docker rm -f "$target-worker" "$target-redis" "$target-proxy" "$target-bao" "$target-db" >/dev/null 2>&1 || true
    docker volume rm "${target}_kaori_instance_data" >/dev/null 2>&1 || true
  done
  docker network rm "$net" >/dev/null 2>&1 || true
  [[ "$work" == /tmp/kaori-checkpoint-qa.* ]] && rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
installer_root="$work/checkpoint-source"
mkdir -p "$installer_root/scripts/devcontainer"
for path in scripts/devcontainer/lifecycle.sh scripts/devcontainer/grant_postgres_runtime.sql; do
  git show "$checkpoint_source:$path" > "$installer_root/$path"
done
checkpoint_evidence=scripts/devcontainer/native_transition_evidence.py
if git cat-file -e "$checkpoint_source:$checkpoint_evidence" 2>/dev/null; then
  git show "$checkpoint_source:$checkpoint_evidence" > "$installer_root/$checkpoint_evidence"
fi
for fn in validate_native_backup checkpoint restore_payloads verify_app; do
  awk -v prefix="$fn() {" '$0 == prefix { active=1 }
    active { print; if ($0 == "}") { found=1; exit } }
    END { if (!found) exit 1 }' "$installer_root/scripts/devcontainer/lifecycle.sh" >> "$work/functions"
done
source "$work/functions"
# The live transition driver is not used. Load its checkpoint/fence leaf and
# the standard lifecycle resume guard from the reviewed working source.
for fn in checkpoint_and_fence_native_transition require_installed; do
  awk -v prefix="$fn() {" '$0 == prefix { active=1 }
    active { print; if ($0 == "}") { found=1; exit } }
    END { if (!found) exit 1 }' scripts/devcontainer/lifecycle.sh >> "$work/transition-functions"
done
source "$work/transition-functions"
docker network create --internal "$net" >/dev/null
start_db() {
  local target="$1"
  db="$target-db"
  docker run -d --pull never --network "$net" --network-alias db --name "$db" \
    --label "com.docker.compose.project=$target" --label com.docker.compose.service=db \
    --tmpfs /var/lib/postgresql/data --tmpfs /docker-entrypoint-initdb.d \
    -e POSTGRES_HOST_AUTH_METHOD=trust --entrypoint /usr/local/bin/docker-entrypoint.sh "$pg" postgres >/dev/null
  for _ in {1..60}; do
    if [[ "$(docker exec "$db" cat /proc/1/comm)" = postgres ]] &&
       docker exec "$db" pg_isready -q -U postgres; then break; fi
    sleep .25
  done
  docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U postgres <<'SQL'
CREATE ROLE kaori_migrator LOGIN;
CREATE ROLE kaori_runtime LOGIN;
CREATE ROLE kaori_secret_store_owner LOGIN;
CREATE DATABASE kaori OWNER kaori_migrator;
CREATE DATABASE kaori_secret_store OWNER kaori_secret_store_owner;
SQL
  docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U kaori_secret_store_owner -d kaori_secret_store <<'SQL'
CREATE TABLE public.openbao_kv_store (
  parent_path text COLLATE "C" NOT NULL, path text COLLATE "C", key text COLLATE "C",
  value bytea, PRIMARY KEY (path, key)
);
CREATE INDEX openbao_kv_store_idx ON public.openbao_kv_store (parent_path);
SQL
  docker volume create "${target}_kaori_instance_data" >/dev/null
}
# Test adapters for only the Docker calls used by these functions; no CLI dispatch.
fixture_compose() {
  test "$1 $2 $3" = 'exec -T db'
  shift 3
  docker exec -i "$db" "$@"
}
compose=(fixture_compose)
docker_local() {
  if [[ "$1" = run ]]; then shift; docker run --pull never "$@"; else docker "$@"; fi
}
query() { docker exec "$db" psql -XAtq -v ON_ERROR_STOP=1 -U postgres -d "$1" -c "$2"; }
verify_storage() {
  [[ "$(query kaori_secret_store "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid='public.openbao_kv_store'::regclass")" = kaori_secret_store_owner ]]
}
ensure_quiescent() {
  [[ "$(docker inspect -f '{{.State.Running}}' "$project-bao" 2>/dev/null || true)" != true ]] || return 1
  [[ "$(query postgres "SELECT count(*) FROM pg_stat_activity WHERE datname IN ('kaori','kaori_secret_store')")" = 0 ]]
}
mkdir "$work/startup" "$work/proxy"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=checkpoint-qa \
  -addext basicConstraints=critical,CA:TRUE -keyout "$work/ca.key" -out "$work/ca.crt" >/dev/null 2>&1
for leaf in tls client; do
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=checkpoint-qa-$leaf" \
    -keyout "$work/$leaf.key" -out "$work/$leaf.csr" >/dev/null 2>&1
  {
    echo 'basicConstraints=critical,CA:FALSE'
    echo 'keyUsage=critical,digitalSignature,keyEncipherment'
    if [[ "$leaf" = tls ]]; then
      echo 'extendedKeyUsage=serverAuth'
      echo "subjectAltName=DNS:secret-store,DNS:$src-bao,DNS:$dst-bao"
    else
      echo 'extendedKeyUsage=clientAuth'
    fi
  } > "$work/leaf.ext"
  openssl x509 -req -in "$work/$leaf.csr" -CA "$work/ca.crt" -CAkey "$work/ca.key" \
    -CAcreateserial -days 1 -extfile "$work/leaf.ext" -out "$work/$leaf.crt" >/dev/null 2>&1
done
cp "$work/ca.crt" "$work/client.crt" "$work/client.key" "$work/proxy/"
cp deploy/server/secret-store/checkpoint-proxy.hcl "$work/proxy/proxy.hcl"
printf 'KAORI_RUNTIME_PASSWORD=%s\n' "$(openssl rand -hex 32)" > "$work/postgres.input"
printf 'REDIS_PASSWORD=%s\n' "$(openssl rand -hex 32)" > "$work/redis.input"
openssl rand -hex 32 > "$work/migrator.input"
printf 'Checkpoint-QA!%s\n' "$(openssl rand -hex 32)" > "$work/admin.input"
echo "requirepass $(cut -d= -f2 "$work/redis.input")" > "$work/redis.conf"
start_redis() {
  docker run -d --pull never --network "$net" --network-alias redis --name "$1-redis" \
    --user "$(id -u):$(id -g)" --cap-drop ALL --read-only --tmpfs /data \
    -v "$work/redis.conf:/qa/redis.conf:ro" redis:7-alpine redis-server /qa/redis.conf \
    --save '' --appendonly no >/dev/null
}
start_bao() {
  local target="$1"
  cat > "$work/$target.hcl" <<EOF
disable_mlock = true
api_addr = "https://$target-bao:8200"
listener "tcp" {
  address = "0.0.0.0:8200"
  tls_cert_file = "/qa/tls.crt"
  tls_key_file = "/qa/tls.key"
  tls_client_ca_file = "/qa/ca.crt"
}
audit "file" "kaori-operator" {
  description = "Restricted internal OpenBao audit evidence"
  options = { file_path = "/openbao/audit/audit.jsonl" }
}
storage "postgresql" {
  connection_url = "postgresql://kaori_secret_store_owner@$target-db/kaori_secret_store?sslmode=disable"
  ha_enabled = false
  skip_create_table = true
}
EOF
  docker run -d --pull never --network "$net" --network-alias secret-store --name "$target-bao" \
    --label "com.docker.compose.project=$target" --user "$(id -u):$(id -g)" --cap-drop ALL \
    --tmpfs "/openbao/audit:rw,noexec,nosuid,nodev,uid=$(id -u),gid=$(id -g),mode=0700" \
    -v "$work/ca.crt:/qa/ca.crt:ro" -v "$work/tls.key:/qa/tls.key:ro" -v "$work/tls.crt:/qa/tls.crt:ro" \
    -v "$work/$target.hcl:/qa/$target.hcl:ro" --entrypoint bao "$image" server -config="/qa/$target.hcl" >/dev/null
  provider="$target-bao"
  await_bao
}
await_bao() {
  for _ in {1..60}; do
    rc=0
    status=$(bao status -format=json 2>/dev/null) || rc=$?
    if [[ "$rc" = 0 || "$rc" = 2 ]]; then return 0; fi
    sleep .25
  done
  echo 'Disposable OpenBao did not become ready' >&2
  return 1
}
bao() {
  docker exec -i -e "BAO_ADDR=https://$provider:8200" -e BAO_CACERT=/qa/ca.crt "$provider" bao "$@"
}
authenticated() {
  docker exec -i -e "BAO_ADDR=https://$provider:8200" -e BAO_CACERT=/qa/ca.crt \
    "$provider" sh -ec 'read -r BAO_TOKEN; export BAO_TOKEN; exec bao "$@"' sh "$@" < "$work/token"
}
provider_id() { bao status -format=json | python3 -c 'import json,sys; print(json.load(sys.stdin)["cluster_id"])'; }
unseal() {
  for n in 0 1 2; do
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["unseal_keys_b64"][int(sys.argv[2])])' "$work/init" "$n" |
      docker exec -i -e "BAO_ADDR=https://$provider:8200" -e BAO_CACERT=/qa/ca.crt "$provider" \
      sh -ec 'read -r key; exec bao operator unseal "$key"' >/dev/null
  done
}
startup_job() {
  local network="$1"
  shift
  docker run --rm -i --pull never --network "$network" --read-only \
    --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /tmp:rw,noexec,nosuid,size=32m -e APP_ENV=development -e KAORI_CONFIG_ENV_MODE=process \
    -e FLASK_SKIP_DOTENV=1 -e PYTHONDONTWRITEBYTECODE=1 \
    -e INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200 \
    -e INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/openbao-ca.crt \
    -v "$work/ca.crt:/run/kaori/openbao-ca.crt:ro" -v "$root:/src:ro" -w /src \
    "$@"
}
runtime_env=(
  -e SECRET_KEY_SOURCE=protected-file -e FLASK_OPENBAO_VERSION=1
  -e FLASK_SIGNING_KEY_FILE=/run/kaori/native-startup/flask-signing.json
  -e INTEGRATION_CREDENTIAL_KEY_SOURCE=protected-file -e INTEGRATION_OPENBAO_VERSION=1
  -e INTEGRATION_KEYRING_FILE=/run/kaori/native-startup/integration-keyring.json
  -e RESOLVER_TOKEN_SIGNING_KEY_SOURCE=protected-file -e RESOLVER_OPENBAO_VERSION=1
  -e RESOLVER_SIGNING_KEY_FILE=/run/kaori/native-startup/resolver-signing.json
  -e DATABASE_URL_SOURCE=protected-file -e DATABASE_OPENBAO_VERSION=1
  -e DATABASE_MATERIAL_FILE=/run/kaori/native-startup/postgresql-runtime.json
  -e REDIS_CONNECTION_SOURCE=protected-file -e REDIS_OPENBAO_VERSION=1
  -e REDIS_MATERIAL_FILE=/run/kaori/native-startup/redis-clients.json
  -e AUTOMATION_EXECUTION_ENABLED=false
  -v "$work/startup:/run/kaori/native-startup:ro"
)
start_db "$src"
start_bao "$src"
bao operator init -key-shares=5 -key-threshold=3 -format=json > "$work/init"
python3 -c 'import json,sys; print(json.load(sys.stdin)["root_token"])' < "$work/init" > "$work/token"
unseal
cluster_id=$(provider_id)
startup_job "$net" -v "$work/startup:/run/kaori/native-startup" \
  -v "$work/client.crt:/run/kaori/checkpoint-public/client.crt:ro" \
  -v "$work/postgres.input:/run/kaori/postgres-runtime.input:ro" \
  -v "$work/redis.input:/run/kaori/redis-auth.input:ro" --entrypoint python "$runner" \
  -m scripts.devcontainer.provision_native_startup "$cluster_id" --proxy-installer-stdin < "$work/token"
authenticated secrets enable -path=inventory kv-v2 >/dev/null
authenticated kv put -mount=inventory x300 fingerprint=synthetic-inventory execution_authorized=false >/dev/null
if [[ "$full" = true ]]; then
  start_redis "$src"
  docker run --rm --pull never --network none -v "${src}_kaori_instance_data:/data" python:3.12-alpine \
    chown "$(id -u):$(id -g)" /data
  # Product schema and first-admin commands on a disposable database.
  startup_job "$net" "${runtime_env[@]}" -v "${src}_kaori_instance_data:/src/instance" \
    -v "$installer_root/scripts/devcontainer/grant_postgres_runtime.sql:/src/scripts/devcontainer/grant_postgres_runtime.sql:ro" \
    -v "$work/migrator.input:/qa/migrator.input:ro" -v "$work/admin.input:/qa/admin.input:ro" \
    --entrypoint sh "$runner" -ec '
      export KAORI_MIGRATOR_PASSWORD=$(cat /qa/migrator.input)
      export KAORI_NATIVE_FRESH_BOOTSTRAP=1 KAORI_NATIVE_SCHEMA_ONLY=1
      sh scripts/devcontainer/bootstrap-db.sh --fresh-native
      unset KAORI_MIGRATOR_PASSWORD
      export ADMIN_USERNAME=checkpoint-qa ADMIN_EMAIL=checkpoint-qa@example.invalid
      export ADMIN_PASSWORD=$(cat /qa/admin.input)
      flask --app run:app bootstrap-admin
    '
  # Inactive reference used only by the paired checkpoint identity check.
  # Provider registration and execution authority are not under test here.
  docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U kaori_migrator -d kaori -v cluster="$cluster_id" <<'SQL'
WITH fixture AS (
    INSERT INTO public.integration_instances
      (integration_type, provider_key, adapter_key, name, enabled, lifecycle_status, created_at, updated_at)
      VALUES ('secrets_pki', 'openbao', 'openbao', 'Synthetic checkpoint reference', false, 'active', now(), now())
    RETURNING id
)
INSERT INTO public.openbao_instances
  (integration_instance_id, ownership, internal_slot, endpoint, cluster_id, auth_mount, role_id, secret_id)
SELECT id, 'internal', 'bundled', 'https://secret-store:8200', :'cluster', 'disabled-fixture', 'disabled', 'disabled'
FROM fixture;
SQL
else
docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U kaori_migrator -d kaori -v cluster="$cluster_id" <<'SQL'
CREATE TABLE public.openbao_instances (internal_slot text PRIMARY KEY, cluster_id text NOT NULL);
INSERT INTO public.openbao_instances VALUES ('bundled', :'cluster');
CREATE TABLE public.capsule_handoff_ledger_events (id integer);
CREATE TABLE public.capsule_handoff_audit_batches (id integer);
CREATE TABLE public.capsule_handoff_resource_consent_records (id integer);
CREATE TABLE public.audit_events (id integer);
CREATE TABLE public.alembic_version (version_num text);
INSERT INTO public.alembic_version VALUES ('synthetic_head');
SQL
fi
docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U kaori_migrator -d kaori -v cluster="$cluster_id" <<'SQL'
CREATE TABLE public.inventory_receipt (fingerprint text, version integer, execution_authorized boolean);
INSERT INTO public.inventory_receipt VALUES ('synthetic-inventory', 1, false);
SQL
docker run --rm --pull never --network none -v "${src}_kaori_instance_data:/data" python:3.12-alpine \
  sh -ec 'echo synthetic-report > /data/report; mkdir /data/celery-beat; touch /data/celery-beat/transient'
docker stop "$provider" >/dev/null
if [[ "$full" = true ]]; then docker stop "$src-redis" >/dev/null; fi
project="$src"
state="$work/$src"
mkdir "$state"
printf '5566\n' > "$state/web-port"
printf 'native\n' > "$state/install-mode"
installed_sha="$checkpoint_source"
native_versions=$(printf '%s_OPENBAO_VERSION=1\n' FLASK INTEGRATION RESOLVER DATABASE REDIS)
backup=$(checkpoint)
[[ "$(cat "$state/latest-checkpoint")" = "$backup" ]]
if [[ "$checkpoint_source" = "$review_head" ]]; then
  # Synthetic already-consumed approval. Signature/lock behavior is covered
  # by the gate smokes; never use real recovery material or the trial target.
  op=79918818-5a87-48d1-8a55-b41d6ba330a2
  approval_pin=$(printf 'paired-checkpoint-fixture' | sha256sum | cut -d ' ' -f 1)
  candidate=$(git rev-parse "$review_head^")
  printf 'native-transition-v1 %s\n' "$approval_pin" > "$state/native-transition-$op.spent"
  checkpoint_and_fence_native_transition "$op" "$approval_pin" "$candidate"
  fresh=$(cat "$state/latest-checkpoint")
  [[ "$fresh" != "$backup" && -f "$backup/SHA256SUMS" ]]
  backup="$fresh"
  # The same guard used by ordinary lifecycle startup refuses even before
  # reading the installed source, and the marker has no legacy recovery authority.
  if refusal=$(require_installed 2>&1) || [[ "$refusal" != *'incomplete upgrade or recovery'* ]]; then
    abort 'normal lifecycle bypassed the transition marker'
  fi
  (cd "$backup"; sha256sum --status -c SHA256SUMS)
  echo 'PASS: fresh native checkpoint fenced ordinary lifecycle; original backup retained'
fi
docker start "$provider" >/dev/null
await_bao
unseal
if [[ -n "$transition_source" ]]; then
  # Candidate runs only against the synthetic source. Its writes must be
  # reversible by the real installed-source checkpoint functions below.
  schema_before=$(query kaori 'SELECT version_num FROM public.alembic_version')
  receipt_before=$(query kaori "SELECT fingerprint || ':' || version || ':' || execution_authorized FROM inventory_receipt")
  manifest_before=$(sha256sum "$backup/SHA256SUMS")
  [[ "$receipt_before" = synthetic-inventory:1:false && "$(provider_id)" = "$cluster_id" ]]
  docker exec -i -e PGAPPNAME=kaori-devcontainer-runtime-grants "$db" \
    psql -Xq -v ON_ERROR_STOP=1 -U kaori_migrator -d kaori \
    < scripts/devcontainer/grant_postgres_runtime.sql
  [[ "$(docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U kaori_runtime -d kaori \
    -v expected_head="$schema_before" < scripts/devcontainer/verify_postgres_runtime_grants.sql)" = DEVCONTAINER_RUNTIME_GRANTS=PASS ]]
  [[ "$(query kaori 'SELECT version_num FROM public.alembic_version')" = "$schema_before" ]]
  [[ "$(query kaori "SELECT fingerprint || ':' || version || ':' || execution_authorized FROM inventory_receipt")" = "$receipt_before" ]]
  [[ "$(provider_id)" = "$cluster_id" ]]
  authenticated kv get -mount=inventory -format=json x300 | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"]; assert d["metadata"]["version"]==1 and d["data"]["fingerprint"]=="synthetic-inventory" and d["data"]["execution_authorized"]=="false"'
  docker start "$src-redis" >/dev/null
  startup_job "$net" "${runtime_env[@]}" --entrypoint python "$runner" -c '
from run import app
assert app.config["AUTOMATION_EXECUTION_ENABLED"] is False
assert app.test_client().get("/health/ready").status_code == 200
'
  echo 'PASS: cross-revision fixture kept provider, inventory, schema and receipt; exact candidate became ready with execution disabled'
  # Simulate a startup version mismatch after applying the candidate grants.
  # No admission receipt or new provider identity must be created.
  startup_job "$net" "${runtime_env[@]}" -e DATABASE_OPENBAO_VERSION=2 --entrypoint python "$runner" -c '
from scripts.wait_for_db import _database_url
try:
    _database_url()
except (RuntimeError, ValueError):
    print("PASS: protected startup rejected a wrong version")
else:
    raise SystemExit("candidate accepted incorrect startup version")
'
  [[ ! -e "$state/native-upgrade-admitted" && "$(sha256sum "$backup/SHA256SUMS")" = "$manifest_before" ]]
  docker stop "$src-redis" >/dev/null
fi
authenticated kv put -mount=inventory x300 fingerprint=source-only execution_authorized=false >/dev/null
[[ "$(authenticated kv get -mount=inventory -field=fingerprint x300)" = source-only ]]
docker stop "$provider" "$db" >/dev/null
project="$dst"
state="$work/restore-state"
mkdir "$state"
source_sha="$installed_sha"
expect_refusal() {
  local why="$1" output
  shift
  if output=$("$@" 2>&1) || [[ "$output" != *"$why"* ]]; then
    echo "Expected refusal: $why" >&2
    return 1
  fi
}
cp "$backup/openbao.dump" "$work/openbao.clean"
printf corrupt >> "$backup/openbao.dump"
expect_refusal 'checkpoint checksum mismatch' validate_native_backup "$backup" 5567
cp "$work/openbao.clean" "$backup/openbao.dump"
(source_sha=0000000000000000000000000000000000000000
 expect_refusal 'exact format, source' validate_native_backup "$backup" 5567)
if [[ "$review_head" != "$checkpoint_source" ]]; then
  (source_sha="$review_head"; expect_refusal 'exact format, source' validate_native_backup "$backup" 5567)
  echo 'PASS: historical checkpoint refused the review candidate source as a direct restore target'
fi
validate_native_backup "$backup" 5567
start_db "$dst"
action=native-restore-data
(root="$installer_root"; restore_payloads)
[[ -f "$state/native-restore-pending" && ! -e "$state/install-mode" && ! -e "$state/native-upgrade-admitted" ]]
[[ "$(cat "$state/cluster-id")" = "$cluster_id" && "$(cat "$state/recovery-source-project")" = "$src" ]]
[[ "$(cat "$state/recovery-startup-versions")" = "$native_versions" ]]
[[ "$(cat "$work/$src/install-mode")" = native ]]
expect_refusal 'recovery databases are not empty' restore_payloads
[[ "$(query kaori "SELECT fingerprint || ':' || version || ':' || execution_authorized FROM inventory_receipt")" = synthetic-inventory:1:false ]]
schema_head=$(query kaori 'SELECT version_num FROM public.alembic_version')
verify_restored_grants() {
  docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U kaori_runtime -d kaori -v expected_head="$schema_head" \
    < scripts/devcontainer/verify_postgres_runtime_grants.sql
}
if git diff --quiet "$checkpoint_source" "$review_head" -- scripts/devcontainer/grant_postgres_runtime.sql; then
  [[ "$(verify_restored_grants)" = DEVCONTAINER_RUNTIME_GRANTS=PASS ]]
else
  # This historical baseline must retain the original write access; do not
  # apply the candidate ACL just to make a rollback check pass.
  [[ "$(query kaori "SELECT has_table_privilege('kaori_runtime', 'public.capsule_handoff_audit_batches', 'UPDATE,DELETE') AND has_table_privilege('kaori_runtime', 'public.capsule_handoff_resource_consent_records', 'UPDATE,DELETE')")" = t ]]
  expect_refusal 'Runtime grant qualification refused for public.capsule_handoff_audit_batches' verify_restored_grants
  echo 'PASS: rollback retained installed-source ACLs; candidate runtime grant verifier still refused'
fi
docker run --rm --pull never --network none -v "${dst}_kaori_instance_data:/data:ro" python:3.12-alpine \
  sh -ec 'test "$(cat /data/report)" = synthetic-report && test ! -e /data/celery-beat'
start_bao "$dst"
printf '%s' "$status" | python3 -c 'import json,sys; s=json.load(sys.stdin); assert s["initialized"] and s["sealed"]'
unseal
[[ "$(provider_id)" = "$cluster_id" ]]
[[ "$(authenticated kv get -mount=inventory -field=fingerprint x300)" = synthetic-inventory ]]
authenticated kv get -mount=inventory -format=json x300 | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"]; assert d["metadata"]["version"] == 1 and d["data"]["execution_authorized"] == "false"'
echo 'PASS: native paired payload restored same provider and KV version, matching app receipt, grants and instance data'
echo 'PASS: wrong source, damaged checkpoint and overwrite refused; recovery stayed pending without admitting the app'

docker run -d --pull never --network "$net" --name "$dst-proxy" --read-only \
  --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,size=32m -v "$work/proxy:/run/kaori/checkpoint-proxy:ro" \
  --entrypoint bao "$image" proxy -config=/run/kaori/checkpoint-proxy/proxy.hcl >/dev/null
mapfile -t refs < "$state/recovery-startup-versions"
compare_startup() {
  startup_job "container:$dst-proxy" -v "$2:/run/kaori/native-startup:ro" --entrypoint python "$runner" \
    -m scripts.devcontainer.provision_native_startup --proxy-compare "$1" "${refs[@]}"
}
for _ in {1..20}; do
  if result=$(compare_startup "$cluster_id" "$work/startup" 2>&1); then break; fi
  [[ "$(docker inspect --format '{{.State.Running}}' "$dst-proxy")" = true ]]
  sleep 1
done
[[ "$result" == *'NATIVE_STARTUP_EQUIVALENCE=PASS 5/5; native Proxy; no material displayed'* ]]
printf '%s\n' "$result"
expect_refusal 'ABORT: native startup delivery incomplete' compare_startup 00000000-0000-0000-0000-000000000000 "$work/startup"
cp -a "$work/startup" "$work/wrong-startup"
python3 - "$work/wrong-startup/flask-signing.json" <<'FIXTURE'
import json
import secrets
import sys
from pathlib import Path

path = Path(sys.argv[1])
envelope = json.loads(path.read_text())
envelope['material']['key'] = secrets.token_urlsafe(48)
path.write_text(json.dumps(envelope))
FIXTURE
expect_refusal 'ABORT: native startup delivery incomplete' compare_startup "$cluster_id" "$work/wrong-startup"
compare_startup "$cluster_id" "$work/startup"
echo 'PASS: restored native Proxy denied wrong cluster and different material at the same version'


# Verify the real workspace admission check used before resume can start
# workers. A positive database connection makes the negative independent
# of a dead service. The dedicated worker image has no migration graph;
# do not force a worker-only WAIT_FOR_SCHEMA path or launch the consumer.
fixture_app_compose() {
  [[ "$1 $2 $3 $4 $5" = 'exec -T -u vscode workspace' ]] || return 1
  shift 5
  startup_job "$net" -e DATABASE_URL_SOURCE=protected-file -e DATABASE_OPENBAO_VERSION=1 \
    -e DATABASE_MATERIAL_FILE=/run/kaori/native-startup/postgresql-runtime.json \
    -v "$work/startup:/run/kaori/native-startup:ro" --entrypoint python "$runner" "${@:2}"
}
compose=(fixture_app_compose)
if [[ "$full" = false ]]; then
  fixture_app_compose exec -T -u vscode workspace python -c '
from scripts.wait_for_db import _current_migration_heads, _database_url
assert _current_migration_heads(_database_url()) == {"synthetic_head"}
print("PASS: workspace resolved protected database material and read restored Alembic marker")
'
  expect_refusal 'schema/head or runtime boundary not qualified' verify_app
  [[ -f "$state/native-restore-pending" && ! -e "$state/installed-source" ]]
  echo 'PASS: the installer workspace gate refused schema admission; the automation worker was not started'
else
  verify_app
  start_redis "$dst"
  startup_job "$net" "${runtime_env[@]}" --entrypoint python "$runner" -c '
from run import app
assert app.config["AUTOMATION_EXECUTION_ENABLED"] is False
response = app.test_client().get("/health/ready")
assert response.status_code == 200, (response.status_code, response.get_json())
print("PASS: KAORI readiness endpoint returned HTTP 200 with restored startup and storage")
'
  # Actual image CMD consumes only the fresh synthetic broker's empty queue.
  worker_name="$dst-worker"
  docker run -d --pull never --network "$net" --name "$worker_name" \
    --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
    -e APP_ENV=development -e KAORI_CONFIG_ENV_MODE=process -e FLASK_SKIP_DOTENV=1 \
    -e HOME=/tmp -e WAIT_FOR_DB=true "${runtime_env[@]}" "$worker" >/dev/null
  worker_host=$(docker exec "$worker_name" hostname)
  for _ in {1..12}; do
    [[ "$(docker inspect --format '{{.State.Running}}' "$worker_name")" = true ]] || {
      docker logs "$worker_name" 2>&1 | grep -E 'Error|ABORT|unqualified' | tail -5 >&2 || true
      exit 1
    }
    if reply=$(docker exec "$worker_name" celery --app celery_worker:celery_app inspect \
        --timeout 4 --destination "automation@$worker_host" ping 2>/dev/null) &&
       [[ "$reply" == *"automation@$worker_host: OK"* && "$reply" == *pong* ]]; then
      echo 'PASS: published automation worker returned targeted Celery pong after restored schema and runtime ACL admission'
      exit 0
    fi
    sleep .5
  done
  echo 'Worker did not return a targeted pong' >&2
  exit 1
fi
