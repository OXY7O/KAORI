#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
source "$ROOT_DIR/scripts/devcontainer/cli-presentation.sh"
BASE_COMPOSE="${KAORI_BASE_COMPOSE:-$ROOT_DIR/compose.production.yml}"
SERVER_COMPOSE="${KAORI_SERVER_COMPOSE:-$SCRIPT_DIR/compose.server.yml}"
KAORI_DEPLOY_ENV_FILE="${KAORI_DEPLOY_ENV_FILE:-/etc/kaori/deploy.env}"
KAORI_APP_ENV_FILE="${KAORI_APP_ENV_FILE:-/etc/kaori/app.env}"
KAORI_SECRETS_ENV_FILE="${KAORI_SECRETS_ENV_FILE:-/etc/kaori/secrets.env}"
KAORI_RELEASE_ENV_FILE="${KAORI_RELEASE_ENV_FILE:-/var/lib/kaori/deploy-state/release.env}"
KAORI_EXPECTED_IMAGE="${KAORI_EXPECTED_IMAGE:-}"
restart_check=false

fail() {
  printf '❌ KAORI server verification failed · %s\n' "$*" >&2
  exit 1
}

native_candidate=false
before_beat=false
external_runtime=false
if [[ "${1:-}" == '--native-candidate' || "${1:-}" == '--native-before-beat' ||
      "${1:-}" == '--external-native-candidate' || "${1:-}" == '--external-native-before-beat' ]]; then
  case "$1" in --native-before-beat|--external-native-before-beat) before_beat=true;; esac
  case "$1" in --external-*) external_runtime=true;; esac
  shift
  # Reuse the exact read-only native preflight and its Compose selection.
  if [[ "$external_runtime" = true ]]; then
    [[ $# = 4 ]] || fail 'External runtime verification requires exact cluster'
    runtime_cluster="$4"
    source "$SCRIPT_DIR/native-preflight.sh" "$1" "$2" "$3" --external-infrastructure
    select_external_runtime_model "$runtime_cluster"
  else
    source "$SCRIPT_DIR/native-preflight.sh" "$@"
  fi
  native_candidate=true
  KAORI_EXPECTED_IMAGE="$KAORI_IMAGE"
  restart_check=true
else
if [[ "${1:-}" == '--restart-check' ]]; then
  restart_check=true
  shift
fi
[[ $# -eq 0 ]] || fail 'usage: verify.sh [--restart-check]'

command -v docker >/dev/null 2>&1 || fail 'docker is required'
[[ -r "$KAORI_DEPLOY_ENV_FILE" ]] || fail "deployment environment is not readable: $KAORI_DEPLOY_ENV_FILE"
set -a
# shellcheck source=/dev/null
source "$KAORI_DEPLOY_ENV_FILE"
set +a
KAORI_APP_ENV_FILE="${KAORI_APP_ENV_FILE:-/etc/kaori/app.env}"
KAORI_SECRETS_ENV_FILE="${KAORI_SECRETS_ENV_FILE:-/etc/kaori/secrets.env}"
KAORI_RELEASE_ENV_FILE="${KAORI_RELEASE_ENV_FILE:-${KAORI_ACTIVE_RELEASE_ENV_FILE:-/var/lib/kaori/deploy-state/release.env}}"
KAORI_POSTGRES_ADMIN_ENV_FILE="${KAORI_POSTGRES_ADMIN_ENV_FILE:-/etc/kaori/postgres-admin.env}"
KAORI_POSTGRES_MIGRATION_ENV_FILE="${KAORI_POSTGRES_MIGRATION_ENV_FILE:-/etc/kaori/postgres-migrate.env}"
export KAORI_APP_ENV_FILE KAORI_SECRETS_ENV_FILE KAORI_RELEASE_ENV_FILE

for path in "$KAORI_APP_ENV_FILE" "$KAORI_SECRETS_ENV_FILE" "$KAORI_RELEASE_ENV_FILE"; do
  [[ -r "$path" ]] || fail "runtime environment is not readable: $path"
done

# shellcheck source=deploy/server/release-state.sh
source "$SCRIPT_DIR/release-state.sh"
kaori_validate_target_config || fail "configured runtime target identity is unsafe"
load_current_release_identity || fail 'current release identity is unavailable'
compose=(docker compose --env-file "$KAORI_DEPLOY_ENV_FILE" -f "$BASE_COMPOSE" -f "$SERVER_COMPOSE")
"${compose[@]}" config --quiet || fail 'Compose configuration is invalid'
fi

application_services=(
  web worker registry-security-worker maintenance-worker runtime-worker validation-worker analytics-worker
  reports-worker forecasting-worker resolver-execution-worker resolver-maintenance-worker beat
)
if [[ "$before_beat" = true ]]; then
  application_services=("${application_services[@]:0:11}")
fi
database_services=(postgres redis)
if [[ "$external_runtime" = true ]]; then database_services=(redis); fi
services=("${database_services[@]}" "${application_services[@]}")
if [[ "$native_candidate" = true ]]; then services+=(secret-store); fi
printf '⏳ Verifying web, ten workers, Beat, PostgreSQL and Redis container states\n'

for service in "${services[@]}"; do
  cid="$("${compose[@]}" ps -q "$service")"
  [[ -n "$cid" ]] || fail "$service has no container"
  runtime_status="$(docker inspect --format '{{.State.Status}}' "$cid")"
  [[ "$runtime_status" == 'running' ]] || fail "$service is not running (status=$runtime_status)"
done
printf '✅ Runtime containers running\n'

printf '⏳ Verifying database/cache health and private ports\n'
for service in "${database_services[@]}"; do
  cid="$("${compose[@]}" ps -q "$service")"
  health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' "$cid")"
  [[ "$health" == 'healthy' ]] || fail "$service is not healthy (health=$health)"
  published_ports="$(docker inspect --format '{{json .NetworkSettings.Ports}}' "$cid")"
  [[ "$published_ports" != *'HostPort'* ]] || fail "$service unexpectedly publishes a host port"
done
printf '✅ PostgreSQL / Redis private and healthy\n'
if [[ "$native_candidate" = true ]]; then
  provider_cid="$("${compose[@]}" ps -q secret-store)"
  [[ "$(docker inspect --format '{{.Config.Image}}' "$provider_cid")" = "$KAORI_SECRET_STORE_IMAGE" ]] || fail 'provider image mismatch'
  [[ "$(docker inspect --format '{{json .NetworkSettings.Ports}}' "$provider_cid")" != *HostPort* ]] || fail 'provider unexpectedly publishes a port'
fi

web_cid="$("${compose[@]}" ps -q web)"
web_ports="$(docker inspect --format '{{json .NetworkSettings.Ports}}' "$web_cid")"
if [[ "$native_candidate" = true && -n "${KAORI_LOCAL_WEB_PORT:-}" ]]; then
  python3 -c 'import json,sys; sys.exit(0 if json.loads(sys.argv[1]) == {"5000/tcp":[{"HostIp":"127.0.0.1","HostPort":sys.argv[2]}]} else 1)' \
    "$web_ports" "$KAORI_LOCAL_WEB_PORT" || fail 'Local web publication differs from approved loopback port'
  cli_status PASS 'Web published on the approved loopback port only.'
else
  [[ "$web_ports" != *'HostPort'* ]] || fail 'web unexpectedly publishes a host port'
  printf '✅ KAORI web is Docker-network only\n'
fi


if [[ -n "$KAORI_EXPECTED_IMAGE" ]]; then
  printf '⏳ Verifying every application service uses accepted immutable digest\n'
  [[ "$KAORI_EXPECTED_IMAGE" =~ @sha256:[0-9a-f]{64}$ ]] || fail 'KAORI_EXPECTED_IMAGE must be immutable'
  for service in "${application_services[@]}"; do
    cid="$("${compose[@]}" ps -q "$service")"
    configured_image="$(docker inspect --format '{{.Config.Image}}' "$cid")"
    [[ "$configured_image" == "$KAORI_EXPECTED_IMAGE" ]] || fail "$service is not running expected immutable image"
    if [[ "$native_candidate" = true ]]; then
      [[ "$(docker inspect --format '{{.Image}}' "$cid")" = "$(docker image inspect --format '{{.Id}}' "$KAORI_EXPECTED_IMAGE")" ]] || fail "$service actual image ID differs"
    fi
  done
  cli_evidence 'Application image verified' '🐳 Immutable application image PASS'
fi

printf '⏳ Verifying exact Beat count and ten target worker queues\n'
beat_count="$("${compose[@]}" ps -q beat | sed '/^$/d' | wc -l | tr -d ' ')"
if [[ "$before_beat" = true ]]; then
  [[ "$beat_count" = 0 ]] || fail "Beat must remain stopped before worker admission"
else
  [[ "$beat_count" = 1 ]] || fail "expected exactly one Beat container, found $beat_count"
fi

# Inspect the configured fleet once, and fail closed unless every expected
# worker reports a nonempty queue list. A global inspect from each container
# could pass based on another worker's response and repeats broker broadcasts.
worker_services=(
  worker registry-security-worker maintenance-worker runtime-worker
  validation-worker analytics-worker reports-worker forecasting-worker
  resolver-execution-worker resolver-maintenance-worker
)
expected_nodes=()
expected_queues=()
probe_cid=""
for service in "${worker_services[@]}"; do
  cid="$("${compose[@]}" ps -q "$service")"
  [[ -n "$cid" ]] || fail "$service has no container for queue inspection"
  [[ -n "$probe_cid" ]] || probe_cid="$cid"
  container_hostname="$(docker inspect --format '{{.Config.Hostname}}' "$cid")"
  [[ "$container_hostname" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]] ||
    fail "$service has an invalid container hostname"
  case "$service" in
    worker) node_prefix=inventory ;;
    registry-security-worker) node_prefix=registry-security ;;
    reports-worker) node_prefix=reports ;;
    *) node_prefix=celery ;;
  esac
  expected_nodes+=("$node_prefix@$container_hostname")
  case "$service" in
    worker) queue=inventory ;;
    registry-security-worker) key=REGISTRY_SECURITY_CELERY_QUEUE ;;
    maintenance-worker) key=JOB_MAINTENANCE_CELERY_QUEUE ;;
    runtime-worker) key=INTEGRATION_RUNTIME_CELERY_QUEUE ;;
    validation-worker) key=INTEGRATION_VALIDATION_CELERY_QUEUE ;;
    analytics-worker) key=ANALYTICS_CELERY_QUEUE ;;
    reports-worker) key=REPORTS_CELERY_QUEUE ;;
    forecasting-worker) key=FORECASTING_CELERY_QUEUE ;;
    resolver-execution-worker) key=RESOLVER_EXECUTION_CELERY_QUEUE ;;
    resolver-maintenance-worker) key=RESOLVER_MAINTENANCE_CELERY_QUEUE ;;
  esac
  if [[ "$native_candidate" = true && "$service" != worker ]]; then
    queue="$(docker exec "$cid" printenv "$key")" || fail "missing configured queue: $service"
  fi
  if [[ "$native_candidate" = true ]]; then
    [[ "$queue" =~ ^[a-zA-Z0-9._-]+$ ]] || fail "invalid single queue: $service"
    expected_queues+=("$queue")
  fi
