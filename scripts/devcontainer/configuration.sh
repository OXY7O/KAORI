#!/usr/bin/env bash
# Bounded native Development configuration inspection and baseline enrollment (#5643).
set +x
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"

usage() {
  printf '%s\n' 'Usage: ./kaori config show|validate|diff|enroll|apply|rollback --project PROJECT' \
    'Candidate: REPORT_STORAGE_STATUS_CACHE_SECONDS (0-300 seconds).' \
    'Only the generated default native profile is supported. Apply/rollback require a stopped web and private terminal.'
}
[[ $# -gt 0 ]] || { usage; abort 'select a configuration operation'; }
if [[ "$1" = help || "$1" = --help ]]; then
  [[ $# = 1 ]] || abort 'help takes no additional arguments'
  usage
  exit 0
fi
operation="$1"
case "$operation" in show|validate|diff|enroll|apply|rollback|verify-baseline|verify-candidate) ;; *) abort 'unknown configuration operation';; esac
[[ $# = 3 && "$2" = --project ]] || abort 'configuration requires explicit --project'
fresh_context "$3"
require_native_target
[[ "$(cat "$state/install-mode")" = native ]] ||
  abort 'completed native target without pending lifecycle operations required'
if [[ "$operation" = apply || "$operation" = rollback ]]; then
  [[ -t 0 && -t 1 && -t 2 ]] || abort 'configuration mutation requires a private interactive terminal'
  command -v flock >/dev/null || abort 'flock required'
  exec 7>"$HOME/.kaori-dev/fresh/$project.wizard.lock"
  flock -n 7 || abort 'another installation wizard is active'
  exec bash "$root/scripts/devcontainer/lifecycle.sh" "config-$operation" "$project"
fi
[[ -f "$state/installed-source" && ! -L "$state/installed-source" &&
   -f "$state/cluster-id" && ! -L "$state/cluster-id" &&
   ! -e "$state/upgrade-pending" && ! -L "$state/upgrade-pending" &&
   ! -e "$state/native-restore-pending" && ! -L "$state/native-restore-pending" ]] ||
  abort 'completed native target without pending lifecycle operations required'
if [[ "$operation" = enroll ]]; then
  [[ ! -e "$state/config-pending" && ! -L "$state/config-pending" ]] || abort 'configuration transaction pending'
  [[ -t 0 && -t 1 && -t 2 ]] || abort 'baseline enrollment requires a private interactive terminal'
  command -v flock >/dev/null || abort 'flock required'
  exec 7>"$HOME/.kaori-dev/fresh/$project.wizard.lock"
  flock -n 7 || abort 'another installation wizard is active'
  exec 8>"$HOME/.kaori-dev/fresh/lifecycle.lock"
  flock -n 8 || abort 'another local lifecycle action is active'
  exec 9>"$state/lifecycle.lock"
  flock -n 9 || abort 'exit foreground web before enrollment; lifecycle is active'
  [[ ! -e "$state/upgrade-pending" && ! -L "$state/upgrade-pending" &&
     ! -e "$state/native-restore-pending" && ! -L "$state/native-restore-pending" &&
     ! -e "$state/config-pending" && ! -L "$state/config-pending" ]] ||
    abort 'pending lifecycle operation'
fi
source_sha=$(git -C "$root" rev-parse HEAD)
cluster_id=$(cat "$state/cluster-id")
[[ "$(cat "$state/installed-source")" = "$source_sha" ]] ||
  abort 'checkout differs from installed source'
[[ "$source_sha" =~ ^[0-9a-f]{40}$ &&
   "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
  abort 'invalid source or cluster receipt'
git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
  abort 'tracked source changes are not allowed'
[[ -f "$root/.env" && ! -L "$root/.env" &&
   "$(stat -c %u "$root/.env")" = "$(id -u)" && "$(stat -c %a "$root/.env")" = 600 ]] ||
  abort 'private canonical ENV unavailable'

# Compare the entire candidate assignment set against the reviewed template
# plus the known fresh-native initializer outputs. This intentionally does not
# enroll customized profiles, rotated selectors, extra keys, interpolation,
# or alternate syntax. Do not print or persist arbitrary values, or hash secrets.
key=REPORT_STORAGE_STATUS_CACHE_SECONDS
valid_value() {
  [[ "$1" =~ ^(0|[1-9][0-9]{0,2})$ ]] && (( $1 <= 300 ))
}
read_profile() {
  local file="$1" line name
  local -n values="$2"
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" != *$'\r'* ]] || abort 'unsupported ENV line ending'
    [[ "$line" =~ ^[[:space:]]*(#.*)?$ ]] && continue
    [[ "$line" =~ ^([A-Z][A-Z0-9_]*)= ]] || abort 'unsupported ENV assignment syntax'
    name="${BASH_REMATCH[1]}"
    [[ ! ${values[$name]+present} ]] || abort 'duplicate ENV assignment'
    values[$name]="${line#*=}"
  done < "$file"
}
declare -A expected=() actual=()
read_profile "$root/.env.example" expected
[[ ${expected[$key]+present} && ! ${expected[APP_ENV]+present} ]] ||
  abort 'reviewed product template must not select a runtime environment'
[[ -f "$state/web-port" && ! -L "$state/web-port" ]] || abort 'missing port receipt'
port=$(cat "$state/web-port")
check_port "$port"
expected[KAORI_DEV_RUNTIME_MODE]=openbao
expected[KAORI_PUBLIC_BASE_URL]="http://localhost:$port"
for prefix in FLASK INTEGRATION RESOLVER DATABASE REDIS; do
  expected[${prefix}_OPENBAO_VERSION]=1
done
read_profile "$root/.env" actual
[[ ${actual[$key]+present} ]] || abort 'supported setting missing'
candidate="${actual[$key]}"
valid_value "$candidate" || abort 'supported setting requires integer 0-300 seconds'
[[ ${#expected[@]} = "${#actual[@]}" ]] || abort 'unsupported ENV additions or removals; separate configuration review required'
for name in "${!expected[@]}"; do
  [[ ${actual[$name]+present} ]] || abort 'required profile assignment missing'
  [[ "$name" = "$key" || "${actual[$name]}" = "${expected[$name]}" ]] ||
    abort 'unsupported ENV change; separate configuration review required'
done
unset actual
# Expected non-secret profile retained in memory for runtime qualification.
override="$root/secrets/devcontainer/compose.host-overrides.yml"
[[ -f "$override" && ! -L "$override" &&
   "$(stat -c %u "$override")" = "$(id -u)" &&
   "$(stat -c %a "$override")" = 600 ]] &&
  cmp -s "$override" <(printf 'services: {}\n') ||
  abort 'custom host override outside the supported default profile'

receipt="$state/config-baseline"
baseline=''
if [[ -e "$receipt" || -L "$receipt" ]]; then
  [[ -f "$receipt" && ! -L "$receipt" &&
     "$(stat -c %u "$receipt")" = "$(id -u)" && "$(stat -c %a "$receipt")" = 600 ]] ||
    abort 'private configuration baseline unavailable'
  IFS=' ' read -r enrolled_sha enrolled_cluster baseline remainder < "$receipt" ||
    abort 'invalid configuration baseline'
  [[ "$enrolled_sha" = "$source_sha" && "$enrolled_cluster" = "$cluster_id" &&
     -z "$remainder" ]] && valid_value "$baseline" &&
    cmp -s "$receipt" <(printf '%s %s %s\n' "$source_sha" "$cluster_id" "$baseline") ||
    abort 'configuration baseline identity or format mismatch; preserve for review'
fi
printf 'Target: %s\nScope: %s (seconds; only this setting)\nCandidate: %s\n' "$project" "$key" "$candidate"
if [[ -n "$baseline" ]]; then
  printf 'Enrolled baseline: %s\n' "$baseline"
else
  printf 'CONFIG_BASELINE=NOT_ENROLLED\n'
fi
if [[ "$operation" = validate ]]; then
  printf 'CONFIG_PROFILE_VALIDATION=PASS; generated default ENV profile only; no changes applied.\n'
  exit 0
fi
if [[ "$operation" = enroll && -n "$baseline" ]]; then
  abort 'baseline already enrolled; never overwrite it to hide drift'
fi

# Internal read-only qualification: compare all generated profile keys and
# explicit runtime overrides without displaying arbitrary container values.
# Compare a fresh application configuration import, not a claim about an
# already running process's internal state. The same exact-source Compose
# model is used for recreation; no secret value is persisted or hashed.
if [[ "$operation" = verify-baseline || "$operation" = verify-candidate || "$operation" = enroll ]]; then
  runtime_expected="$candidate"
  if [[ "$operation" = verify-baseline ]]; then
    [[ -n "$baseline" ]] || abort 'configuration baseline required'
    runtime_expected="$baseline"
  fi
  expected[$key]="$runtime_expected"
  expected[APP_ENV]=development
  expected[REDIS_CONNECTION_SOURCE]=protected-file
  expected[REDIS_MATERIAL_FILE]=/run/kaori/startup/redis-clients.json
  expected[REDIS_URL]=''
  expected[CELERY_BROKER_URL]=''
  expected[CELERY_RESULT_BACKEND]=''
  expected[RATELIMIT_STORAGE_URI]=''
  expected[KAORI_CONFIG_ENV_MODE]=process
  expected[FLASK_SKIP_DOTENV]=1
  expected[POSTGRES_HOST]=db
  expected[POSTGRES_INTERNAL_PORT]=5432
  expected[REPORT_S3_CREDENTIAL_SOURCE]=env
  expected[ARCHIVE_S3_CREDENTIAL_SOURCE]=env
  expected[SECRET_KEY_SOURCE]=protected-file
  expected[FLASK_SIGNING_KEY_FILE]=/run/kaori/startup/flask-signing.json
  expected[INTEGRATION_CREDENTIAL_KEY_SOURCE]=protected-file
  expected[INTEGRATION_KEYRING_FILE]=/run/kaori/startup/integration-keyring.json
  expected[RESOLVER_TOKEN_SIGNING_KEY_SOURCE]=protected-file
  expected[RESOLVER_SIGNING_KEY_FILE]=/run/kaori/startup/resolver-signing.json
  expected[DATABASE_URL_SOURCE]=protected-file
  expected[DATABASE_MATERIAL_FILE]=/run/kaori/startup/postgresql-runtime.json
  for empty in DATABASE_URL SECRET_KEY INTEGRATION_CREDENTIAL_KEY INTEGRATION_CREDENTIAL_PREVIOUS_KEYS RESOLVER_TOKEN_SIGNING_KEY ADMIN_PASSWORD REPORT_S3_ACCESS_KEY_ID REPORT_S3_SECRET_ACCESS_KEY ARCHIVE_S3_ACCESS_KEY_ID ARCHIVE_S3_SECRET_ACCESS_KEY KAORI_LDAP_BIND_PASSWORD KAORI_GOOGLE_CLIENT_SECRET KAORI_GITHUB_CLIENT_SECRET; do
    expected[$empty]=''
  done
fi

# Inspect one typed variable from each running, exact-label consumer.
# The result is container ENV, not proof of the loaded app configuration.
# No resolved Compose model, raw ENV dump, or container mutation.
services=(workspace inventory-worker registry-security-worker maintenance-worker runtime-worker validation-worker analytics-worker reports-worker forecasting-worker resolver-execution-worker resolver-maintenance-worker beat)
changed=0
for service in "${services[@]}"; do
  container=$(docker_local ps -q --filter "label=com.docker.compose.project=$project" \
    --filter "label=com.docker.compose.service=$service" 2>/dev/null) ||
    abort 'container discovery unavailable'
  [[ "$container" =~ ^[0-9a-f]{12,64}$ ]] || abort "expected one running consumer: $service"
  active=$(docker_local exec "$container" printenv "$key" 2>/dev/null) ||
    abort "supported setting unavailable in consumer: $service"
  valid_value "$active" || abort "consumer setting is not a supported integer: $service"
  if [[ "$operation" = verify-baseline || "$operation" = verify-candidate || "$operation" = enroll ]]; then
    [[ "$active" = "$runtime_expected" ]] || abort "selected runtime value differs: $service"
    # These are the reviewed service-specific overrides of template keys.
    if [[ "$service" = workspace ]]; then
      expected[WAIT_FOR_DB]=false
      expected[WAIT_FOR_SCHEMA]=false
      expected[KAORI_DEV_SESSION_NAMESPACE]="$project"
    else
      unset 'expected[KAORI_DEV_SESSION_NAMESPACE]'
      expected[WAIT_FOR_DB]=true
      expected[WAIT_FOR_SCHEMA]=true
    fi
    # #6407: only the workspace and two observation workers receive native
    # OpenBao HTTPS trust. Keep every other consumer explicitly fenced.
    if [[ "$service" = workspace || "$service" = runtime-worker || "$service" = validation-worker ]]; then
      expected[KAORI_INTERNAL_SECRET_STORE_PROVIDER]=openbao
      expected[KAORI_INTERNAL_SECRET_STORE_ENDPOINT]=https://secret-store:8200
      expected[INTEGRATION_OPENBAO_ALLOWED_ORIGINS]=https://secret-store:8200
      expected[INTEGRATION_OPENBAO_CA_BUNDLE]=/run/kaori/openbao-ca.crt
    else
      expected[KAORI_INTERNAL_SECRET_STORE_PROVIDER]=''
      expected[KAORI_INTERNAL_SECRET_STORE_ENDPOINT]=''
      # The default generated ENV and ordinary worker overlays omit these
      # two keys entirely. Require absence rather than inventing empty values.
      unset 'expected[INTEGRATION_OPENBAO_ALLOWED_ORIGINS]'
      unset 'expected[INTEGRATION_OPENBAO_CA_BUNDLE]'
    fi
    # Compare exact individual values inside the container. Only reviewed
    # non-secret expected values cross the argument boundary; actual values,
    # including unexpected retired credentials, are never returned to host.
    pairs=()
    for name in "${!expected[@]}"; do
      pairs+=("$name" "${expected[$name]}")
    done
    docker_local exec "$container" python -c '
import os
import sys
service = sys.argv[1]
pairs = sys.argv[2:]
if len(pairs) % 2 or any(os.environ.get(k) != v for k, v in zip(pairs[::2], pairs[1::2])):
    raise SystemExit(1)
if service not in ("workspace", "runtime-worker", "validation-worker") and any(
    key in os.environ for key in ("INTEGRATION_OPENBAO_ALLOWED_ORIGINS", "INTEGRATION_OPENBAO_CA_BUNDLE")
):
    raise SystemExit(1)
' "$service" "${pairs[@]}" >/dev/null 2>&1 || abort "runtime profile drift: $service"
    effective=$(docker_local exec -u vscode "$container" python -c '
from app.config import DevelopmentConfig
print(DevelopmentConfig.REPORT_STORAGE_STATUS_CACHE_SECONDS)
' 2>/dev/null) || abort "configuration import failed: $service"
    [[ "$effective" = "$runtime_expected" ]] || abort "effective configuration import mismatch: $service"
  fi
  if [[ "$active" != "$candidate" ]]; then
    changed=$((changed+1))
    printf '%s: %s -> %s (different)\n' "$service" "$active" "$candidate"
  elif [[ "$operation" = show ]]; then
    printf '%s: %s (matches)\n' "$service" "$active"
  fi
done
if [[ "$operation" = verify-baseline || "$operation" = verify-candidate || "$operation" = enroll ]]; then
  printf 'CONFIG_RUNTIME_PROFILE=PASS 12/12; container ENV and fresh configuration import verified.\n'
fi
printf 'CONFIG_CONTAINER_ENV_DIFF=%s/%s consumers; not an application admission.\n' "$changed" "${#services[@]}"
if [[ "$operation" = enroll ]]; then
  [[ "$changed" = 0 ]] || abort 'candidate differs from running consumers; cannot enroll drift'
  printf 'Only the selected non-secret value will be recorded. Reviewed profile keys verified; arbitrary image ENV is outside scope.\n'
  read -r -p "Confirm default profile baseline [type $project]: " answer
  [[ "$answer" = "$project" ]] || abort 'operator confirmation did not match target'
  # Never replace an existing receipt. Link a private complete temporary
  # record atomically, then remove the temporary name.
  temporary=$(mktemp "$state/config-baseline.XXXXXXXX")
  trap 'rm -f -- "$temporary"' EXIT
  printf '%s %s %s\n' "$source_sha" "$cluster_id" "$candidate" > "$temporary"
  ln -- "$temporary" "$receipt" || abort 'configuration baseline already exists'
  printf 'CONFIG_BASELINE=ENROLLED; selected value only; no runtime mutation.\n'
fi
