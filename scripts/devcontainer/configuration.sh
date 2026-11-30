#!/usr/bin/env bash
# Bounded read-only native Development configuration inspection (#5643).
set +x
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"

usage() {
  printf '%s\n' 'Usage: ./kaori config show|validate|diff --project PROJECT' \
    'Read-only candidate: REPORT_STORAGE_STATUS_CACHE_SECONDS (0-300 seconds).' \
    'No configuration is applied. Other settings are outside this validation scope.'
}
[[ $# -gt 0 ]] || { usage; abort 'select a configuration operation'; }
if [[ "$1" = help || "$1" = --help ]]; then
  [[ $# = 1 ]] || abort 'help takes no additional arguments'
  usage
  exit 0
fi
operation="$1"
case "$operation" in show|validate|diff) ;; apply) abort 'configuration apply is not yet admitted';; *) abort 'unknown configuration operation';; esac
[[ $# = 3 && "$2" = --project ]] || abort 'configuration requires explicit --project'
fresh_context "$3"
[[ -d "$state" && ! -L "$state" &&
   -f "$state/checkout" && ! -L "$state/checkout" && "$(cat "$state/checkout")" = "$root" &&
   -f "$state/install-mode" && ! -L "$state/install-mode" && "$(cat "$state/install-mode")" = native &&
   -f "$state/installed-source" && ! -L "$state/installed-source" &&
   -f "$state/cluster-id" && ! -L "$state/cluster-id" &&
   ! -e "$state/upgrade-pending" && ! -L "$state/upgrade-pending" &&
   ! -e "$state/native-restore-pending" && ! -L "$state/native-restore-pending" ]] ||
  abort 'completed native target without pending lifecycle operations required'
[[ "$(cat "$state/installed-source")" = "$(git -C "$root" rev-parse HEAD)" ]] ||
  abort 'checkout differs from installed source'
git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
  abort 'tracked source changes are not allowed'
[[ -f "$root/.env" && ! -L "$root/.env" &&
   "$(stat -c %u "$root/.env")" = "$(id -u)" && "$(stat -c %a "$root/.env")" = 600 ]] ||
  abort 'private canonical ENV unavailable'

# Only one typed non-secret key is read/displayed. Never source ENV or print
# arbitrary assignments. Canonical decimal syntax avoids interpolation and
# matches the existing application configuration bounds.
key=REPORT_STORAGE_STATUS_CACHE_SECONDS
valid_value() {
  [[ "$1" =~ ^(0|[1-9][0-9]{0,2})$ ]] && (( $1 <= 300 ))
}
candidate=''
count=0
while IFS= read -r line || [[ -n "$line" ]]; do
  if [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?REPORT_STORAGE_STATUS_CACHE_SECONDS[[:space:]]*([=:]|$) ]]; then
    count=$((count+1))
    [[ "$line" = "$key="* ]] || abort 'supported setting requires canonical KEY=VALUE syntax'
    candidate="${line#*=}"
    valid_value "$candidate" || abort 'supported setting requires integer 0-300 seconds'
  fi
done < "$root/.env"
[[ "$count" = 1 ]] || abort 'supported setting must appear exactly once'
printf 'Target: %s\nScope: %s (seconds; only this setting)\nCandidate: %s\n' "$project" "$key" "$candidate"
if [[ "$operation" = validate ]]; then
  printf 'CONFIG_SETTING_VALIDATION=PASS; other configuration not validated; no changes applied.\n'
  exit 0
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
  if [[ "$active" != "$candidate" ]]; then
    changed=$((changed+1))
    printf '%s: %s -> %s (different)\n' "$service" "$active" "$candidate"
  elif [[ "$operation" = show ]]; then
    printf '%s: %s (matches)\n' "$service" "$active"
  fi
done
printf 'CONFIG_CONTAINER_ENV_DIFF=%s/%s consumers; read-only, not an application admission.\n' "$changed" "${#services[@]}"
