#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
fail() {
  printf 'KAORI server rollback failed: %s\n' "$*" >&2
  exit 1
}

# Rollback resolves the same configured target as deployment and verification.
KAORI_DEPLOY_ENV_FILE="${KAORI_DEPLOY_ENV_FILE:-/etc/kaori/deploy.env}"
[[ -f "$KAORI_DEPLOY_ENV_FILE" && ! -L "$KAORI_DEPLOY_ENV_FILE" && -r "$KAORI_DEPLOY_ENV_FILE" ]] ||
  fail "deployment environment is missing or unsafe: $KAORI_DEPLOY_ENV_FILE"
set -a
# shellcheck source=/dev/null
source "$KAORI_DEPLOY_ENV_FILE"
set +a
KAORI_APP_ENV_FILE="${KAORI_APP_ENV_FILE:-/etc/kaori/app.env}"
KAORI_SECRETS_ENV_FILE="${KAORI_SECRETS_ENV_FILE:-/etc/kaori/secrets.env}"
KAORI_POSTGRES_ADMIN_ENV_FILE="${KAORI_POSTGRES_ADMIN_ENV_FILE:-/etc/kaori/postgres-admin.env}"
KAORI_POSTGRES_MIGRATION_ENV_FILE="${KAORI_POSTGRES_MIGRATION_ENV_FILE:-/etc/kaori/postgres-migrate.env}"
# shellcheck source=deploy/server/release-state.sh
source "$SCRIPT_DIR/release-state.sh"
kaori_validate_target_config || fail 'configured rollback target identity is unsafe'
export KAORI_DEPLOY_ENV_FILE KAORI_APP_ENV_FILE KAORI_SECRETS_ENV_FILE
export KAORI_POSTGRES_ADMIN_ENV_FILE KAORI_POSTGRES_MIGRATION_ENV_FILE

previous_image_file="$KAORI_STATE_DIR/previous-image"
previous_source_file="$KAORI_STATE_DIR/previous-source-sha"
previous_version_file="$KAORI_STATE_DIR/previous-version"
previous_backup_file="$KAORI_STATE_DIR/previous-backup"

[[ $# -eq 1 && "$1" == '--restore-backup' ]] || \
  fail 'refusing image-only rollback; usage: rollback.sh --restore-backup'
[[ -r "$previous_image_file" ]] || fail "previous image record is missing: $previous_image_file"
[[ -r "$previous_source_file" ]] || fail "previous source record is missing: $previous_source_file"
[[ -r "$previous_version_file" ]] || fail "previous version record is missing: $previous_version_file"
[[ -r "$previous_backup_file" ]] || fail "previous backup record is missing: $previous_backup_file"

previous_image_ref="$(tr -d '\r\n' < "$previous_image_file")"
previous_source_sha="$(tr -d '\r\n' < "$previous_source_file")"
previous_version="$(tr -d '\r\n' < "$previous_version_file")"
backup_file="$(tr -d '\r\n' < "$previous_backup_file")"
[[ "$previous_image_ref" =~ @sha256:[0-9a-f]{64}$ ]] || fail 'recorded previous image is not immutable'
[[ "$previous_source_sha" =~ ^[0-9a-f]{40}$ ]] || fail 'recorded previous source SHA is invalid'
[[ "$previous_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] || fail 'recorded previous release version is invalid'
[[ -n "$backup_file" && -f "$backup_file" ]] || fail 'recorded rollback backup does not exist'

# Resolve the previous artifact's registry, not the currently configured publisher.
# Consume the existing deploy.sh stdin contract before database mutation. Credentials
# must be scoped to the previous registry; never forward a GHCR publisher token.
[[ "$previous_image_ref" =~ ^[a-zA-Z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]] ||
  fail 'recorded previous image must include an explicit registry host'
registry_host="${previous_image_ref%%/*}"
registry_user=''
registry_password=''
IFS= read -r registry_user || fail 'previous registry username was not supplied on stdin'
IFS= read -r registry_password || fail 'previous registry password was not supplied on stdin'
anonymous=false
if [[ -z "$registry_user" && -z "$registry_password" ]]; then
  [[ "$previous_image_ref" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ ]] ||
    fail 'anonymous consumption is limited to the canonical public Application digest'
  anonymous=true
else
  [[ -n "$registry_user" && -n "$registry_password" ]] || fail 'partial previous registry credential pair'
fi

(
  umask 077
  DOCKER_CONFIG="$(mktemp -d)" || fail 'unable to isolate previous registry authentication'
  [[ -n "$DOCKER_CONFIG" && -d "$DOCKER_CONFIG" && ! -L "$DOCKER_CONFIG" ]] ||
    fail 'unsafe previous registry authentication directory'
  export DOCKER_CONFIG
  trap 'rm -rf -- "$DOCKER_CONFIG"' EXIT
  # Explicit empty host entry suppresses default credential-store discovery.
  printf '{"auths":{"%s":{}}}\n' "$registry_host" > "$DOCKER_CONFIG/config.json" ||
    fail 'unable to initialize isolated previous registry configuration'
  if [[ "$anonymous" != true ]]; then
    printf '%s\n' "$registry_password" |
      docker login "$registry_host" --username "$registry_user" --password-stdin >/dev/null 2>&1 ||
      fail 'previous registry authentication failed before database restore'
  fi
  docker pull "$previous_image_ref" >/dev/null 2>&1 ||
    fail 'previous immutable image is unavailable before database restore'
  repo_digests="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$previous_image_ref")" ||
    fail 'unable to inspect previous immutable image digest'
  if ! grep -Fxq -- "$previous_image_ref" <<< "$repo_digests"; then
    [[ "$registry_host" == docker.io ]] &&
      grep -Fxq -- "${previous_image_ref#docker.io/}" <<< "$repo_digests" ||
      fail 'previous immutable image digest does not match recorded release'
  fi
  [[ "$(docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$previous_image_ref")" == "$previous_source_sha" ]] ||
    fail 'previous immutable image source does not match recorded release'
) || fail 'previous release registry precheck failed; database restore not started'
printf '%s\n' 'Previous immutable image availability and source identity verified.' >&2

printf '%s\n' 'Restoring reviewed pre-migration database backup before image rollback.' >&2
bash "$SCRIPT_DIR/restore.sh" "$backup_file"

printf '%s\n' 'Database restore completed; redeploying previous immutable release.' >&2
printf '%s\n' "$registry_user" "$registry_password" |
  bash "$SCRIPT_DIR/deploy.sh" "$previous_image_ref" "$previous_source_sha" "$previous_version"
unset registry_password registry_user