done

destination_csv="$(IFS=,; printf '%s' "${expected_nodes[*]}")"
service_csv="$(IFS=,; printf '%s' "${worker_services[*]}")"
queue_csv="$(IFS=,; printf '%s' "${expected_queues[*]}")"
if ! queue_response="$(docker exec "$probe_cid" celery --app celery_worker:celery_app inspect \
  --json --timeout=20 --destination="$destination_csv" active_queues 2>/dev/null)"; then
  fail 'targeted Celery active_queues inspection failed'
fi

# The check is intentionally stricter than Celery's CLI exit code: all ten
# individually named workers must reply, each with a valid active queue.
docker exec -i "$probe_cid" python -c '
import json
import sys

expected = sys.argv[1].split(",")
services = sys.argv[2].split(",")
expected_queues = sys.argv[3].split(",") if sys.argv[3] else []
if expected_queues and (len(expected_queues) != 10 or len(set(expected_queues)) != 10):
    raise SystemExit("expected ten distinct queues")
if len(expected) != 10 or len(services) != 10 or len(set(expected)) != len(expected):
    raise SystemExit("duplicate or incomplete expected Celery worker identities")
try:
    actual = json.load(sys.stdin)
except (ValueError, TypeError):
    raise SystemExit("invalid Celery inspect JSON response") from None
