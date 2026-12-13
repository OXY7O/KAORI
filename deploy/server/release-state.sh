#!/usr/bin/env bash

KAORI_STATE_DIR="${KAORI_STATE_DIR:-/var/lib/kaori/deploy-state}"
KAORI_ACTIVE_RELEASE_ENV_FILE="${KAORI_ACTIVE_RELEASE_ENV_FILE:-/var/lib/kaori/deploy-state/release.env}"

# Runtime target identity comes from operator-selected Environment configuration.
# No slot-count mode. A custom project must own all persistent data and receipts.
kaori_validate_target_config() {
  local expected_secret_mode="${1:-env}"
  local selected_secret_mode="${KAORI_SERVER_SECRET_MODE:-env}"
  # External host preparation is admitted for operator evidence only until
  # the external lifecycle and recovery paths are integrated under #5966.
  if [[ "${KAORI_POSTGRES_DEPLOYMENT_PROFILE:-bundled}" != bundled ]]; then
    printf 'External PostgreSQL lifecycle is not yet admitted; preserve prepared target\n' >&2
    return 1
  fi
  if [[ "$expected_secret_mode" != env && "$expected_secret_mode" != native-candidate ]] ||
     [[ "$selected_secret_mode" != "$expected_secret_mode" ]]; then
    printf 'Server secret mode mismatch; native candidate requires its explicit preflight and independent lifecycle admission\n' >&2
    return 1
  fi
  if [[ "$selected_secret_mode" = native-candidate && "${KAORI_COMPOSE_PROJECT:-kaori-production}" = kaori-production ]]; then
    printf 'Native candidate is restricted to a distinct qualification target\n' >&2
    return 1
  fi
  KAORI_COMPOSE_PROJECT="${KAORI_COMPOSE_PROJECT:-kaori-production}"
  KAORI_NETWORK_NAME="${KAORI_NETWORK_NAME:-kaori-production}"
  KAORI_INSTANCE_VOLUME="${KAORI_INSTANCE_VOLUME:-kaori-production-instance}"
  KAORI_POSTGRES_VOLUME="${KAORI_POSTGRES_VOLUME:-kaori-vps-postgres-data}"
  KAORI_REDIS_VOLUME="${KAORI_REDIS_VOLUME:-kaori-vps-redis-data}"
  KAORI_STATE_DIR="${KAORI_STATE_DIR:-/var/lib/kaori/deploy-state}"
  KAORI_BACKUP_DIR="${KAORI_BACKUP_DIR:-/var/lib/kaori/backups}"
  KAORI_ACTIVE_RELEASE_ENV_FILE="${KAORI_ACTIVE_RELEASE_ENV_FILE:-/var/lib/kaori/deploy-state/release.env}"
  KAORI_TRUST_DIR="${KAORI_TRUST_DIR:-/etc/kaori/trust}"
  KAORI_DEPLOY_ROOT="${KAORI_DEPLOY_ROOT:-/opt/kaori}"

  if [[ "$KAORI_COMPOSE_PROJECT" == "kaori-production" ]]; then
    [[ "$KAORI_NETWORK_NAME" == "kaori-production" &&
       "$KAORI_INSTANCE_VOLUME" == "kaori-production-instance" &&
       "$KAORI_POSTGRES_VOLUME" == "kaori-vps-postgres-data" &&
       "$KAORI_REDIS_VOLUME" == "kaori-vps-redis-data" &&
       "$KAORI_STATE_DIR" == "/var/lib/kaori/deploy-state" &&
       "$KAORI_BACKUP_DIR" == "/var/lib/kaori/backups" &&
       "$KAORI_ACTIVE_RELEASE_ENV_FILE" == "/var/lib/kaori/deploy-state/release.env" &&
       "$KAORI_TRUST_DIR" == "/etc/kaori/trust" ]] || {
      printf 'Invalid canonical project/resource/receipt target binding\n' >&2
      return 1
    }
  else
    [[ "$KAORI_COMPOSE_PROJECT" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ ]] || {
      printf 'Unsupported Application Compose project namespace\n' >&2
      return 1
    }
    local project="$KAORI_COMPOSE_PROJECT"
    local state_root="/var/lib/kaori/targets/$project"
    local config_root="/etc/kaori/targets/$project"
    [[ "$KAORI_NETWORK_NAME" == "$project" &&
       "$KAORI_INSTANCE_VOLUME" == "$project-instance" &&
       "$KAORI_POSTGRES_VOLUME" == "$project-postgres-data" &&
       "$KAORI_REDIS_VOLUME" == "$project-redis-data" &&
       "$KAORI_STATE_DIR" == "$state_root/deploy-state" &&
       "$KAORI_BACKUP_DIR" == "$state_root/backups" &&
       "$KAORI_ACTIVE_RELEASE_ENV_FILE" == "$state_root/deploy-state/release.env" &&
       "${KAORI_DEPLOY_ENV_FILE:-}" == "$config_root/deploy.env" &&
       "${KAORI_APP_ENV_FILE:-}" == "$config_root/app.env" &&
       "${KAORI_SECRETS_ENV_FILE:-}" == "$config_root/secrets.env" &&
       "${KAORI_POSTGRES_ADMIN_ENV_FILE:-}" == "$config_root/postgres-admin.env" &&
       "${KAORI_POSTGRES_MIGRATION_ENV_FILE:-}" == "$config_root/postgres-migrate.env" &&
       "$KAORI_TRUST_DIR" == "$config_root/trust" &&
       "$KAORI_DEPLOY_ROOT" == "/opt/kaori/targets/$project" ]] || {
      printf 'Invalid distinct Application target: project, config, volumes or rollback state overlap\n' >&2
      return 1
    }
  fi

  [[ -z "${COMPOSE_PROJECT_NAME:-}" || "$COMPOSE_PROJECT_NAME" == "$KAORI_COMPOSE_PROJECT" ]] || {
    printf 'COMPOSE_PROJECT_NAME conflicts with configured runtime project\n' >&2
    return 1
  }
  COMPOSE_PROJECT_NAME="$KAORI_COMPOSE_PROJECT"
  export KAORI_COMPOSE_PROJECT KAORI_NETWORK_NAME KAORI_INSTANCE_VOLUME
  export KAORI_POSTGRES_VOLUME KAORI_REDIS_VOLUME KAORI_STATE_DIR KAORI_BACKUP_DIR
  export KAORI_ACTIVE_RELEASE_ENV_FILE KAORI_TRUST_DIR KAORI_DEPLOY_ROOT
  export COMPOSE_PROJECT_NAME
}

