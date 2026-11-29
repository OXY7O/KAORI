#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"
[[ $# -ge 2 ]] || abort 'usage: fresh-compose.sh PROJECT COMPOSE_ARGUMENTS...'
fresh_context "$1"
shift
[[ -d "$state" && ! -L "$state" && -f "$state/checkout" && -f "$state/web-port" ]] ||
  abort 'fresh target state not found'
[[ "$(cat "$state/checkout")" = "$root" ]] || abort 'target belongs to another checkout'
port=$(cat "$state/web-port")
check_port "$port"
[[ -f "$root/.env" && ! -L "$root/.env" ]] || abort 'canonical local ENV missing'
# Reject Compose global flags that could escape the reviewed target.
case "$1" in
  ps|exec|logs|config|up|stop|restart|run|start) ;;
  *) abort 'use a target-scoped command; no global flags or destructive teardown' ;;
esac
if [[ "$1" = config && ( $# -ne 2 || "$2" != --quiet ) ]]; then
  abort 'config is allowed only with --quiet; resolved ENV contains credentials'
fi
# This operator wrapper is not a security sandbox, but disallow accidental
# project/compose replacement and orphan/volume deletion flags.
for argument in "$@"; do
  case "$argument" in
    --project-name*|-p|--project-directory*|--file*|-f|--env-file*|--remove-orphans|--volumes|-v|--renew-anon-volumes)
      abort 'target override or destructive Compose option refused' ;;
  esac
done

KAORI_FRESH_PROJECT="$project" \
KAORI_FRESH_WEB_PORT="$port" \
KAORI_FRESH_DB_ENV_FILE="$state/postgres-secret-store.env" \
KAORI_FRESH_PG_TLS_DIR="$state/pg-tls" \
KAORI_FRESH_PUBLIC_CA_FILE="$state/public-ca.crt" \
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
  "$@"