if not isinstance(actual, dict):
    raise SystemExit("Celery inspect reply must be a node-keyed object")
if expected_queues and set(actual) != set(expected):
    raise SystemExit("unexpected worker identities")
for index, (node, service) in enumerate(zip(expected, services, strict=True)):
    queues = actual.get(node)
    if not isinstance(queues, list) or not queues:
        raise SystemExit(f"{service} did not report active queues")
    if any(
        not isinstance(queue, dict)
        or not isinstance(queue.get("name"), str)
        or not queue["name"].strip()
        for queue in queues
    ):
        raise SystemExit(f"{service} reported invalid active queues")
    if expected_queues and [queue["name"] for queue in queues] != [expected_queues[index]]:
        raise SystemExit(f"{service} queue differs from admitted configuration")
' "$destination_csv" "$service_csv" "$queue_csv" <<<"$queue_response" ||
  fail 'worker queue readiness admission failed'
cli_evidence 'Worker queues and scheduler verified' '✅ Worker queues and Beat PASS'
# Verify actual database sessions and environment of each running service;
# Compose parity alone is insufficient to establish runtime least privilege.
printf '⏳ Verifying effective PostgreSQL access for every application service\n'
for service in "${application_services[@]}"; do
  cid="$("${compose[@]}" ps -q "$service")"
  # Module execution includes the application root in sys.path, unlike
  # direct script execution from /app/scripts in the production image.
  docker exec -w /app "$cid" python -m scripts.server_database_boundary runtime >/dev/null ||
    fail "$service failed PostgreSQL runtime identity/immutable-ledger admission"
  if [[ "$native_candidate" = true ]]; then
    docker exec -w /app "$cid" python -c '