# Explicit, pre-initialization-only authority. Never called by the normal
# bundled release/recovery validator, which continues to refuse External.
kaori_validate_external_target_config() {
  local project="${KAORI_COMPOSE_PROJECT:-}"
  [[ "${KAORI_POSTGRES_DEPLOYMENT_PROFILE:-}" = external &&
     "${KAORI_SERVER_SECRET_MODE:-}" = native-candidate &&
     "$project" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     ${#project} -le 48 ]] || return 1
  local cfg="/etc/kaori/targets/$project" state="/var/lib/kaori/targets/$project"
  [[ "${KAORI_DEPLOY_ENV_FILE:-}" = "$cfg/deploy.env" &&
     "${KAORI_APP_ENV_FILE:-}" = "$cfg/app.env" &&
     "${KAORI_SECRETS_ENV_FILE:-}" = "$cfg/secrets.env" &&
     "${KAORI_NETWORK_NAME:-}" = "$project" &&
     "${KAORI_INSTANCE_VOLUME:-}" = "$project-instance" &&
     "${KAORI_REDIS_VOLUME:-}" = "$project-redis-data" &&
     "${KAORI_STATE_DIR:-}" = "$state/deploy-state" &&
     "${KAORI_BACKUP_DIR:-}" = "$state/backups" &&
     "${KAORI_ACTIVE_RELEASE_ENV_FILE:-}" = "$state/deploy-state/release.env" &&
     "${KAORI_TRUST_DIR:-}" = "$cfg/trust" &&
     "${KAORI_DEPLOY_ROOT:-}" = "/opt/kaori/targets/$project" &&
     "${KAORI_BUNDLED_FRESH_BOOTSTRAP:-}" = false &&
     "${KAORI_BUNDLED_SCHEMA_CUTOVER:-}" = false &&
     -z "${KAORI_POSTGRES_VOLUME:-}${KAORI_POSTGRES_IMAGE:-}${POSTGRES_USER:-}${POSTGRES_DB:-}${KAORI_POSTGRES_ADMIN_ENV_FILE:-}${KAORI_POSTGRES_MIGRATION_ENV_FILE:-}${KAORI_NATIVE_DB_INPUT_FILE:-}${KAORI_NATIVE_POSTGRES_TLS_DIR:-}" &&
     ( -z "${COMPOSE_PROJECT_NAME:-}" || "$COMPOSE_PROJECT_NAME" = "$project" ) ]] || return 1
  export COMPOSE_PROJECT_NAME="$project"
}

validate_release_identity() {
  [[ "${KAORI_IMAGE:-}" =~ @sha256:[0-9a-f]{64}$ ]] || return 1
  [[ "${APP_VERSION:-}" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] || return 1
  [[ "${APP_BUILD_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || return 1
  [[ -n "${APP_BUILD_DATE:-}" ]] || return 1
}

load_release_env_file() {
  local release_file="$1"
  local key value
  [[ -r "$release_file" && -f "$release_file" && ! -L "$release_file" ]] || return 1

  KAORI_IMAGE=''
  APP_VERSION=''
  APP_BUILD_SHA=''
  APP_BUILD_DATE=''
  while IFS='=' read -r key value; do
    case "$key" in
      KAORI_IMAGE) KAORI_IMAGE="$value" ;;
      APP_VERSION) APP_VERSION="$value" ;;
      APP_BUILD_SHA) APP_BUILD_SHA="$value" ;;
      APP_BUILD_DATE) APP_BUILD_DATE="$value" ;;
    esac
  done < "$release_file"

  validate_release_identity || return 1
  export KAORI_IMAGE APP_VERSION APP_BUILD_SHA APP_BUILD_DATE
}

load_current_release_identity() {
  if validate_release_identity; then
    export KAORI_IMAGE APP_VERSION APP_BUILD_SHA APP_BUILD_DATE
    return 0
  fi

  if load_release_env_file "$KAORI_ACTIVE_RELEASE_ENV_FILE"; then
    return 0
  fi

  local image_file="$KAORI_STATE_DIR/current-image"
  local version_file="$KAORI_STATE_DIR/current-version"
  local source_file="$KAORI_STATE_DIR/source-sha"
  local build_date_file="$KAORI_STATE_DIR/current-build-date"
  local release_version

  [[ -r "$image_file" && -r "$version_file" && -r "$source_file" && -r "$build_date_file" ]] || return 1
  KAORI_IMAGE="$(tr -d '\r\n' < "$image_file")"
  release_version="$(tr -d '\r\n' < "$version_file")"
  APP_VERSION="${release_version#v}"
  APP_BUILD_SHA="$(tr -d '\r\n' < "$source_file")"
  APP_BUILD_DATE="$(tr -d '\r\n' < "$build_date_file")"

  [[ "$release_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] || return 1
  validate_release_identity || return 1
  export KAORI_IMAGE APP_VERSION APP_BUILD_SHA APP_BUILD_DATE
}

# Render only the proposed same-digest stable runtime receipt. The caller must
# independently verify the accepted RC artifact and hold the lifecycle lock
# before any later activation. This function neither authorizes nor commits it.
render_native_stable_release_receipt() (
  [[ $# -eq 6 ]] || return 1
  local receipt="$1" image="$2" source_sha="$3" rc_tag="$4" stable_version="$5" build_date="$6"
  [[ "$image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
     "$source_sha" =~ ^[0-9a-f]{40}$ &&
     "$stable_version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ &&
     "$rc_tag" =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-rc\.(0|[1-9][0-9]*)$ &&
     "$rc_tag" = "v$stable_version"-rc.* &&
     "$build_date" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$ ]] || return 1
  [[ -f "$receipt" && ! -L "$receipt" && -r "$receipt" ]] || return 1
  # Exact canonical native receipt: reject duplicates, extra assignments,
  # missing fields and metadata drift, without sourcing receipt contents.
  cmp -s -- "$receipt" <(printf 'KAORI_IMAGE=%s\nAPP_VERSION=%s\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\n' \
    "$image" "${rc_tag#v}" "$source_sha" "$build_date") || return 1
  printf 'KAORI_IMAGE=%s\nAPP_VERSION=%s\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\n' \
    "$image" "$stable_version" "$source_sha" "$build_date"
)
