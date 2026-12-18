#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"
[[ $# -ge 2 ]] || abort 'usage: fresh-compose.sh PROJECT COMPOSE_ARGUMENTS...'
fresh_context "$1"
shift
require_native_target
require_native_db_credentials
# The runtime asset cache belongs only to this target, outside the checkout.
# Refuse symlinks; Docker must not silently create root-owned bind sources.
for directory in "$state/frontend" "$state/frontend/vendor" "$state/frontend/fonts"; do
  [[ ! -L "$directory" ]] || abort 'frontend runtime directory must not be a symlink'
  mkdir -p -m 0700 "$directory"
  [[ -d "$directory" && "$(stat -c %u "$directory")" = "$(id -u)" ]] ||
    abort 'frontend runtime directory must belong to the target operator'
done
port=$(cat "$state/web-port")
[[ -f "$root/.env" && ! -L "$root/.env" ]] || abort 'canonical local ENV missing'
# Internal portable editor projection is sanitized inside the operator.
# Never inherit the internal projection flag from the caller.
unset KAORI_PORTABLE_EDITOR
if [[ "$1" = editor-config ]]; then
  [[ $# = 1 && -n "${KAORI_PORTABLE_PROJECT:-}" ]] || abort 'portable editor projection requires operator'
  export KAORI_PORTABLE_EDITOR=1
  set -- config --no-env-resolution --format json
fi
# Reject Compose global flags that could escape the reviewed target.
case "$1" in
  ps|exec|logs|config|up|stop|restart|run|start) ;;
  automation-build)
    [[ $# = 1 && -n "${KAORI_PORTABLE_PROJECT:-}" ]] ||
      abort 'portable automation build requires the bound operator'
    set -- build automation-worker
    ;;
  editor-build)
    [[ $# = 1 && -n "${KAORI_PORTABLE_PROJECT:-}" ]] ||
      abort 'portable editor build requires the bound operator'
    set -- build workspace inventory-worker registry-security-worker maintenance-worker runtime-worker \
      validation-worker analytics-worker reports-worker forecasting-worker resolver-execution-worker \
      resolver-maintenance-worker beat automation-worker
    ;;
  build)
    [[ $# = 1 && -n "${KAORI_PORTABLE_PROJECT:-}" ]] ||
      abort 'portable image prebuild accepts no additional arguments'
    ;;
  *) abort 'use a target-scoped command; no global flags or destructive teardown' ;;
esac
if [[ "$1" = config && "${KAORI_PORTABLE_EDITOR:-}" != 1 && ( $# -ne 2 || "$2" != --quiet ) ]]; then
  abort 'config is allowed only with --quiet; resolved ENV contains credentials'
fi
# Global target flags are excluded by the command allowlist. Only inspect
# Compose-level mutation flags here; psql -v/-f and other exec arguments
# belong to the container command, not the host Compose CLI.
if [[ "$1" = up || "$1" = run ]]; then
  for argument in "$@"; do
    case "$argument" in
      --remove-orphans|--renew-anon-volumes)
        abort 'destructive Compose option refused' ;;
    esac
  done
fi

profile=()
if [[ "$1" = ps || "$1" = logs || "$1" = exec || "$1" = build ]]; then
  profile=(--profile operator-bootstrap)
elif [[ "$1" = stop || "$1" = restart || "$1" = start ]]; then
  for argument in "$@"; do
    if [[ "$argument" = secret-store || "$argument" = native-registration-proxy || "$argument" = native-checkpoint-proxy ]]; then
      profile=(--profile operator-bootstrap)
      break
    fi
  done
fi

# Keep this consumer opt-in even when inspecting or building the normal fleet.
if [[ "$1" = ps || "$1" = logs || "$1" = stop || "$1" = restart || "$1" = start || "$1" = exec ]]; then
  for argument in "$@"; do
    if [[ "$argument" = automation-worker ]]; then
      profile=(--profile local-automation)
      break
    fi
  done
fi

KAORI_FRESH_NATIVE_DIR="$state/startup" \
KAORI_FRESH_PROJECT="$project" \
KAORI_FRESH_WEB_PORT="$port" \
KAORI_FRESH_DB_ENV_FILE="$state/postgres-secret-store.env" \
KAORI_FRESH_PG_TLS_DIR="$state/pg-tls" \
KAORI_FRESH_PUBLIC_CA_FILE="$state/public-ca.crt" \
KAORI_FRESH_FRONTEND_DIR="$state/frontend" \
KAORI_SECRET_STORE_IMAGE="$image" \
KAORI_SECRET_STORE_ENV_FILE="$state/secret-store.env" \
KAORI_SECRET_STORE_CONFIG_DIR="$state/config" \
KAORI_SECRET_STORE_AUDIT_DIR="$state/audit" \
docker_local compose --project-directory "$root" --env-file "$root/.env" \
  --project-name "$project" \
  -f "$root/compose.yml" \
  -f "$root/.devcontainer/compose.devcontainer.yml" \
  -f "$root/secrets/devcontainer/compose.host-overrides.yml" \
  -f "$root/.devcontainer/compose.secret-store.yml" \
  -f "$root/.devcontainer/compose.fresh-openbao.yml" \
  -f "$root/.devcontainer/compose.fresh-native.yml" \
  "${profile[@]}" "$@"
