#!/usr/bin/env bash
# Synthetic replay of the native checkpoint payload, never a deployment command.
set -euo pipefail
shopt -s inherit_errexit
umask 077
root=$(git rev-parse --show-toplevel)
cd "$root"
pg=$(docker image inspect --format '{{.Id}}' "${KAORI_QA_POSTGRES_IMAGE:?Supply cached PostgreSQL image}")
source scripts/devcontainer/fresh-common.sh
docker image inspect "$image" python:3.12-alpine >/dev/null
work=$(mktemp -d /tmp/kaori-checkpoint-qa.XXXXXXXX)
suffix=$(basename "$work" | cut -d. -f2 | tr '[:upper:]' '[:lower:]')
src="kaori-dev-fresh-qa-src-$suffix"
dst="kaori-dev-fresh-qa-dst-$suffix"
net="kaori-checkpoint-qa-$suffix"
cleanup() {
  for target in "$src" "$dst"; do
    docker rm -f "$target-bao" "$target-db" >/dev/null 2>&1 || true
    docker volume rm "${target}_kaori_instance_data" >/dev/null 2>&1 || true
  done
  docker network rm "$net" >/dev/null 2>&1 || true
  [[ "$work" == /tmp/kaori-checkpoint-qa.* ]] && rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
for fn in validate_native_backup checkpoint restore_payloads; do
  awk -v prefix="$fn() {" '$0 == prefix { active=1 }
    active { print; if ($0 == "}") { found=1; exit } }
    END { if (!found) exit 1 }' scripts/devcontainer/lifecycle.sh >> "$work/functions"
done
source "$work/functions"
docker network create --internal "$net" >/dev/null
start_db() {
  local target="$1"
  db="$target-db"
  docker run -d --pull never --network "$net" --name "$db" \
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
openssl req -new -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=checkpoint-qa \
  -addext "subjectAltName=DNS:$src-bao,DNS:$dst-bao" -keyout "$work/tls.key" -out "$work/tls.crt" >/dev/null 2>&1
start_bao() {
  local target="$1"
  cat > "$work/$target.hcl" <<EOF
disable_mlock = true
api_addr = "https://$target-bao:8200"
listener "tcp" {
  address = "0.0.0.0:8200"
  tls_cert_file = "/qa/tls.crt"
  tls_key_file = "/qa/tls.key"
}
storage "postgresql" {
  connection_url = "postgresql://kaori_secret_store_owner@$target-db/kaori_secret_store?sslmode=disable"
  ha_enabled = false
  skip_create_table = true
}
EOF
  docker run -d --pull never --network "$net" --name "$target-bao" \
    --label "com.docker.compose.project=$target" --user "$(id -u):$(id -g)" --cap-drop ALL \
    -v "$work/tls.key:/qa/tls.key:ro" -v "$work/tls.crt:/qa/tls.crt:ro" \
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
  docker exec -i -e "BAO_ADDR=https://$provider:8200" -e BAO_CACERT=/qa/tls.crt "$provider" bao "$@"
}
authenticated() {
  docker exec -i -e "BAO_ADDR=https://$provider:8200" -e BAO_CACERT=/qa/tls.crt \
    "$provider" sh -ec 'read -r BAO_TOKEN; export BAO_TOKEN; exec bao "$@"' sh "$@" < "$work/token"
}
provider_id() { bao status -format=json | python3 -c 'import json,sys; print(json.load(sys.stdin)["cluster_id"])'; }
unseal() {
  for n in 0 1 2; do
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["unseal_keys_b64"][int(sys.argv[2])])' "$work/init" "$n" |
      docker exec -i -e "BAO_ADDR=https://$provider:8200" -e BAO_CACERT=/qa/tls.crt "$provider" \
      sh -ec 'read -r key; exec bao operator unseal "$key"' >/dev/null
  done
}
start_db "$src"
start_bao "$src"
bao operator init -key-shares=5 -key-threshold=3 -format=json > "$work/init"
python3 -c 'import json,sys; print(json.load(sys.stdin)["root_token"])' < "$work/init" > "$work/token"
unseal
cluster_id=$(provider_id)
authenticated secrets enable -path=inventory kv-v2 >/dev/null
authenticated kv put -mount=inventory x300 fingerprint=synthetic-inventory execution_authorized=false >/dev/null
docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U kaori_migrator -d kaori -v cluster="$cluster_id" <<'SQL'
CREATE TABLE public.openbao_instances (internal_slot text PRIMARY KEY, cluster_id text NOT NULL);
INSERT INTO public.openbao_instances VALUES ('bundled', :'cluster');
CREATE TABLE public.capsule_handoff_ledger_events (id integer);
CREATE TABLE public.capsule_handoff_audit_batches (id integer);
CREATE TABLE public.capsule_handoff_resource_consent_records (id integer);
CREATE TABLE public.audit_events (id integer);
CREATE TABLE public.alembic_version (version_num text);
INSERT INTO public.alembic_version VALUES ('synthetic_head');
CREATE TABLE public.inventory_receipt (fingerprint text, version integer, execution_authorized boolean);
INSERT INTO public.inventory_receipt VALUES ('synthetic-inventory', 1, false);
SQL
docker run --rm --pull never --network none -v "${src}_kaori_instance_data:/data" python:3.12-alpine \
  sh -ec 'echo synthetic-report > /data/report; mkdir /data/celery-beat; touch /data/celery-beat/transient'
docker stop "$provider" >/dev/null
project="$src"
state="$work/source-state"
mkdir "$state"
printf '5566\n' > "$state/web-port"
printf 'native\n' > "$state/install-mode"
installed_sha=$(git rev-parse HEAD)
native_versions=$(printf '%s_OPENBAO_VERSION=1\n' FLASK INTEGRATION RESOLVER DATABASE REDIS)
backup=$(checkpoint)
[[ "$(cat "$state/latest-checkpoint")" = "$backup" ]]
docker start "$provider" >/dev/null
await_bao
unseal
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
validate_native_backup "$backup" 5567
start_db "$dst"
action=native-restore-data
restore_payloads
[[ -f "$state/native-restore-pending" && ! -e "$state/install-mode" && ! -e "$state/native-upgrade-admitted" ]]
[[ "$(cat "$state/cluster-id")" = "$cluster_id" && "$(cat "$state/recovery-source-project")" = "$src" ]]
[[ "$(cat "$state/recovery-startup-versions")" = "$native_versions" ]]
[[ "$(cat "$work/source-state/install-mode")" = native ]]
expect_refusal 'recovery databases are not empty' restore_payloads
[[ "$(query kaori "SELECT fingerprint || ':' || version || ':' || execution_authorized FROM inventory_receipt")" = synthetic-inventory:1:false ]]
probe=$(docker exec -i "$db" psql -Xq -v ON_ERROR_STOP=1 -U kaori_runtime -d kaori -v expected_head=synthetic_head \
  < scripts/devcontainer/verify_postgres_runtime_grants.sql)
[[ "$probe" = DEVCONTAINER_RUNTIME_GRANTS=PASS ]]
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
