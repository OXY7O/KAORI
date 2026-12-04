#!/usr/bin/env bash
# Shared local fresh-target context (#5574); not a production installer.
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
image='docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9'

abort() {
  printf 'KAORI fresh install: ABORT: %s\n' "$*" >&2
  exit 1
}

fresh_context() {
  project="$1"
  [[ "$project" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ ]] ||
    abort 'select a unique kaori-dev-fresh-* project'
  [[ "$root" != /mnt/[a-zA-Z]/* ]] ||
    abort 'use a separate checkout on the Linux filesystem, not a Windows drive'
  state="$HOME/.kaori-dev/fresh/$project"
}

check_port() {
  [[ "$1" =~ ^[0-9]{4,5}$ && "$1" != 0* ]] ||
    abort 'supply an alternate loopback port (1024-65535, not 5000)'
  (( $1 >= 1024 && $1 <= 65535 && $1 != 5000 )) ||
    abort 'supply an alternate loopback port (1024-65535, not 5000)'
}

# Common read-only target identity guard. A receipt proves local target binding,
# not runtime readiness; callers still own source, cluster and lifecycle checks.
require_native_target() {
  local receipt mode
  [[ -d "$state" && ! -L "$state" &&
     "$(stat -c %u:%a "$state")" = "$(id -u):700" ]] ||
    abort 'private native target state unavailable'
  for receipt in checkout install-mode web-port; do
    [[ -f "$state/$receipt" && ! -L "$state/$receipt" &&
       "$(stat -c %u:%a:%h "$state/$receipt")" = "$(id -u):600:1" ]] ||
      abort "invalid native target receipt: $receipt"
  done
  [[ "$(cat "$state/checkout")" = "$root" ]] ||
    abort 'target belongs to another checkout'
  mode=$(cat "$state/install-mode")
  [[ "$mode" = native || "$mode" = native-recovery ]] ||
    abort 'legacy ENV Compose target retired; native target required'
  check_port "$(cat "$state/web-port")"
}

# Never inherit current project/database/runtime selectors from another
# checkout. Preserve only Docker connectivity and host execution context.
docker_local() {
  local -a vars=("PATH=$PATH" "HOME=$HOME")
  local key
  for key in DOCKER_HOST DOCKER_CONTEXT DOCKER_CONFIG DOCKER_TLS_VERIFY \
    DOCKER_CERT_PATH XDG_RUNTIME_DIR SSH_AUTH_SOCK WSL_INTEROP WSL_DISTRO_NAME TERM \
    KAORI_FRESH_PROJECT KAORI_FRESH_WEB_PORT KAORI_FRESH_DB_ENV_FILE \
    KAORI_FRESH_PG_TLS_DIR KAORI_FRESH_PUBLIC_CA_FILE KAORI_FRESH_FRONTEND_DIR KAORI_FRESH_NATIVE_DIR KAORI_SECRET_STORE_IMAGE \
    KAORI_SECRET_STORE_ENV_FILE KAORI_SECRET_STORE_CONFIG_DIR KAORI_SECRET_STORE_AUDIT_DIR
  do
    if [[ -v "$key" ]]; then vars+=("$key=${!key}"); fi
  done
  env -i "${vars[@]}" docker "$@"
}


prepare_frontend() {
  # The existing workspace initialization owns the shared dependency volume.
  # Wait for its ownership handoff before running the non-root builder.
  local ready=false
  for _ in {1..30}; do
    if "${compose[@]}" exec -T -u vscode workspace test -w /workspace/kaori/node_modules; then
      ready=true
      break
    fi
    sleep 2
  done
  [[ "$ready" = true ]] || abort 'frontend dependency volume is not writable by vscode'
  "${compose[@]}" run --rm --no-deps frontend-assets
  # Verify from the serving runtime, not merely the builder.
  "${compose[@]}" exec -T -u vscode workspace test -s /workspace/kaori/app/static/css/output.css
  "${compose[@]}" exec -T -u vscode workspace test -s /workspace/kaori/app/static/vendor/manifest.json
  git -C "$root" diff --quiet -- app/static/css app/static/vendor app/static/fonts ||
    abort 'frontend preparation changed tracked source; inspect rather than reset'
  echo 'FRONTEND_ASSETS=PASS'
}

# Observe actual worker replies and scheduler container state without activation.
verify_workers() {
  local running_beat
  bash "$root/scripts/devcontainer/fresh-compose.sh" "$project" exec -T -u vscode workspace python -c '
import time
from celery_worker import celery_app
for attempt in range(12):
    replies = celery_app.control.ping(timeout=5)
    if len(replies) == 10 and all(
        len(reply) == 1 and next(iter(reply.values())).get("ok") == "pong"
        for reply in replies
    ) and len({next(iter(reply)) for reply in replies}) == 10:
        print("WORKER_ADMISSION=PASS 10/10")
        break
    time.sleep(3)
else:
    raise SystemExit("WORKER_ADMISSION=FAIL; inspect worker health")
'
  running_beat=$(bash "$root/scripts/devcontainer/fresh-compose.sh" "$project" ps --status running --services beat)
  [[ "$running_beat" = beat ]] || abort 'Beat container is not running'
  printf 'BEAT_CONTAINER=PASS\n'
}
