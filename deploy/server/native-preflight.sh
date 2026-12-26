#!/usr/bin/env bash
# Read-only candidate qualification; never start, pull, initialize or restore.
set +x
set -Eeuo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
source "$ROOT_DIR/scripts/devcontainer/cli-presentation.sh"
fail() { printf 'ABORT: native server preflight: %s\n' "$*" >&2; exit 1; }
[[ $# -eq 3 || ( $# -eq 4 && "$4" = --external-infrastructure ) ]] || fail 'usage: deploy.sh --native-preflight IMAGE@sha256:DIGEST SOURCE_SHA RELEASE_VERSION'
external_infrastructure_mode=false
if [[ "${4:-}" = --external-infrastructure ]]; then external_infrastructure_mode=true; fi
image="$1"
sha="$2"
version="$3"
[[ "$image" =~ @sha256:[0-9a-f]{64}$ && "$image" == */* &&
   "$sha" =~ ^[0-9a-f]{40}$ &&
   "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] ||
  fail 'immutable candidate identity required'
if [[ -e "$ROOT_DIR/deployment-bundle.json" || -L "$ROOT_DIR/deployment-bundle.json" ]]; then
  python3 -I "$ROOT_DIR/scripts/setup/deployment_bundle.py" verify "$sha" >/dev/null ||
    fail 'exact deployment bundle required for qualification'
fi
deploy_env="${KAORI_DEPLOY_ENV_FILE:-}"
[[ "$deploy_env" =~ ^/etc/kaori/targets/kaori-app-[a-z0-9]+(-[a-z0-9]+)*/deploy\.env$ &&
   -f "$deploy_env" && ! -L "$deploy_env" && -r "$deploy_env" &&
   "$(readlink -f -- "$deploy_env")" == "$deploy_env" ]] ||
  fail 'select a canonical distinct target deploy.env'
mode="$(stat -c %a "$deploy_env")"
[[ "$mode" = 600 || "$mode" = 640 ]] || fail 'unsafe deployment config mode'
[[ "$(stat -c %u "$deploy_env")" = "$(id -u)" || "$(stat -c %u "$deploy_env")" = 0 ]] ||
  fail 'deployment config owner is not trusted'
# Qualification host custody spans runtime-owned 0600 bind sources.
[[ "$(id -u)" = 0 && -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${DOCKER_TLS_VERIFY:-}" &&
   "$(docker context inspect --format '{{.Endpoints.docker.Host}}')" = unix:///var/run/docker.sock ]] ||
  fail 'local qualification host administrator required'
# Root must not source a deployment file through an untrusted parent.
for parent in /etc /etc/kaori /etc/kaori/targets "$(dirname "$deploy_env")"; do
  [[ -d "$parent" && ! -L "$parent" && "$(stat -c %u "$parent")" = 0 ]] ||
    fail 'untrusted deployment config parent'
  permissions="$(stat -c %a "$parent")"
  (( (8#$permissions & 022) == 0 )) || fail 'writable deployment config parent'
done
[[ "$(stat -c %u:%h "$deploy_env")" = 0:1 ]] || fail 'root-owned deployment configuration required'
# Existing governed adapter treats deploy.env as trusted host configuration.
unset KAORI_LOCAL_WEB_PORT KAORI_LOCAL_WEB_TLS_DIR
set -a
source "$deploy_env"
set +a
[[ "${KAORI_DEPLOY_ENV_FILE:-}" == "$deploy_env" ]] || fail 'config redirected its own authority'
source "$SCRIPT_DIR/release-state.sh"
external_postgres=false
if [[ "${KAORI_POSTGRES_DEPLOYMENT_PROFILE:-bundled}" = external ]]; then
  [[ "$external_infrastructure_mode" = true || "${BASH_SOURCE[0]}" = "$0" ]] ||
    fail 'External PostgreSQL lifecycle is not yet admitted; only infrastructure qualification is supported'
  kaori_validate_external_target_config || fail 'external target or custody profile not qualified'
  # Separate operator/infrastructure models share one project. Never allow an
  # ambient Compose setting to remove a service missing from the other model.
  [[ -z "${COMPOSE_REMOVE_ORPHANS:-}${COMPOSE_FILE:-}${COMPOSE_ENV_FILES:-}${COMPOSE_PROFILES:-}" ]] ||
    fail 'ambient Compose model or orphan removal override refused'
  external_postgres=true
else
  [[ "$external_infrastructure_mode" = false ]] || fail 'explicit External PostgreSQL profile required'
  kaori_validate_target_config native-candidate || fail 'target or secret mode not qualified'
fi
project="$KAORI_COMPOSE_PROJECT"
[[ -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${DOCKER_TLS_VERIFY:-}" &&
   "$(docker context inspect --format '{{.Endpoints.docker.Host}}')" = unix:///var/run/docker.sock ]] ||
  fail 'deployment configuration redirected Docker authority'
# The installer manifest, not deploy.env or a local tag, selects the optional worker.
# Qualification checks only the cached artifact; starting a worker is separately admitted.
if [[ -e "$ROOT_DIR/deployment-bundle.json" || -L "$ROOT_DIR/deployment-bundle.json" ]]; then
  bundled_worker_image="$(python3 -I "$ROOT_DIR/scripts/setup/deployment_bundle.py" verify-worker-image)" ||
    fail 'Bundle-pinned automation worker image is missing or unqualified in local Docker'
  if [[ "$bundled_worker_image" != disabled ]]; then
    cli_evidence 'Bundled automation worker image verified' 'BUNDLED_AUTOMATION_WORKER_IMAGE=PASS; artifact only, not started or admitted'
  fi
fi
security_options="$(docker info --format '{{json .SecurityOptions}}')" || fail 'Docker security options unavailable'
[[ "$security_options" != *rootless* && "$security_options" != *userns* ]] || fail 'unqualified UID mapping'
[[ "${KAORI_NATIVE_PROVIDER_USER:-}" =~ ^[1-9][0-9]*:[1-9][0-9]*$ ]] || fail 'measured provider UID/GID required'
[[ ! -e "$KAORI_STATE_DIR/host-prepare-pending" && ! -L "$KAORI_STATE_DIR/host-prepare-pending" ]] ||
  fail 'partial host preparation; preserve target'
config_root="/etc/kaori/targets/$project"
state_root="/var/lib/kaori/targets/$project"
for parent in /var/lib /var/lib/kaori /var/lib/kaori/targets "$state_root" "$KAORI_STATE_DIR"; do
  [[ -d "$parent" && ! -L "$parent" && "$(stat -c %u "$parent")" = 0 ]] || fail 'untrusted state parent'
  permissions="$(stat -c %a "$parent")"
  (( (8#$permissions & 022) == 0 )) || fail 'writable state parent'
done
[[ "$deploy_env" = "$config_root/deploy.env" ]] || fail 'config/project mismatch'
private_file() {
  local name="$1" expected="$2" path="${!1:-}"
  [[ "$path" == "$expected" && -f "$path" && ! -L "$path" &&
     "$(readlink -f -- "$path")" == "$path" &&
     "$(stat -c %a:%h "$path")" = 600:1 && -s "$path" ]] || fail "invalid protected file: $name"
}
private_dir() {
  local name="$1" expected="$2" path="${!1:-}"
  [[ "$path" == "$expected" && -d "$path" && ! -L "$path" &&
     "$(readlink -f -- "$path")" == "$path" &&
     "$(stat -c %a "$path")" = 700 ]] || fail "invalid protected directory: $name"
}
if [[ "$external_postgres" = false ]]; then
  private_file KAORI_POSTGRES_ADMIN_ENV_FILE "$config_root/postgres-admin.env"
  private_file KAORI_POSTGRES_MIGRATION_ENV_FILE "$config_root/postgres-migrate.env"
fi
private_file KAORI_NATIVE_STARTUP_ENV_FILE "$config_root/native-startup.env"
private_file KAORI_REDIS_ENV_FILE "$config_root/redis.env"
private_file KAORI_REDIS_ACL_FILE "$config_root/redis/users.acl"
private_file KAORI_SECRET_STORE_ENV_FILE "$config_root/secret-store.env"
if [[ "$external_postgres" = false ]]; then
  private_file KAORI_NATIVE_DB_INPUT_FILE "$config_root/postgres-runtime.input"
else
  for input in runtime migrate storage system-id; do
    path="$config_root/external-postgres-$input.input"
    [[ -f "$path" && ! -L "$path" && -s "$path" &&
       "$(stat -c %a:%h "$path")" = 600:1 &&
       "$(stat -c %u "$path")" = "$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR")" &&
       "$(readlink -f -- "$path")" = "$path" ]] || fail 'invalid protected external PostgreSQL input'
  done
  for name in postgres-admin.env postgres-migrate.env postgres-runtime.input postgres-tls; do
    [[ ! -e "$config_root/$name" && ! -L "$config_root/$name" ]] || fail 'bundled host inputs refused'
  done
  path="$KAORI_TRUST_DIR/postgres-ca.pem"
  [[ -f "$path" && ! -L "$path" && -s "$path" && "$(stat -c %u:%a:%h "$path")" = 0:644:1 &&
     "$(readlink -f -- "$path")" = "$path" ]] || fail 'invalid independent PostgreSQL CA'
fi
private_dir KAORI_NATIVE_STARTUP_DIR "$state_root/native-startup"
private_dir KAORI_SECRET_STORE_CONFIG_DIR "$config_root/secret-store"
if [[ "$external_postgres" = false ]]; then
  private_dir KAORI_NATIVE_POSTGRES_TLS_DIR "$config_root/postgres-tls"
  for tls_file in server.key server.crt ca.crt; do
    path="$KAORI_NATIVE_POSTGRES_TLS_DIR/$tls_file"
    [[ -f "$path" && ! -L "$path" && -s "$path" && "$(readlink -f -- "$path")" = "$path" ]] ||
      fail "missing canonical PostgreSQL TLS file: $tls_file"
  done
  [[ "$(stat -c %a "$KAORI_NATIVE_POSTGRES_TLS_DIR/server.key")" = 600 ]] || fail "unsafe PostgreSQL TLS key mode"
fi
private_dir KAORI_SECRET_STORE_AUDIT_DIR "$state_root/secret-store-audit"
[[ "${KAORI_NATIVE_OPERATOR_CA_FILE:-}" == "$config_root/trust/openbao-ca.crt" &&
   -s "$KAORI_NATIVE_OPERATOR_CA_FILE" && -f "$KAORI_NATIVE_OPERATOR_CA_FILE" &&
   ! -L "$KAORI_NATIVE_OPERATOR_CA_FILE" &&
   "$(readlink -f -- "$KAORI_NATIVE_OPERATOR_CA_FILE")" == "$KAORI_NATIVE_OPERATOR_CA_FILE" ]] ||
  fail 'missing canonical provider CA'
[[ -f "$KAORI_APP_ENV_FILE" && ! -L "$KAORI_APP_ENV_FILE" && -r "$KAORI_APP_ENV_FILE" &&
   "$(readlink -f -- "$KAORI_APP_ENV_FILE")" == "$KAORI_APP_ENV_FILE" &&
   "$(stat -c %u:%a:%h "$KAORI_APP_ENV_FILE")" = 0:600:1 ]] || fail 'unsafe application config'
if [[ "$external_postgres" = true ]]; then
  [[ -f "$KAORI_STATE_DIR/external-postgres-host-prepared.json" &&
     ! -L "$KAORI_STATE_DIR/external-postgres-host-prepared.json" &&
     "$(stat -c %u:%a:%h "$KAORI_STATE_DIR/external-postgres-host-prepared.json")" = 0:600:1 ]] ||
    fail 'external host preparation receipt required'
  python3 "$ROOT_DIR/scripts/verify_environment_contract.py" --fresh-storage-env "$KAORI_APP_ENV_FILE" ||
    fail 'external infrastructure qualification requires virgin Local storage'
fi
# Default database selector fence. Only a protected, exact-profile native
# candidate transaction can enter the explicit Report qualification path.
report_database_profile=false
report_database_mode=''
report_database_revision_active=''
report_database_proof_active=''
report_database_authority=''
report_database_profile_receipt() {
  local path="$1"
  [[ -f "$path" && ! -L "$path" && "$(readlink -f -- "$path")" = "$path" &&
     "$(stat -c %u:%a:%h "$path")" = 0:600:1 ]] || fail 'unsafe Report database transaction custody'
}
if grep -Eiq "^[[:space:]]*(export[[:space:]]+)?(REPORT|ARCHIVE)_S3_(DATABASE_REVISION[[:space:]]*=|CREDENTIAL_SOURCE[[:space:]]*=[[:space:]]*['\"]?[[:space:]]*database(['\"[:space:]#]|$))" "$KAORI_APP_ENV_FILE"; then
  for governed in "$KAORI_ACTIVE_RELEASE_ENV_FILE" "$KAORI_STATE_DIR/current-image" "$KAORI_STATE_DIR/previous-image"; do
    [[ ! -e "$governed" && ! -L "$governed" ]] || fail 'database S3 cutover not admitted for governed release'
  done
  db_pending="$KAORI_STATE_DIR/report-activation-pending"
  db_committed="$KAORI_STATE_DIR/report-database-transition-committed"
  db_authority="$db_committed"
  if [[ -e "$db_pending" || -L "$db_pending" ]]; then db_authority="$db_pending"; fi
  [[ -e "$db_authority" && ! -L "$db_authority" ]] ||
    fail 'database S3 cutover not admitted; keep current qualified storage profile'
  report_database_profile_receipt "$db_authority"
  [[ "$(stat -c %s "$db_authority")" -le 4096 ]] || fail 'database profile receipt oversized'
  report_database_authority="$(cat "$db_authority")" || fail 'database profile receipt unreadable'
  read -r db_format db_project db_sha db_image db_cluster db_revision db_proof db_context db_origin db_stage db_checkpoint db_mode db_selected db_extra <<< "$report_database_authority"
  [[ "$db_format" = report-database-profile-v1 &&
     "$db_project $db_sha $db_image" = "$project $sha $image" &&
     "$db_cluster" =~ ^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$ &&
     "$db_revision" =~ ^[a-f0-9]{32}$ && "$db_proof" =~ ^[a-f0-9]{64}$ &&
     "$db_context" =~ ^[a-f0-9]{64}$ && "$db_origin" =~ ^[a-f0-9]{64}$ &&
     "$db_stage" =~ ^[a-f0-9]{64}$ && "$db_checkpoint" =~ ^[a-f0-9]{64}$ &&
     "$db_selected" =~ ^[a-f0-9]{64}$ && -z "$db_extra" &&
     ( "$db_mode" = s3-write || "$db_mode" = local-write-retain-s3 ) &&
     "$(stat -c %s "$db_authority")" = "$(( ${#report_database_authority} + 1 ))" &&
     "$report_database_authority" = "$db_format $db_project $db_sha $db_image $db_cluster $db_revision $db_proof $db_context $db_origin $db_stage $db_checkpoint $db_mode $db_selected" ]] ||
    fail 'database S3 cutover not admitted; exact native candidate receipt required'
  db_original="$KAORI_STATE_DIR/report-database-transition-origin.env"
  db_stage_dir="$KAORI_STATE_DIR/report-database-stage"
  report_database_profile_receipt "$db_original"
  python3 "$SCRIPT_DIR/report-candidate-settings.py" database-stage-verify "$db_original" "$db_revision" "$db_stage_dir" >/dev/null ||
    fail 'database candidate staged profile differs'
  [[ "$db_origin" = "$(sha256sum "$db_original" | cut -d ' ' -f1)" &&
     "$db_stage" = "$(sha256sum "$db_stage_dir/s3-write.env" "$db_stage_dir/local-write-retain-s3.env" | sha256sum | cut -d ' ' -f1)" &&
     "$db_context" = "$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_STATE_DIR/candidate-release.env" | sha256sum | cut -d ' ' -f1)" &&
     "$db_selected" = "$(sha256sum "$KAORI_APP_ENV_FILE" | cut -d ' ' -f1)" ]] &&
     cmp -s -- "$KAORI_APP_ENV_FILE" "$db_stage_dir/$db_mode.env" ||
    fail 'database S3 cutover not admitted; protected profile binding differs'
  report_database_profile=true
  report_database_mode="$db_mode"
  report_database_revision_active="$db_revision"
  report_database_proof_active="$db_proof"
else
  [[ $? -eq 1 ]] || fail 'database S3 cutover fence could not inspect application config'
fi
# Native Report activation is explicit and independently bound to the existing
# target profile and protected per-consumer identities.
report_active=false
unset KAORI_REPORT_ACTIVE_DIR KAORI_REPORT_ACTIVE_READER_DIR
archive_active=false
unset KAORI_ARCHIVE_ACTIVE_DIR KAORI_ARCHIVE_ACTIVE_READER_DIR
if grep -Eiq "^[[:space:]]*(export[[:space:]]+)?ARCHIVE_STORAGE_BACKEND[[:space:]]*=[[:space:]]*['\"]?s3(['\"[:space:]#]|$)" "$KAORI_APP_ENV_FILE"; then
  [[ "$(grep -c '^ARCHIVE_STORAGE_BACKEND=s3$' "$KAORI_APP_ENV_FILE")" = 1 &&
     "$(grep -c '^KAORI_ARCHIVE_NATIVE_ACTIVE=true$' "$KAORI_APP_ENV_FILE")" = 1 ]] ||
    fail 'native Archive S3 lifecycle not admitted; explicit active profile required'
  export KAORI_ARCHIVE_ACTIVE_DIR="$config_root/archive-active"
  export KAORI_ARCHIVE_ACTIVE_READER_DIR="$config_root/archive-candidate"
  [[ -d "$KAORI_ARCHIVE_ACTIVE_READER_DIR" && ! -L "$KAORI_ARCHIVE_ACTIVE_READER_DIR" &&
     "$(stat -c %u:%a "$KAORI_ARCHIVE_ACTIVE_READER_DIR")" = 0:700 ]] || fail 'private Archive reader directory required'
  reader_owner="$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR")"
  [[ "$reader_owner" =~ ^[1-9][0-9]*$ ]] || fail 'measured runtime UID required'
  python3 "$SCRIPT_DIR/report-candidate-settings.py" archive-active-verify "$KAORI_APP_ENV_FILE" \
    "$KAORI_ARCHIVE_ACTIVE_READER_DIR" "$KAORI_ARCHIVE_ACTIVE_DIR/s3-ca.crt" "$reader_owner" \
    "$KAORI_ARCHIVE_ACTIVE_DIR/intent.json" >/dev/null || fail 'active Archive configuration or protected delivery differs'
  archive_active=true
elif grep -Eq '^[[:space:]]*(export[[:space:]]+)?(KAORI_ARCHIVE_NATIVE_|ARCHIVE_OPENBAO_|ARCHIVE_S3_CREDENTIAL_SOURCE|ARCHIVE_S3_CA_BUNDLE)' "$KAORI_APP_ENV_FILE"; then
  fail 'unexpected active Archive selectors on Local profile'
fi
if [[ "$report_database_profile" = true ]]; then
  [[ "$archive_active" = false ]] || fail 'database Report candidate requires independent Local Archive'
elif grep -Eiq "^[[:space:]]*(export[[:space:]]+)?REPORT_STORAGE_BACKEND[[:space:]]*=[[:space:]]*['\"]?s3(['\"[:space:]#]|$)" "$KAORI_APP_ENV_FILE"; then
  [[ "$(grep -c '^REPORT_STORAGE_BACKEND=s3$' "$KAORI_APP_ENV_FILE")" = 1 &&
     "$(grep -c '^KAORI_REPORT_NATIVE_ACTIVE=true$' "$KAORI_APP_ENV_FILE")" = 1 ]] ||
    fail 'native optional S3 lifecycle not admitted; explicit Report active profile required'
  export KAORI_REPORT_ACTIVE_DIR="$config_root/report-active"
  export KAORI_REPORT_ACTIVE_READER_DIR="$config_root/report-candidate"
  [[ -d "$KAORI_REPORT_ACTIVE_READER_DIR" && ! -L "$KAORI_REPORT_ACTIVE_READER_DIR" &&
     "$(stat -c %u:%a "$KAORI_REPORT_ACTIVE_READER_DIR")" = 0:700 ]] || fail 'private active reader directory required'
  reader_owner="$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR")"
  [[ "$reader_owner" =~ ^[1-9][0-9]*$ ]] || fail 'measured runtime UID required'
  python3 "$SCRIPT_DIR/report-candidate-settings.py" active-verify "$KAORI_APP_ENV_FILE" \
    "$KAORI_REPORT_ACTIVE_READER_DIR" "$KAORI_REPORT_ACTIVE_DIR/s3-ca.crt" "$reader_owner" \
    "$KAORI_REPORT_ACTIVE_DIR/intent.json" >/dev/null || fail 'active Report configuration or protected delivery differs'
  report_active=true
elif grep -Eq '^[[:space:]]*(export[[:space:]]+)?(KAORI_REPORT_NATIVE_|REPORT_OPENBAO_|REPORT_S3_CREDENTIAL_SOURCE|REPORT_S3_CA_BUNDLE)' "$KAORI_APP_ENV_FILE"; then
  fail 'unexpected active Report selectors on Local profile'
fi
# Reject legacy material assignment in app.env; do not print values.
if grep -Eq '^[[:space:]]*(export[[:space:]]+)?(SECRET_KEY|INTEGRATION_CREDENTIAL_KEY|INTEGRATION_CREDENTIAL_PREVIOUS_KEYS|RESOLVER_TOKEN_SIGNING_KEY|DATABASE_URL|REDIS_URL|REDIS_PASSWORD|CELERY_BROKER_URL|CELERY_RESULT_BACKEND|RATELIMIT_STORAGE_URI|ADMIN_PASSWORD|POSTGRES_PASSWORD|KAORI_RUNTIME_PASSWORD|KAORI_MIGRATOR_PASSWORD|KAORI_DB_MIGRATION_URL|BAO_PG_CONNECTION_URL|REPORT_S3_ACCESS_KEY_ID|REPORT_S3_SECRET_ACCESS_KEY|ARCHIVE_S3_ACCESS_KEY_ID|ARCHIVE_S3_SECRET_ACCESS_KEY|KAORI_LDAP_BIND_PASSWORD|KAORI_GOOGLE_CLIENT_SECRET|KAORI_GITHUB_CLIENT_SECRET)[[:space:]]*=' "$KAORI_APP_ENV_FILE"; then
  fail 'retired or privileged assignment in application config'
fi
[[ ! -e "$KAORI_SECRETS_ENV_FILE" && ! -L "$KAORI_SECRETS_ENV_FILE" ]] ||
  fail 'native candidate must not retain legacy shared secrets.env'
infrastructure_images=(KAORI_REDIS_IMAGE KAORI_SECRET_STORE_IMAGE)
if [[ "$external_postgres" = false ]]; then infrastructure_images+=(KAORI_POSTGRES_IMAGE); fi
for var in "${infrastructure_images[@]}"; do
  [[ "${!var:-}" =~ @sha256:[0-9a-f]{64}$ ]] || fail "unqualified infrastructure image: $var"
done
for var in "${infrastructure_images[@]}"; do
  docker image inspect --format '{{.Id}}' "${!var}" >/dev/null || fail "infrastructure image absent: $var"
done
# Verify identity from the already present candidate, never pull during preflight.
[[ "$(docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$image" 2>/dev/null)" == "$sha" ]] ||
  fail 'candidate image not present or revision mismatch'
created="$(docker image inspect --format '{{.Created}}' "$image")"
[[ -n "$created" ]] || fail 'candidate build date unavailable'
export KAORI_IMAGE="$image" APP_BUILD_SHA="$sha" APP_VERSION="${version#v}" APP_BUILD_DATE="$created"
# Render with a separately reviewed candidate identity, never an active receipt.
export KAORI_RELEASE_ENV_FILE="$KAORI_STATE_DIR/candidate-release.env"
[[ -f "$KAORI_RELEASE_ENV_FILE" && ! -L "$KAORI_RELEASE_ENV_FILE" &&
   "$(stat -c %u:%a:%h "$KAORI_RELEASE_ENV_FILE")" = 0:600:1 ]] ||
  fail 'reviewed private candidate identity required for Compose render'
# Validate the selected receipt before rendering. This changes shell variables
# only; no release state is written.
load_release_env_file "$KAORI_RELEASE_ENV_FILE" || fail 'invalid candidate release identity'
[[ "$KAORI_IMAGE" == "$image" && "$APP_BUILD_SHA" == "$sha" && "$APP_VERSION" == "${version#v}" &&
   "$APP_BUILD_DATE" == "$created" ]] || fail 'release receipt and candidate mismatch'
if [[ -n "${KAORI_LOCAL_WEB_PORT:-}" ]]; then
  [[ "$project" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$KAORI_LOCAL_WEB_PORT" =~ ^[1-9][0-9]{3,4}$ ]] &&
    (( KAORI_LOCAL_WEB_PORT >= 1024 && KAORI_LOCAL_WEB_PORT <= 65535 )) ||
    fail 'Invalid local application port or target'
  engine_version="$(docker version --format '{{.Server.Version}}')" ||
    fail 'Docker Engine version unavailable'
  [[ "$engine_version" =~ ^([0-9]+)\. ]] && (( 10#${BASH_REMATCH[1]} >= 28 )) ||
    fail 'Local HTTPS requires Docker Engine 28 or newer for loopback isolation'
  export KAORI_LOCAL_WEB_TLS_DIR="$config_root/local-web-tls"
  local_ca="$KAORI_DEPLOY_ROOT/local-ca.crt"
  [[ -d "$KAORI_LOCAL_WEB_TLS_DIR" && ! -L "$KAORI_LOCAL_WEB_TLS_DIR" &&
     "$(readlink -f -- "$KAORI_LOCAL_WEB_TLS_DIR")" = "$KAORI_LOCAL_WEB_TLS_DIR" &&
     "$(stat -c %u:%a "$KAORI_LOCAL_WEB_TLS_DIR")" = "$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR"):700" &&
     -f "$local_ca" && ! -L "$local_ca" && "$(stat -c %u:%a:%h "$local_ca")" = 0:644:1 ]] ||
    fail 'Invalid local TLS custody'
  for file in server.key server.crt ca.crt; do
    path="$KAORI_LOCAL_WEB_TLS_DIR/$file"
    [[ -f "$path" && ! -L "$path" && "$(stat -c %u:%a:%h "$path")" = "$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR"):600:1" ]] ||
      fail 'Invalid local TLS file custody'
  done
  cmp -s "$local_ca" "$KAORI_LOCAL_WEB_TLS_DIR/ca.crt" &&
    openssl verify -purpose sslserver -verify_hostname localhost -CAfile "$local_ca" "$KAORI_LOCAL_WEB_TLS_DIR/server.crt" >/dev/null &&
    [[ "$(grep -Fxc "KAORI_PUBLIC_BASE_URL=https://localhost:$KAORI_LOCAL_WEB_PORT" "$KAORI_APP_ENV_FILE")" = 1 &&
       "$(grep -Fxc 'TRUSTED_HOSTS=localhost,127.0.0.1' "$KAORI_APP_ENV_FILE")" = 1 &&
       "$(grep -Fxc 'PROXY_FIX_ENABLED=false' "$KAORI_APP_ENV_FILE")" = 1 ]] ||
    fail 'Local HTTPS identity or trust differs'
fi
if [[ "$external_postgres" = true ]]; then
  [[ "$report_active" = false && "$archive_active" = false && "$report_database_profile" = false ]] ||
    fail 'external infrastructure qualification requires virgin Local storage'
  # Render only the dedicated infrastructure and operator models. Do not
  # interpolate bundled PostgreSQL or normal application services.
  compose=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
    --project-name "$project" --profile operator-bootstrap
    -f "$SCRIPT_DIR/secret-store/compose.secret-store.yml"
    -f "$SCRIPT_DIR/secret-store/compose.external-postgres-infra.yml")
  external_operator=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
    --project-name "$project" --profile external-operator-bootstrap
    -f "$SCRIPT_DIR/secret-store/compose.external-postgres-operator.yml")
  # Render the recovery-only profile independently; no dispatch.
  external_recovery=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
    --project-name "$project" --profile external-recovery-admission
    -f "$SCRIPT_DIR/secret-store/compose.external-postgres-operator.yml")
  external_recovery_candidate=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
    --project-name "$project" --profile external-recovery-candidate
    -f "$SCRIPT_DIR/secret-store/compose.external-postgres-operator.yml")
  external_startup_recovery=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
    --project-name "$project" --profile external-startup-recovery
    -f "$SCRIPT_DIR/secret-store/compose.external-postgres-operator.yml")
  external_admin=("${external_operator[@]}" --profile external-first-admin
    -f "$SCRIPT_DIR/secret-store/compose.external-postgres-first-admin.yml")
  external_registration=("${external_admin[@]}" --profile external-registration
    -f "$SCRIPT_DIR/secret-store/compose.external-postgres-registration.yml")
  "${compose[@]}" config --quiet && "${external_operator[@]}" config --quiet &&
    "${external_recovery[@]}" config --quiet && "${external_recovery_candidate[@]}" config --quiet &&
    "${external_startup_recovery[@]}" config --quiet && "${external_admin[@]}" config --quiet && "${external_registration[@]}" config --quiet ||
    fail 'external infrastructure or operator Compose render failed'
  rendered_services=$("${compose[@]}" config --services | sort)
  rendered_volumes=$("${compose[@]}" config --volumes)
  operator_services=$("${external_operator[@]}" config --services | sort)
  operator_volumes=$("${external_operator[@]}" config --volumes)
  recovery_services=$("${external_recovery[@]}" config --services) &&
    recovery_volumes=$("${external_recovery[@]}" config --volumes) ||
    fail 'external recovery model inventory unavailable'
  [[ "$recovery_services" = native-external-recovery-admission && -z "$recovery_volumes" ]] ||
    fail 'external recovery model contains unexpected services or volumes'
  candidate_services=$("${external_recovery_candidate[@]}" config --services) &&
    candidate_volumes=$("${external_recovery_candidate[@]}" config --volumes) ||
    fail 'external recovery candidate model inventory unavailable'
  [[ "$candidate_services" = native-external-recovery-candidate && -z "$candidate_volumes" ]] ||
    fail 'external recovery candidate model contains unexpected services or volumes'
  startup_recovery_services=$("${external_startup_recovery[@]}" config --services) &&
    startup_recovery_volumes=$("${external_startup_recovery[@]}" config --volumes) ||
    fail 'external startup recovery inventory unavailable'
  [[ "$startup_recovery_services" = native-external-startup-recover && -z "$startup_recovery_volumes" ]] ||
    fail 'external startup recovery model contains unexpected services or volumes'
  admin_volumes=$("${external_admin[@]}" config --volumes)
  admin_services=$("${external_admin[@]}" config --services | sort)
  registration_services=$("${external_registration[@]}" config --services | sort)
  registration_volumes=$("${external_registration[@]}" config --volumes)
  [[ "$registration_volumes" = kaori_production_instance &&
     "$registration_services" = "$(printf '%s\n' native-checkpoint-proxy native-external-first-admin native-external-migrate native-external-preinit native-external-registration-enroll native-external-registration-proxy-job native-external-startup-provision native-external-startup-proxy-compare native-registration-proxy)" &&
     -z "$operator_volumes" && "$admin_volumes" = kaori_production_instance &&
     "$admin_services" = "$(printf '%s\n' native-external-first-admin native-external-migrate native-external-preinit native-external-startup-provision)" &&
     "$rendered_services" = "$(printf '%s\n' redis secret-store)" &&
     "$rendered_volumes" = kaori_vps_redis_data &&
     "$operator_services" = "$(printf '%s\n' native-external-migrate native-external-preinit native-external-startup-provision)" ]] ||
    fail 'external infrastructure model contains unexpected services or volumes'
  select_external_runtime_model() {
    local requested_cluster="$1" runtime_services runtime_volumes
    [[ "$external_postgres" = true &&
       "$requested_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
      fail 'exact External runtime cluster required'
    export KAORI_EXTERNAL_RUNTIME_CLUSTER_ID="$requested_cluster"
    compose=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
      --project-name "$project" --profile operator-bootstrap
      -f "$ROOT_DIR/compose.production.yml"
      -f "$SCRIPT_DIR/secret-store/compose.secret-store.yml"
      -f "$SCRIPT_DIR/secret-store/compose.external-postgres-infra.yml"
      -f "$SCRIPT_DIR/secret-store/compose.external-postgres-runtime.yml")
    if [[ -n "${KAORI_LOCAL_WEB_PORT:-}" ]]; then
      compose+=(-f "$SCRIPT_DIR/compose.local-access.yml")
    fi
    "${compose[@]}" config --quiet || fail 'External runtime Compose render failed'
    runtime_services=$("${compose[@]}" config --services | sort) &&
      runtime_volumes=$("${compose[@]}" config --volumes | sort) ||
      fail 'External runtime inventory unavailable'
    [[ "$runtime_services" = "$(printf '%s\n' analytics-worker beat forecasting-worker maintenance-worker redis registry-security-worker reports-worker resolver-execution-worker resolver-maintenance-worker runtime-worker secret-store validation-worker web worker)" &&
       "$runtime_volumes" = "$(printf '%s\n' kaori_production_instance kaori_vps_redis_data)" ]] ||
      fail 'External runtime model contains unexpected services or volumes'
  }
  cli_evidence 'External database configuration verified' "NATIVE_EXTERNAL_INFRA_PREFLIGHT=PASS; target=$project; source=$sha; render only"
  if [[ "${BASH_SOURCE[0]}" = "$0" ]]; then exit 0; else return 0; fi
fi
compose=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
  --project-name "$project" --profile operator-bootstrap -f "$ROOT_DIR/compose.production.yml"
  -f "$SCRIPT_DIR/compose.server.yml" -f "$SCRIPT_DIR/compose.native-startup.yml"
  -f "$SCRIPT_DIR/secret-store/compose.secret-store.yml"
  -f "$SCRIPT_DIR/secret-store/compose.native-storage.yml"
  -f "$SCRIPT_DIR/secret-store/compose.native-operator.yml")
if [[ -n "${KAORI_LOCAL_WEB_PORT:-}" ]]; then
  compose+=(-f "$SCRIPT_DIR/compose.local-access.yml")
fi
if [[ "$report_active" = true ]]; then
  compose+=(-f "$SCRIPT_DIR/secret-store/compose.report-active.yml")
fi
if [[ "$archive_active" = true ]]; then
  compose+=(-f "$SCRIPT_DIR/secret-store/compose.archive-active.yml")
fi
"${compose[@]}" config --quiet ||
  fail 'native candidate Compose render failed'
cli_evidence 'System configuration verified' "NATIVE_SERVER_PREFLIGHT=PASS; target=$project; source=$sha; read-only configuration evidence only"