from urllib.parse import urlsplit
from redis import Redis
from run import app
try:
    for name, index in (("REDIS_URL", 0), ("CELERY_BROKER_URL", 1),
                        ("RATELIMIT_STORAGE_URI", 2), ("CELERY_RESULT_BACKEND", 3)):
        value = app.config[name]
        url = urlsplit(value)
        if (url.scheme != "redis" or url.hostname != "redis" or url.port != 6379
                or url.path != f"/{index}" or not url.password):
            raise ValueError()
        client = Redis.from_url(value, socket_connect_timeout=5, socket_timeout=5)
        try:
            if client.ping() is not True:
                raise ValueError()
        finally:
            client.close()
except Exception:
    raise SystemExit("Native Redis consumer qualification failed") from None
' >/dev/null || fail "$service failed authenticated Redis consumer qualification"
  fi
done
cli_evidence 'Restricted database access verified' '🔒 Every application service has restricted PostgreSQL access PASS'


printf '⏳ Verifying internal web readiness (not public-edge acceptance)\n'
if [[ "$native_candidate" = true && -n "${KAORI_LOCAL_WEB_PORT:-}" ]]; then
  "${compose[@]}" exec -T web python -c 'import ssl,urllib.request; urllib.request.urlopen("https://localhost:5000/health/ready",context=ssl.create_default_context(cafile="/run/kaori/local-web-tls/ca.crt"),timeout=10).read()' \
    >/dev/null || fail 'internal HTTPS readiness failed'
else
  "${compose[@]}" exec -T web python -c \
    "import urllib.request; request = urllib.request.Request('http://127.0.0.1:5000/health/ready', headers={'Host': 'localhost'}); urllib.request.urlopen(request, timeout=10).read()" \
    >/dev/null || fail 'internal web readiness failed inside the web container'
fi
cli_evidence 'Internal application readiness verified' '🩺 Internal web:5000 readiness PASS'

if [[ "$restart_check" == 'true' ]]; then
  restart_before="$(docker inspect --format '{{.RestartCount}}' "$web_cid")"
  sleep 2
  restart_after="$(docker inspect --format '{{.RestartCount}}' "$web_cid")"
  [[ "$restart_after" == "$restart_before" ]] || fail 'web container restarted during verification window'
fi

cli_evidence 'Application health checks completed' '✅ KAORI internal server verification PASS'
