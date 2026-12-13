#!/usr/bin/env bash
# Isolated native server qualification, not an active release deployment.
set +x
set +a
unset bootstrap_root init_json parsed material
set -Eeuo pipefail
umask 077
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
authorized_install_target=''
if [[ "${!#}" = --authorized-install-target=* ]]; then
  [[ $# -eq 5 && ( "$1" = --native-install-uat || "$1" = --native-external-install-uat || "$1" = --native-install-cloud ) ]] ||
    { printf '%s\n' 'ABORT: installation authorization is not valid for this action' >&2; exit 1; }
  authorized_install_target="${5#*=}"
  [[ -n "$authorized_install_target" && "$(id -u)" = 0 && -t 0 && -t 1 && -t 2 ]] ||
    { printf '%s\n' 'ABORT: private host administrator authorization required' >&2; exit 1; }
  set -- "${@:1:4}"
fi
[[ ( $# -eq 14 && "$1" = --native-cloud-stable-observe ) || $# -eq 4 || ( $# -eq 5 && ( "$1" = --native-finalize-install || "$1" = --native-doctor || "$1" = --native-restore || "$1" = --native-restore-qualification || "$1" = --native-resume || "$1" = --native-rollback || "$1" = --native-report-database-prepare || "$1" = --native-report-database-check-prepared || "$1" = --native-report-database-activate || "$1" = --native-report-database-rollback ) ) || ( $# -eq 7 && ( "$1" = --native-upgrade || "$1" = --native-resume-install || "$1" = --native-cloud-upgrade-preflight || "$1" = --native-cloud-upgrade ) ) ]] || { echo 'Usage: deploy.sh NATIVE_ACTION IMAGE SOURCE_SHA RELEASE_VERSION [CHECKPOINT | REPORT_DATABASE_REVISION | NEW_IMAGE NEW_SHA NEW_VERSION]' >&2; exit 1; }
action="$1"
fresh_install_uat=false
fresh_install_cloud=false
external_runtime_uat=false
case "$action" in
  --native-install-uat) fresh_install_uat=true; action=--native-install ;;
  --native-install-cloud) fresh_install_cloud=true; action=--native-install ;;
  --native-external-install-uat) fresh_install_uat=true; external_runtime_uat=true ;;
  --native-external-start|--native-external-stop|--native-external-doctor|--native-external-version)
    external_runtime_uat=true; action="--native-${action#--native-external-}" ;;
esac
if [[ "$action" = --native-registration-recover ]]; then
  printf '%s\n' 'ABORT: legacy registration command retired; native identity recovery requires qualification (#5968)' >&2
  exit 1
fi
shift
identity=("$1" "$2" "$3")
requested_checkpoint="${4:-}"
doctor_source=''
case "$action" in
  --native-cloud-stable-observe)
    [[ $# -eq 13 && "$EUID" = 0 && "$1" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
       "$2" =~ ^[0-9a-f]{40}$ && "$3" = "v$4" &&
       "$4" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ &&
       "$5" = "$3"-rc.* && "$5" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ &&
       "$6" =~ ^[0-9a-f]{40}$ && "$7" =~ ^[0-9a-f]{64}$ && "$8" =~ ^[0-9a-f]{64}$ &&
       "$7" != "$8" && "$9" =~ ^[1-9][0-9]*$ && "${10}" =~ ^[1-9][0-9]*$ &&
       "${11}" =~ ^https://github\.com/OXY7O/KAORI/issues/(5117|6295)#issuecomment-[1-9][0-9]*$ &&
       "${12}" =~ ^https://github\.com/OXY7O/KAORI/issues/(5117|6295)#issuecomment-[1-9][0-9]*$ &&
       "${13}" =~ ^https://github\.com/OXY7O/KAORI/issues/(5117|6295)#issuecomment-[1-9][0-9]*$ &&
       "${11}" != "${12}" && "${11}" != "${13}" && "${12}" != "${13}" &&
       "${KAORI_DEPLOY_ENV_FILE:-}" = /etc/kaori/targets/kaori-app-cloud/deploy.env ]] ||
      { printf '%s\n' 'ABORT: exact private Cloud stable observation identity required' >&2; exit 1; }
    stable_observe_args=("${@:4:10}")
    ;;
  --native-report-database-prepare|--native-report-database-check-prepared|--native-report-database-activate|--native-report-database-rollback) [[ $# -eq 4 && "$4" =~ ^[0-9a-f]{32}$ ]] || { echo "Exact Report database revision required" >&2; exit 1; }; report_database_revision="$4";;
  --native-restore|--native-restore-qualification|--native-resume|--native-rollback) [[ $# -eq 4 && -n "$requested_checkpoint" ]] || { echo "Absolute checkpoint required" >&2; exit 1; } ;;
  --native-finalize-install) [[ $# -eq 4 && "$4" =~ ^[0-9a-f]{40}$ ]] || exit 1; finalize_source="$4" ;;
  --native-doctor)
    if [[ $# = 4 ]]; then
      [[ "$4" =~ ^[0-9a-f]{40}$ ]] || exit 1
      doctor_source="$4"
    else
      [[ $# = 3 ]] || exit 1
    fi ;;
  --native-upgrade|--native-resume-install|--native-cloud-upgrade-preflight|--native-cloud-upgrade) [[ $# -eq 6 ]] || exit 1; next_identity=("$4" "$5" "$6") ;;
  *) [[ $# -eq 3 ]] || exit 1 ;;
esac
preflight_identity=("${identity[@]}")
if [[ "$action" = --native-external-infrastructure || "$action" = --native-external-revalidate ||
      "$action" = --native-external-bootstrap || "$external_runtime_uat" = true ]]; then
  preflight_identity+=(--external-infrastructure)
fi
source "$SCRIPT_DIR/native-preflight.sh" "${preflight_identity[@]}"
fail() { printf 'ABORT: native server lifecycle: %s\n' "$*" >&2; exit 1; }
command -v python3 >/dev/null && command -v flock >/dev/null || fail 'python3 and flock required'
[[ -d "$KAORI_STATE_DIR" && ! -L "$KAORI_STATE_DIR" &&
   "$(readlink -f -- "$KAORI_STATE_DIR")" = "$KAORI_STATE_DIR" &&
   "$(stat -c %a "$KAORI_STATE_DIR")" = 700 &&
   "$(stat -c %u "$KAORI_STATE_DIR")" = "$(id -u)" ]] ||
  fail 'qualification state must be private and operator owned'
# Only an explicit private root authorization for this fresh target is accepted.
fresh_install_authorized=false
if [[ -n "$authorized_install_target" ]]; then
  [[ "$authorized_install_target" = "$project" &&
     ( ( "$fresh_install_uat" = true && "$project" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ ) ||
       ( "$fresh_install_cloud" = true && "$project" = kaori-app-cloud ) ) ]] ||
    fail 'Installation authorization target differs'
  fresh_install_authorized=true
fi
# First-party Cloud is a permanent bundled target, not an alias of UAT.
# Upgrade execution remains conditional on independently reviewed host admission.
if [[ "$fresh_install_cloud" = true || "$project" = kaori-app-cloud ]]; then
  [[ "$project" = kaori-app-cloud && "$external_postgres" = false &&
     "$image" = ghcr.io/oxy7o/kaori@sha256:* && -z "${KAORI_LOCAL_WEB_PORT:-}" &&
     "$(grep -Fxc 'KAORI_PUBLIC_BASE_URL=https://app.kaori.cloud' "$KAORI_APP_ENV_FILE")" = 1 &&
     ! -e "$ROOT_DIR/deployment-bundle.json" && ! -L "$ROOT_DIR/deployment-bundle.json" ]] ||
    fail 'Cloud target, profile or artifact differs'
  case "$action" in
    --native-install) [[ "$fresh_install_cloud" = true && "$fresh_install_authorized" = true ]] || fail 'explicit Cloud installation required' ;;
    --native-start|--native-stop|--native-doctor|--native-finalize-install|--native-cloud-upgrade-preflight|--native-cloud-upgrade|--native-cloud-stable-observe) [[ "$fresh_install_cloud" = false ]] || fail 'invalid Cloud action' ;;
    *) fail 'Cloud lifecycle action not admitted' ;;
  esac
fi
if [[ "$action" = --native-cloud-stable-observe ]]; then
  [[ "$project" = kaori-app-cloud && "$external_postgres" = false && "$report_active" = false &&
     "$archive_active" = false && "$report_database_profile" = false && -z "${KAORI_LOCAL_WEB_PORT:-}" ]] ||
    fail 'stable observation requires the permanent bundled Local Cloud target'
fi
# Finalization uses a narrowly scoped reviewed host-only descendant; the
# installed candidate image and its original source identity do not change.
if [[ "$action" = --native-cloud-upgrade-preflight || "$action" = --native-cloud-upgrade ]]; then
  [[ "$project" = kaori-app-cloud && "$external_postgres" = false && -z "${KAORI_LOCAL_WEB_PORT:-}" ]] ||
    fail 'Cloud upgrade preflight requires the permanent bundled target'
fi
if [[ "$action" = --native-finalize-install ]]; then
  [[ "$project" = kaori-app-cloud && "$external_postgres" = false ]] || fail 'Cloud finalization target required'
fi
# A distinct host checkout is allowed only for explicitly reviewed Cloud
# doctor evidence. It cannot change an installed artifact or admit a writer.
verify_cloud_doctor_source() {
  local installed="$1" reviewed="$2"
  [[ "$project" = kaori-app-cloud && "$action" = --native-doctor &&
     "$external_postgres" = false && "$installed" != "$reviewed" ]] ||
    fail 'distinct bundled Cloud doctor host source required'
  git -C "$ROOT_DIR" merge-base --is-ancestor "$installed" "$reviewed" ||
    fail 'Cloud doctor host source must descend from installed artifact'
  git -C "$ROOT_DIR" diff --quiet --no-renames "$installed" "$reviewed" -- . \
    ':(exclude)deploy/server/native-lifecycle.sh' \
    ':(exclude)deploy/server/native-resume-install.sh' \
    ':(exclude)deploy/server/native-recovery.sh' \
    ':(exclude)deploy/server/deploy.sh' \
    ':(exclude)scripts/setup/environment.sh' \
    ':(exclude)scripts/developer_check_plan.py' \
    ':(exclude)deploy/server/README.md' \
    ':(exclude)deploy/kaori-cloud/README.md' \
    ':(exclude)deploy/kaori-cloud/NATIVE_RECOVERY_QUALIFICATION.md' \
    ':(exclude).github/**' ':(exclude)tests/**' ||
    fail 'Cloud doctor host source exceeds host-only diagnostic scope'
}
if [[ -n "$doctor_source" ]]; then
  [[ ! -e "$ROOT_DIR/deployment-bundle.json" && ! -L "$ROOT_DIR/deployment-bundle.json" ]] ||
    fail 'Cloud doctor host source requires a Git checkout'
  verify_cloud_doctor_source "$sha" "$doctor_source"
fi
# Candidate scripts and exact immutable image must come from the same checkout
# except the explicit bounded host-only continuation/doctor actions.
if [[ -e "$ROOT_DIR/deployment-bundle.json" || -L "$ROOT_DIR/deployment-bundle.json" ]]; then
  [[ "$project" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ ]] ||
    fail 'deployment bundle requires isolated qualification target'
  case "$action" in
    --native-install) [[ "$fresh_install_uat" = true ]] || fail 'isolated install required' ;;
    --native-external-install-uat|--native-start|--native-stop|--native-doctor|--native-version) ;;
    *) fail 'lifecycle action not admitted for deployment bundle' ;;
  esac
  python3 -I "$ROOT_DIR/scripts/setup/deployment_bundle.py" verify "$sha" >/dev/null ||
    fail 'exact deployment bundle required for qualification'
else
  checkout_sha="$(git -C "$ROOT_DIR" rev-parse HEAD)"
  expected_checkout="$sha"
  if [[ "$action" = --native-resume-install || "$action" = --native-cloud-upgrade-preflight || "$action" = --native-cloud-upgrade ]]; then expected_checkout="${next_identity[1]}"; fi
  if [[ "$action" = --native-finalize-install ]]; then expected_checkout="$finalize_source"; fi
  if [[ -n "$doctor_source" ]]; then expected_checkout="$doctor_source"; fi
  [[ "$checkout_sha" = "$expected_checkout" ]] &&
    git -C "$ROOT_DIR" diff --quiet && git -C "$ROOT_DIR" diff --cached --quiet &&
    [[ -z "$(git -C "$ROOT_DIR" ls-files --others --exclude-standard)" ]] ||
    fail 'exact clean source required for qualification'
fi
lock="$KAORI_STATE_DIR/native-lifecycle.lock"
[[ ! -L "$lock" ]] || fail 'unsafe lifecycle lock'
if [[ ! -e "$lock" ]]; then
  [[ "$action" != --native-cloud-upgrade-preflight && "$action" != --native-cloud-upgrade ]] || fail 'existing lifecycle lock required for Cloud upgrade preflight'
  [[ "$action" != --native-cloud-stable-observe ]] || fail 'existing lifecycle lock required for Cloud stable observation'
  (set -o noclobber; : > "$lock") 2>/dev/null || true
fi
[[ -f "$lock" && ! -L "$lock" && "$(stat -c %u:%a:%h "$lock")" = 0:600:1 ]] || fail 'unsafe lifecycle lock'
exec 8<>"$lock"
flock -n 8 || fail 'another qualification lifecycle action is active'
source "$SCRIPT_DIR/native-preflight.sh" "${preflight_identity[@]}"
[[ "$lock" = "$KAORI_STATE_DIR/native-lifecycle.lock" ]] || fail 'locked target changed during preflight'
[[ ! -e "$KAORI_STATE_DIR/native-stable-transition-pending" && ! -L "$KAORI_STATE_DIR/native-stable-transition-pending" ]] ||
  fail 'pending stable transition; independent disposition required'
[[ "$fresh_install_authorized" != true || "$authorized_install_target" = "$project" ]] ||
  fail 'Installation authorization target changed during preflight'
fail() { printf 'ABORT: native server lifecycle: %s\n' "$*" >&2; exit 1; }
if [[ -n "${KAORI_LOCAL_WEB_PORT:-}" ]]; then
  case "$action" in
    --native-install|--native-external-install-uat|--native-start|--native-stop|--native-doctor|--native-version) ;;
    *) fail 'This local access candidate supports install, start, stop, doctor and version only' ;;
  esac
fi
# Never write or supersede the governed active receipt in candidate mode.
for receipt in "$KAORI_ACTIVE_RELEASE_ENV_FILE" "$KAORI_STATE_DIR/current-image" "$KAORI_STATE_DIR/previous-image"; do
  [[ ! -e "$receipt" && ! -L "$receipt" ]] || fail 'active or previous governed release exists'
done
pending="$KAORI_STATE_DIR/native-install-pending"
qualified="$KAORI_STATE_DIR/native-qualified"
# Physical capture is a separate, non-replayable qualification attempt.
if [[ "$action" != --native-physical-restore-proof ]]; then
  [[ ! -e "$KAORI_STATE_DIR/native-physical-checkpoint-pending" && ! -L "$KAORI_STATE_DIR/native-physical-checkpoint-pending" ]] ||
    fail 'physical checkpoint attempt retained; independent disposition required'
fi
# A checkpoint attempt is a durable stop/reconciliation boundary. No
# ordinary lifecycle action can resume it or start the source.
if [[ "${external_postgres:-false}" = true ]]; then
  for receipt in external-postgres-checkpoint-pending native-recovery-fence; do
    [[ ! -e "$KAORI_STATE_DIR/$receipt" && ! -L "$KAORI_STATE_DIR/$receipt" ]] ||
      fail 'External source fenced or checkpoint incomplete; preserve custody'
  done
fi
workers=(worker registry-security-worker maintenance-worker runtime-worker validation-worker analytics-worker
  reports-worker forecasting-worker resolver-execution-worker resolver-maintenance-worker)
app=(web "${workers[@]}" beat)
infrastructure=(postgres redis secret-store)
if [[ "$external_postgres" = true ]]; then infrastructure=(redis secret-store); fi
if [[ "$fresh_install_uat" = true || "$external_runtime_uat" = true ]]; then
  [[ "$project" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ ]] ||
    fail 'Installation requires a dedicated application instance'
  [[ "$external_runtime_uat" = "$external_postgres" ]] || fail 'Database profile differs'
fi
confirm() {
  [[ -t 0 && -t 1 ]] || fail 'private interactive terminal required'
  if [[ "${fresh_install_authorized:-false}" = true && "${2:-}" = install-intent ]]; then
    return 0
  fi
  local expected="$project" answer
  # Fresh qualification has already validated the dedicated prefix; its short
  # instance name maps to exactly one internal target. Other lifecycle actions
  # continue to require the full target identity.
  if [[ "$fresh_install_uat" = true ]]; then expected="CONFIRM ${project#kaori-app-uat-}"; fi
  printf '%s\nType exactly: %s\n' "$1" "$expected"
  read -r -p 'Confirmation: ' answer || fail 'confirmation interrupted; preserve any target state'
  [[ "$answer" = "$expected" ]] || fail 'target confirmation rejected; preserve any target state; no automatic replay'
}
# Bind non-secret config and candidate release inputs to this qualified source.
profile="$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)"
binding="$project $sha $image $profile"
record() {
  local target="$1" data="$2" tmp
  tmp="$(mktemp "$KAORI_STATE_DIR/.native-receipt.XXXXXX")"
  printf '%s\n' "$data" > "$tmp"
  chmod 600 "$tmp"
  ln -- "$tmp" "$target" || fail 'receipt already exists'
  rm -- "$tmp"
}
require_qualified() {
  [[ ! -e "$KAORI_STATE_DIR/archive-activation-pending" && ! -L "$KAORI_STATE_DIR/archive-activation-pending" ]] || fail 'pending Archive activation; inspect before ordinary lifecycle operations'
  [[ ! -e "$KAORI_STATE_DIR/report-activation-pending" && ! -L "$KAORI_STATE_DIR/report-activation-pending" ]] || fail 'pending Report activation; inspect before any ordinary lifecycle operation'
  [[ ! -e "$KAORI_STATE_DIR/native-upgrade-pending" && ! -L "$KAORI_STATE_DIR/native-upgrade-pending" ]] || fail 'pending upgrade; no ordinary lifecycle action'
  [[ ! -e "$KAORI_STATE_DIR/native-recovery-fence" && ! -L "$KAORI_STATE_DIR/native-recovery-fence" ]] || fail 'source fenced by independent recovery; no activation'
  [[ ! -e "$pending" && ! -L "$pending" && -f "$qualified" && ! -L "$qualified" &&
     "$(stat -c %a:%h "$qualified")" = 600:1 && "$(stat -c %u "$qualified")" = "$(id -u)" ]] ||
    fail 'missing qualification or pending transaction; preserve state'
  read -r recorded_project recorded_sha recorded_image recorded_profile cluster extra < "$qualified"
  [[ "$recorded_project $recorded_sha $recorded_image $recorded_profile" = "$binding" &&
     -z "$extra" && "$cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'qualified release/profile identity mismatch'
  if [[ "$report_active" = true ]]; then
    [[ "$(grep -c "^KAORI_REPORT_NATIVE_CLUSTER_ID=$cluster$" "$KAORI_APP_ENV_FILE")" = 1 ]] || fail 'active Report cluster differs from qualified identity'
  fi
  if [[ "$archive_active" = true ]]; then
    [[ "$(grep -c "^KAORI_ARCHIVE_NATIVE_CLUSTER_ID=$cluster$" "$KAORI_APP_ENV_FILE")" = 1 ]] || fail 'active Archive cluster differs from qualified identity'
  fi
}
native() {
  "${compose[@]}" exec secret-store env BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt bao "$@"
}
native_input() {
  "${compose[@]}" exec -T secret-store env -u BAO_TOKEN -u VAULT_TOKEN BAO_ADDR=https://secret-store:8200 \
    BAO_CACERT=/openbao/config/tls/ca.crt bao "$@"
}
# The native init result never reaches stdout, argv, Docker ENV or a file.
# Display only the five recovery shares to the confirmed independent custodian.
initialize_native_provider() {
  local init_json parsed
  local -a material
  [[ -t 0 && -t 1 && -w /dev/tty ]] || return 1
  init_json=$(native_input operator init -key-shares=5 -key-threshold=3 -format=json) || return 1
  parsed=$(printf '%s' "$init_json" | python3 -c 'import json,re,sys
try:
    data=json.load(sys.stdin)
    shares=data["unseal_keys_b64"]
    root=data["root_token"]
    assert len(shares)==5 and len(set(shares))==5
    assert all(re.fullmatch(r"[A-Za-z0-9+/=]+",s) for s in shares)
    assert re.fullmatch(r"[!-~]{1,4096}",root)
    print(root,*shares,sep="\n")
except Exception:
    raise SystemExit("Native initialization response invalid; preserve target.") from None
') || return 1
  unset init_json
  mapfile -t material < <(printf '%s\n' "$parsed")
  unset parsed
  [[ ${#material[@]} = 6 ]] || return 1
  bootstrap_root="${material[0]}"
  printf 'Independent custody: retain these five unseal shares separately (3 required).\n' > /dev/tty
  printf '%s\n' "${material[@]:1}" > /dev/tty
  local answer
  printf 'Save all five shares independently before confirming. Do not paste shares into the confirmation prompt.\n' >/dev/tty
  while :; do
    read -r -s -p 'Type exactly CUSTODY (input hidden): ' answer </dev/tty || return 1
    printf '\n' >/dev/tty
    if [[ "$answer" = CUSTODY ]]; then break; fi
    printf 'Confirmation did not match. Type CUSTODY only after securely saving the shares.\n' >/dev/tty
  done
  unset answer
  local i
  for i in 1 2 3; do
    printf '{"key":"%s"}' "${material[i]}" | native_input write -format=json sys/unseal - >/dev/null 2>&1 || return 1
  done
  unset material
}

observe() {
  local status rc=0 parsed
  status=$("${compose[@]}" exec -T secret-store env BAO_ADDR=https://secret-store:8200 \
    BAO_CACERT=/openbao/config/tls/ca.crt bao status -format=json 2>/dev/null) || rc=$?
  [[ "$rc" = 0 || "$rc" = 2 ]] || return 1
  parsed="$(python3 -c 'import json,sys
d=json.load(sys.stdin)
assert type(d["initialized"]) is bool and type(d["sealed"]) is bool
print(str(d["initialized"]).lower(),str(d["sealed"]).lower(),d.get("cluster_id") or "-")' <<< "$status")" || return 1
  read -r initialized sealed observed_cluster <<< "$parsed"
}
wait_provider() {
  for _ in {1..30}; do
    if observe; then return 0; fi
    sleep 2
  done
  fail 'provider status unavailable'
}
unseal() {
  local attempt
  wait_provider
  [[ "$initialized" = true ]] || fail 'provider must already be initialized'
  for ((attempt=0; attempt<5; attempt++)); do
    [[ "$sealed" = true ]] || break
    printf 'Enter the next distinct original unseal share in the private terminal.\n'
    native operator unseal || fail 'OpenBao rejected the unseal operation; preserve original custody and inspect provider status before retrying'
    observe || fail 'unseal status unavailable'
  done
  [[ "$initialized" = true && "$sealed" = false &&
     "$observed_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'unseal incomplete; preserve original custody'
}
wait_infra() {
  local service cid state
  local -a health_services=(postgres redis)
  if [[ "$external_postgres" = true ]]; then health_services=(redis); fi
  for service in "${health_services[@]}"; do
    state=
    for _ in {1..60}; do
      cid=$("${compose[@]}" ps -q "$service")
      if [[ -n "$cid" ]]; then
        state="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' "$cid")"
        [[ "$state" = healthy ]] && break
      fi
      sleep 3
    done
    [[ "$state" = healthy ]] || fail "$service did not become healthy"
  done
  "${compose[@]}" exec -T redis sh -ec '
    test "$(REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --raw ping 2>/dev/null)" = PONG
    unauth=$(env -u REDISCLI_AUTH redis-cli --raw ping 2>/dev/null || true)
    case "$unauth" in NOAUTH*) ;; *) exit 1 ;; esac
    wrong=$(REDISCLI_AUTH=invalid-qualification-probe redis-cli --raw ping 2>/dev/null || true)
    case "$wrong" in NOAUTH*|WRONGPASS*) ;; *) exit 1 ;; esac
  ' || fail 'authenticated Redis positive/negative qualification failed'
}
verify_external_redis_binding() {
  local redis_cid
  [[ "$(docker network inspect --format '{{index .Labels "com.docker.compose.project"}}' "$KAORI_NETWORK_NAME")" = "$project" &&
     "$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$KAORI_REDIS_VOLUME")" = "$project" ]] ||
    fail 'external infrastructure resource ownership mismatch'
  redis_cid=$("${compose[@]}" ps -q redis) || fail 'Redis identity inspection failed'
  [[ "$redis_cid" =~ ^[0-9a-f]{12,64}$ &&
     "$(docker inspect --format '{{.Config.Image}}' "$redis_cid")" = "$KAORI_REDIS_IMAGE" &&
     "$(docker inspect --format '{{.Image}}' "$redis_cid")" = "$(docker image inspect --format '{{.Id}}' "$KAORI_REDIS_IMAGE")" &&
     "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$redis_cid")" = "$project" &&
     "$(docker inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$redis_cid")" = "$KAORI_NETWORK_NAME" &&
     "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Type}}:{{.Name}}{{end}}{{end}}' "$redis_cid")" = "volume:$KAORI_REDIS_VOLUME" &&
     "$(docker inspect --format '{{len .HostConfig.PortBindings}}' "$redis_cid")" = 0 ]] ||
    fail 'external Redis image, network or persistence binding differs'
}

# Bounded External phase. Keep fd 8 across the database job, provider
# observation and receipt handoff. Never initialize or publish secrets here.
qualify_external_infrastructure() {
  [[ "$external_postgres" = true && ( "$action" = --native-external-infrastructure || "$action" = --native-external-install-uat ) ]] ||
    fail 'explicit external infrastructure phase required'
  local name observed application_uid authority rechecked config_root="/etc/kaori/targets/$project"
  for name in native-install-pending native-qualified native-upgrade-pending native-recovery-fence \
    host-recovery-intent external-postgres-infrastructure-pending external-postgres-infrastructure-qualified \
    external-postgres-preinit.json external-postgres-provider-pre-init.json external-postgres-provider-post-init.json; do
    [[ ! -e "$KAORI_STATE_DIR/$name" && ! -L "$KAORI_STATE_DIR/$name" ]] ||
      fail 'existing external or native transaction; no automatic replay'
  done
  observed=$(find "$KAORI_NATIVE_STARTUP_DIR" -mindepth 1 -maxdepth 1 -print -quit) ||
    fail 'protected startup directory inspection failed'
  [[ ! -e "$config_root/external-postgres-authority" && ! -L "$config_root/external-postgres-authority" &&
     -z "$observed" ]] ||
    fail 'existing native material; no fresh infrastructure qualification'
  observed=$(docker ps -aq --filter "label=com.docker.compose.project=$project") || fail 'target inspection failed'
  [[ -z "$observed" ]] || fail 'existing target containers'
  observed=$(docker volume ls --format '{{.Name}}') || fail 'volume inspection failed'
  for name in "$KAORI_INSTANCE_VOLUME" "$KAORI_REDIS_VOLUME" "$project-postgres-data"; do
    if grep -Fxq "$name" <<< "$observed"; then fail 'existing target volume'; fi
  done
  observed=$(docker network ls --format '{{.Name}}') || fail 'network inspection failed'
  if grep -Fxq "$KAORI_NETWORK_NAME" <<< "$observed"; then fail 'existing target network'; fi
  application_uid=$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR")
  [[ "$application_uid" =~ ^[1-9][0-9]*$ ]] || fail 'non-root operator identity required'
  confirm 'Qualify External infrastructure only; DBA confirms private single-writer routing and independent custody' install-intent
  local stage_pending="$KAORI_STATE_DIR/external-postgres-infrastructure-pending"
  local stage_qualified="$KAORI_STATE_DIR/external-postgres-infrastructure-qualified"
  record "$stage_pending" "$binding"
  trap 'echo "External infrastructure incomplete; preserve target and pending receipt. No automatic replay." >&2' ERR
  "${compose[@]}" up -d --no-deps --pull never redis
  wait_infra
  verify_external_redis_binding
  authority=$("${external_operator[@]}" run --rm --no-deps --pull never -T native-external-preinit) ||
    fail 'external database pre-init admission failed'
  [[ -n "$authority" && ${#authority} -le 16384 ]] || fail 'external operator authority unavailable'
  "${compose[@]}" up -d --no-deps --pull never secret-store
  wait_provider
  [[ "$initialized" = false && "$sealed" = true ]] || fail 'external provider is not virgin and sealed'
  # OpenBao must still be using a virgin, prepared storage table after startup.
  # This repeats read-only admission, not initialization or data mutation.
  rechecked=$("${external_operator[@]}" run --rm --no-deps --pull never -T native-external-preinit) ||
    fail 'external database admission changed after provider startup'
  [[ "$rechecked" = "$authority" ]] || fail 'external pre-init authority changed'
  unset rechecked
  printf '%s\n' "$authority" | python3 "$SCRIPT_DIR/prepare-native-host.py" \
    --external-authority-phase pre-init --target "$project" --source "$sha" \
    --provider-image "$KAORI_SECRET_STORE_IMAGE" --provider-user "$KAORI_NATIVE_PROVIDER_USER" \
    --application-uid "$application_uid" --lifecycle-lock-fd 8
  unset authority
  # Record a bounded checkpoint, not a qualified installation. Existing
  # External infrastructure must not be replayed or initialized by bundled paths.
  record "$stage_qualified" "$binding"
  rm -- "$stage_pending"
  echo 'NATIVE_EXTERNAL_INFRASTRUCTURE=PASS; virgin provider only; installation not admitted'
}

# Read-only checkpoint continuation guard. No provider initialization,
# publication, migration, service creation or receipt replacement.
revalidate_external_infrastructure() {
  [[ "$external_postgres" = true ]] || fail 'External profile required'
  local name receipt observed authority application_uid config_root="/etc/kaori/targets/$project"
  for name in native-install-pending native-qualified native-upgrade-pending native-recovery-fence \
    host-recovery-intent external-postgres-infrastructure-pending external-postgres-provider-post-init.json \
    external-postgres-bootstrap-qualified; do
    [[ ! -e "$KAORI_STATE_DIR/$name" && ! -L "$KAORI_STATE_DIR/$name" ]] ||
      fail 'existing or pending transaction; no automatic continuation'
  done
  receipt="$KAORI_STATE_DIR/external-postgres-infrastructure-qualified"
  [[ -f "$receipt" && ! -L "$receipt" && "$(stat -c %u:%a:%h "$receipt")" = 0:600:1 &&
     "$(cat -- "$receipt")" = "$binding" ]] || fail 'external infrastructure checkpoint differs'
  observed=$(find "$KAORI_NATIVE_STARTUP_DIR" -mindepth 1 -maxdepth 1 -print -quit) ||
    fail 'protected startup directory inspection failed'
  [[ -z "$observed" && ! -e "$config_root/external-postgres-authority" &&
     ! -L "$config_root/external-postgres-authority" ]] || fail 'existing native material'
  observed=$(docker ps -a --filter "label=com.docker.compose.project=$project" \
    --format '{{.Label "com.docker.compose.service"}}' | sort) || fail 'target inspection failed'
  [[ "$observed" = "$(printf '%s\n' redis secret-store)" ]] ||
    fail 'unexpected target container set'
  observed=$(docker volume ls --format '{{.Name}}') || fail 'volume inspection failed'
  for name in "$KAORI_INSTANCE_VOLUME" "$project-postgres-data"; do
    if grep -Fxq "$name" <<< "$observed"; then fail 'unexpected target volume'; fi
  done
  wait_infra
  verify_external_redis_binding
  wait_provider
  [[ "$initialized" = false && "$sealed" = true && "$observed_cluster" = - ]] ||
    fail 'provider is not virgin and sealed'
  authority=$("${external_operator[@]}" run --rm --no-deps --pull never -T native-external-preinit) ||
    fail 'external database re-admission failed'
  [[ -n "$authority" && ${#authority} -le 16384 ]] || fail 'external operator authority unavailable'
  application_uid=$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR")
  [[ "$application_uid" =~ ^[1-9][0-9]*$ ]] || fail 'non-root operator identity required'
  printf '%s\n' "$authority" | python3 "$SCRIPT_DIR/prepare-native-host.py" \
    --external-authority-phase recheck-pre-init --target "$project" --source "$sha" \
    --provider-image "$KAORI_SECRET_STORE_IMAGE" --provider-user "$KAORI_NATIVE_PROVIDER_USER" \
    --application-uid "$application_uid" --lifecycle-lock-fd 8
  unset authority
  echo 'NATIVE_EXTERNAL_INFRASTRUCTURE_REVALIDATED=PASS; no initialization or state change'
}

if [[ "$action" = --native-external-infrastructure ]]; then
  qualify_external_infrastructure
  exit 0
fi
if [[ "$action" = --native-external-revalidate ]]; then
  revalidate_external_infrastructure
  exit 0
fi

# Keep privileged operator-only Proxy services scoped to the current lifecycle.
native_proxy_service=''
proxy_compose=("${compose[@]}")
if [[ "$external_postgres" = true ]]; then proxy_compose=("${external_registration[@]}"); fi
cleanup_native_proxy() {
  local status=$?
  trap - EXIT
  if [[ -n "$native_proxy_service" ]] && ! "${proxy_compose[@]}" stop "$native_proxy_service"; then
    printf 'Native Proxy cleanup failed; inspect the isolated target before retrying.\n' >&2
    if (( status == 0 )); then status=1; fi
  fi
  exit "$status"
}
start_native_proxy() {
  [[ -z "$native_proxy_service" ]] || return 1
  case "$1" in native-registration-proxy|native-checkpoint-proxy) ;; *) return 1 ;; esac
  native_proxy_service="$1"
  trap cleanup_native_proxy EXIT
  "${proxy_compose[@]}" up -d --no-deps --pull never "$native_proxy_service"
}
stop_native_proxy() {
  [[ "$native_proxy_service" = "$1" ]] || return 1
  "${proxy_compose[@]}" stop "$native_proxy_service"
  native_proxy_service=''
  trap - EXIT
}

# Source candidate for the complete privileged bootstrap phase. This does
# not admit normal services or replace the independent recovery workflow.
bootstrap_external_candidate() {
  local application_uid registration_result retirement_result attempt matched=false
  revalidate_external_infrastructure
  confirm 'External bootstrap qualification only; confirm independent recovery custody and DBA single-writer fencing' install-intent
  printf 'Independent recovery-share custody required. Never record this terminal.\n'
  if [[ "$fresh_install_authorized" != true ]]; then
    read -r -p 'Type INITIALIZE to confirm independent custody: ' answer
    [[ "$answer" = INITIALIZE ]] || fail 'native initialization not confirmed'
  fi
  record "$pending" "$binding"
  trap 'echo "External bootstrap incomplete; preserve target and pending receipt. Independent recovery required; no automatic replay." >&2' ERR
  initialize_native_provider || fail 'native initial bootstrap interrupted; use independent recovery custody'
  observe && [[ "$initialized" = true && "$sealed" = false &&
    "$observed_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'native initialization or unseal not verified'
  cluster="$observed_cluster"
  application_uid=$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR")
  python3 "$SCRIPT_DIR/prepare-native-host.py" \
    --external-authority-phase post-init --target "$project" --source "$sha" \
    --provider-image "$KAORI_SECRET_STORE_IMAGE" --provider-user "$KAORI_NATIVE_PROVIDER_USER" \
    --application-uid "$application_uid" --lifecycle-lock-fd 8
  printf '%s\n' "$bootstrap_root" | "${external_operator[@]}" run --rm --no-deps --pull never -T \
    native-external-startup-provision --server-external-provision "$cluster" "$sha" --proxy-installer-stdin
  "${external_operator[@]}" run --rm --no-deps --pull never -T native-external-migrate --external "$cluster" "$sha"
  "${external_admin[@]}" run --rm --no-deps --pull never native-external-first-admin external-first-admin "$cluster" "$sha"
  "${external_admin[@]}" run --rm --no-deps --pull never -T native-external-first-admin external-runtime-verify "$cluster" "$sha"
  # All five startup scopes must match the independently enrolled checkpoint
  # certificate Proxy, before registration can retire the installer root.
  local -a refs=(FLASK_OPENBAO_VERSION=1 INTEGRATION_OPENBAO_VERSION=1 RESOLVER_OPENBAO_VERSION=1
    DATABASE_OPENBAO_VERSION=1 REDIS_OPENBAO_VERSION=1)
  start_native_proxy native-checkpoint-proxy
  for attempt in {1..30}; do
    if "${external_registration[@]}" run --rm --no-deps --pull never -T native-external-startup-proxy-compare \
      --server-external-proxy-compare "$cluster" "$sha" "${refs[@]}"; then matched=true; break; fi
    sleep 2
  done
  [[ "$matched" = true ]] || fail 'External checkpoint equivalence not verified'
  stop_native_proxy native-checkpoint-proxy
  # Shared #5968 helpers are supplied only by the combined candidate.
  # No dispatch until the independent operator and runtime gates qualify.
  independent_recovery_before_retirement
  printf '%s\n' "$bootstrap_root" | "${external_registration[@]}" run --rm --no-deps --pull never -T \
    native-external-registration-enroll external-registration "$cluster" "$sha" enroll
  start_native_proxy native-registration-proxy
  matched=false
  for attempt in {1..30}; do
    if "${external_registration[@]}" run --rm --no-deps --pull never -T native-external-registration-proxy-job \
      external-registration "$cluster" "$sha" observe >/dev/null 2>&1; then matched=true; break; fi
    sleep 2
  done
  [[ "$matched" = true ]] || fail 'External registration Proxy unavailable'
  retirement_result=$(printf '%s\n' "$bootstrap_root" | "${external_registration[@]}" run --rm --no-deps --pull never -T \
    native-external-registration-proxy-job external-registration "$cluster" "$sha" register)
  unset bootstrap_root
  grep -Fxq 'ROOT_TOKEN_RETIREMENT=PASS' <<< "$retirement_result" &&
    grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$retirement_result" ||
    fail 'External registration or root retirement evidence missing'
  registration_result=$("${external_registration[@]}" run --rm --no-deps --pull never -T \
    native-external-registration-proxy-job external-registration "$cluster" "$sha" verify)
  grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$registration_result" ||
    fail 'External registration read-back failed'
  stop_native_proxy native-registration-proxy
  independent_recovery_after_retirement "$retirement_result"
  "${external_admin[@]}" run --rm --no-deps --pull never -T native-external-first-admin external-runtime-verify "$cluster" "$sha"
  record "$KAORI_STATE_DIR/external-postgres-bootstrap-qualified" "$binding $cluster"
  # Keep the pending binding until the runtime and all consumers converge.
  [[ "$external_runtime_uat" = true && "$fresh_install_uat" = true ]] ||
    fail 'External bootstrap activation fenced pending independent recovery and integrated qualification'
  echo 'NATIVE_EXTERNAL_BOOTSTRAP=PASS; runtime verification pending'
}

# Do not expose a mutating continuation while independent native recovery
# (#5968) is not yet integrated. The complete ordered source candidate is
# retained for integrated review, not callable by normal lifecycle dispatch.
if [[ "$action" = --native-external-bootstrap ]]; then
  fail 'External bootstrap activation fenced pending independent recovery and integrated qualification'
fi

wait_registration_proxy() {
  local attempt
  for attempt in {1..30}; do
    if "${compose[@]}" run --rm --no-deps --pull never -T native-registration-proxy-job flask --app run:app verify-secret-store --registration-proxy-cluster-id "$cluster" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  fail 'native registration Proxy not qualified'
}
verify_registration() {
  start_native_proxy native-registration-proxy
  if [[ "$external_postgres" = true ]]; then
    local attempt ready=false
    for attempt in {1..30}; do
      if "${external_registration[@]}" run --rm --no-deps --pull never -T native-external-registration-proxy-job \
        external-registration "$cluster" "$sha" observe >/dev/null 2>&1; then
        ready=true; break
      fi
      sleep 2
    done
    [[ "$ready" = true ]] || fail 'External registration Proxy unavailable'
    registration_result=$("${external_registration[@]}" run --rm --no-deps --pull never -T native-external-registration-proxy-job \
      external-registration "$cluster" "$sha" verify) || fail 'External registration verification failed'
    grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$registration_result" || fail 'native registration required'
    stop_native_proxy native-registration-proxy
    cli_evidence 'Application service identity verified' "$registration_result"
    return
  fi
  wait_registration_proxy
  registration_result=$("${compose[@]}" run --rm --no-deps --pull never -T native-registration-proxy-job \
    flask --app run:app verify-internal-openbao-registration --cluster-id "$cluster") || fail 'registration verification failed'
  grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$registration_result" || fail 'native registration required'
  stop_native_proxy native-registration-proxy
  cli_evidence 'Application service identity verified' "$registration_result"
}
compare_startup_material() {
  [[ "${1:-}" = native_proxy ]] || grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "${registration_result:-}" || fail 'native registration required'
  start_native_proxy native-checkpoint-proxy
  local attempt comparison
  for attempt in {1..30}; do
    if comparison=$("${compose[@]}" run --rm --no-deps --pull never -T native-startup-proxy-compare --server-proxy-compare "$cluster" "${refs[@]}"); then
      stop_native_proxy native-checkpoint-proxy
      cli_evidence 'Protected startup configuration verified' "$comparison"
      return 0
    fi
    printf '%s\n' "$comparison"
    sleep 2
  done
  fail 'native checkpoint Proxy comparison failed'
}
# Shared Edge owns publication. Only the permanent Cloud frontend may retain
# its exact published network attachment during ordinary lifecycle operations.
verify_service_network_identity() {
  local service="$1" cid="$2" network expected_networks aliases
  network="$(docker inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$cid")" ||
    fail "network inspection failed: $service"
  [[ "$network" = "$KAORI_NETWORK_NAME" ]] && return 0
  if [[ "$project" = kaori-app-cloud && "$service" = web && "$KAORI_NETWORK_NAME" != edge-public ]]; then
    case "$action" in
      --native-start|--native-stop|--native-doctor|--native-cloud-upgrade-preflight|--native-cloud-upgrade|--native-cloud-stable-capture-internal)
        expected_networks="$(printf '%s\n' "$KAORI_NETWORK_NAME" edge-public | LC_ALL=C sort)"
        if [[ "$(printf '%s\n' "$network" | LC_ALL=C sort)" = "$expected_networks" ]]; then
          aliases="$(docker inspect --format '{{range (index .NetworkSettings.Networks "edge-public").Aliases}}{{println .}}{{end}}' "$cid")" ||
            fail 'Cloud edge alias inspection failed'
          grep -Fxq kaori-web <<< "$aliases" || fail 'Cloud edge alias mismatch'
          return 0
        fi ;;
    esac
  fi
  fail "unexpected network: $service"
}
verify_container_identity() {
  local service cid expected
  for service in "${infrastructure[@]}" "${app[@]}"; do
    cid=$("${compose[@]}" ps -a -q "$service")
    [[ "$cid" =~ ^[0-9a-f]{12,64}$ ]] || fail "missing or duplicate container: $service"
    case "$service" in
      postgres) expected="$KAORI_POSTGRES_IMAGE" ;;
      redis) expected="$KAORI_REDIS_IMAGE" ;;
      secret-store) expected="$KAORI_SECRET_STORE_IMAGE" ;;
      *) expected="$image" ;;
    esac
    [[ "$(docker inspect --format '{{.Config.Image}}' "$cid")" = "$expected" &&
       "$(docker inspect --format '{{.Image}}' "$cid")" = "$(docker image inspect --format '{{.Id}}' "$expected")" &&
       "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$cid")" = "$project" ]] ||
      fail "container identity mismatch: $service"
    verify_service_network_identity "$service" "$cid"
  done
  # Named persistence must be the actual mounted storage, not merely an
  # independently existing volume bearing the same project label.
  local service_volume service_mount
  local -a persistent_services=(postgres redis) persistent_volumes=("$KAORI_INSTANCE_VOLUME" "${KAORI_POSTGRES_VOLUME:-}" "$KAORI_REDIS_VOLUME")
  if [[ "$external_postgres" = true ]]; then
    persistent_services=(redis)
    persistent_volumes=("$KAORI_INSTANCE_VOLUME" "$KAORI_REDIS_VOLUME")
  fi
  for service in "${persistent_services[@]}" "${app[@]}"; do
    cid=$("${compose[@]}" ps -a -q "$service")
    case "$service" in
      postgres) service_volume="$KAORI_POSTGRES_VOLUME"; service_mount=/var/lib/postgresql/data ;;
      redis) service_volume="$KAORI_REDIS_VOLUME"; service_mount=/data ;;
      *) service_volume="$KAORI_INSTANCE_VOLUME"; service_mount=/app/instance ;;
    esac
    [[ "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "'"$service_mount"'"}}{{.Type}}:{{.Name}}{{end}}{{end}}' "$cid")" = "volume:$service_volume" ]] ||
      fail "persistent mount identity mismatch: $service"
  done
  local volume
  for volume in "${persistent_volumes[@]}"; do
    [[ "$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$volume")" = "$project" ]] ||
      fail 'volume ownership mismatch'
  done
  [[ "$(docker network inspect --format '{{index .Labels "com.docker.compose.project"}}' "$KAORI_NETWORK_NAME")" = "$project" ]] ||
    fail 'network ownership mismatch'
}
verify_active_report_consumers() {
  [[ "$report_active" = true ]] || return 0
  local service
  for service in web maintenance-worker reports-worker; do
    "${compose[@]}" exec -T "$service" flask --app run:app report-credentials-store --action "$1" ||
      fail "active Report consumer verification failed: $service"
  done
  echo "NATIVE_REPORT_CONSUMERS=PASS 3/3 ($1)"
}
verify_active_archive_consumers() {
  [[ "$archive_active" = true ]] || return 0
  local service
  for service in web maintenance-worker; do
    "${compose[@]}" exec -T "$service" flask --app run:app archive-credentials-store --action "$1" ||
      fail "active Archive consumer verification failed: $service"
  done
  echo "NATIVE_ARCHIVE_CONSUMERS=PASS 2/2 ($1)"
}
verify_before_beat() {
  local attempt
  local -a verify_args=(--native-before-beat "${identity[@]}")
  if [[ "$external_postgres" = true ]]; then verify_args=(--external-native-before-beat "${identity[@]}" "$cluster"); fi
  for attempt in {1..12}; do
    if bash "$SCRIPT_DIR/verify.sh" "${verify_args[@]}"; then
      verify_active_report_consumers verify-active
      verify_active_archive_consumers verify-active
      verify_database_report_consumers
      return 0
    fi
    sleep 3
  done
  fail 'worker/web admission incomplete; Beat remains stopped'
}
verify_all() {
  [[ "$observed_cluster" = "$cluster" && "$sealed" = false ]] || fail 'provider identity or seal mismatch'
  if [[ "$external_postgres" = true ]]; then
    wait_infra
    verify_external_redis_binding
    verify_registration
    bash "$SCRIPT_DIR/verify.sh" --external-native-candidate "${identity[@]}" "$cluster"
  else
    "${compose[@]}" run --rm --no-deps --pull never -T native-storage verify
    verify_registration
    bash "$SCRIPT_DIR/verify.sh" --native-candidate "${identity[@]}"
  fi
  verify_active_report_consumers verify-runtime
  verify_active_archive_consumers verify-runtime
  verify_database_report_consumers
}
check_virgin() {
  [[ ! -e "$pending" && ! -L "$pending" && ! -e "$qualified" && ! -L "$qualified" ]] ||
    fail 'existing qualification or partial attempt; no automatic replay'
  [[ "${KAORI_BUNDLED_FRESH_BOOTSTRAP:-}" = true && "${KAORI_BUNDLED_SCHEMA_CUTOVER:-false}" = false ]] ||
    fail 'explicit virgin bootstrap required; no existing cutover'
  [[ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" &&
     -z "$(find "$KAORI_NATIVE_STARTUP_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]] ||
    fail 'existing containers or startup material'
  for resource in "$KAORI_INSTANCE_VOLUME" "$KAORI_POSTGRES_VOLUME" "$KAORI_REDIS_VOLUME"; do
    if docker volume inspect "$resource" >/dev/null 2>&1; then fail 'existing target volume'; fi
  done
  if docker network inspect "$KAORI_NETWORK_NAME" >/dev/null 2>&1; then fail 'existing target network'; fi
  for prefix in FLASK INTEGRATION RESOLVER DATABASE REDIS; do
    [[ "$(grep -c "^${prefix}_OPENBAO_VERSION=1$" "$KAORI_NATIVE_STARTUP_ENV_FILE")" = 1 &&
       "$(grep -c "^${prefix}_OPENBAO_VERSION=" "$KAORI_NATIVE_STARTUP_ENV_FILE")" = 1 ]] ||
      fail 'fresh provisioning requires exact version 1 selectors'
  done
}
drain() {
  # Human confirms external writers are fenced before web/Beat are stopped.
  "${compose[@]}" stop web beat
  "${compose[@]}" exec -T worker python -c '
from celery_worker import celery_app
i=celery_app.control.inspect(timeout=10)
r=[i.active(),i.reserved(),i.scheduled()]
assert all(isinstance(x,dict) and len(x)==10 and all(v==[] for v in x.values()) for x in r)
assert all(set(x)==set(r[0]) for x in r)
print("NATIVE_WORKER_DRAIN=PASS 10/10")
' || fail 'workers not drained; web/Beat remain stopped'
  assert_broker_empty
  "${compose[@]}" stop "${workers[@]}"
  # Recheck after worker shutdown: late requeue and Redis visibility-timeout
  # bookkeeping are not safe to discard from the paired checkpoint.
  assert_broker_empty
}
assert_broker_empty() {
  "${compose[@]}" exec -T redis sh -ec '
    export REDISCLI_AUTH="$REDIS_PASSWORD"
    n=$(redis-cli --raw -n 1 EVAL '"'"'local n=0; for _,k in ipairs(redis.call("KEYS","*")) do local t=redis.call("TYPE",k).ok; if t=="list" then n=n+redis.call("LLEN",k) elseif t=="hash" and string.sub(k,-7)=="unacked" then n=n+redis.call("HLEN",k) elseif t=="zset" and string.sub(k,-13)=="unacked_index" then n=n+redis.call("ZCARD",k) end end; return n'"'"' 0)
    test "$n" = 0
  ' || fail 'broker has ready or unacknowledged messages; no purge'
}
source "$SCRIPT_DIR/native-report-candidate.sh"
source "$SCRIPT_DIR/native-archive-candidate.sh"
source "$SCRIPT_DIR/native-ldap-candidate.sh"
source "$SCRIPT_DIR/native-recovery.sh"

# Source-only capture continuation. No public dispatch until combined QA.
capture_external_checkpoint_candidate() {
  local destination="$1" receipt certificate_evidence inventory registration_result
  local -a fingerprints refs=(FLASK_OPENBAO_VERSION=1 INTEGRATION_OPENBAO_VERSION=1
    RESOLVER_OPENBAO_VERSION=1 DATABASE_OPENBAO_VERSION=1 REDIS_OPENBAO_VERSION=1)
  [[ "$external_postgres" = true && "$destination" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$destination" != "$project" && ${#destination} -le 63 ]] || fail 'External checkpoint target differs'
  [[ "$report_active" = false && "$archive_active" = false ]] || fail 'External checkpoint requires Local storage'
  receipt="$KAORI_STATE_DIR/external-postgres-bootstrap-qualified"
  private_checkpoint_file "$receipt"
  observe && [[ "$initialized" = true && "$sealed" = false &&
     "$observed_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'External checkpoint provider unavailable'
  cluster="$observed_cluster"
  [[ "$(cat "$receipt")" = "$binding $cluster" ]] || fail 'External bootstrap evidence differs'
  for receipt in external-postgres-checkpoint-pending native-recovery-fence external-postgres-paired-checkpoint.json \
    external-postgres-dba-backup.json external-postgres-instance.tar native-install-pending native-qualified \
    native-upgrade-pending report-activation-pending archive-activation-pending; do
    [[ ! -e "$KAORI_STATE_DIR/$receipt" && ! -L "$KAORI_STATE_DIR/$receipt" ]] ||
      fail 'External checkpoint already attempted or source transition incomplete'
  done
  inventory=$(docker ps --filter "label=com.docker.compose.project=$project" --format '{{.Label "com.docker.compose.service"}}' | sort) ||
    fail 'External source inventory unavailable'
  [[ "$inventory" = "$(printf '%s\n' redis secret-store)" ]] || fail 'External checkpoint requires stopped application writers'
  verify_external_redis_binding
  python3 "$SCRIPT_DIR/prepare-native-host.py" --external-authority-phase recheck-recovery \
    --target "$project" --source "$sha" --provider-image "$KAORI_SECRET_STORE_IMAGE" \
    --provider-user "$KAORI_NATIVE_PROVIDER_USER" --application-uid "$(stat -c %u "$KAORI_NATIVE_STARTUP_DIR")" --lifecycle-lock-fd 8
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-recovery-database-admission "$cluster" "$sha"
  certificate_evidence=$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER") ||
    fail 'External checkpoint certificate custody unqualified'
  read -r -a fingerprints <<< "$certificate_evidence"
  [[ ${#fingerprints[@]} = 2 ]] || fail 'External checkpoint requires two certificate fingerprints'
  start_native_proxy native-registration-proxy
  registration_result=$("${external_registration[@]}" run --rm --no-deps --pull never -T \
    native-external-registration-proxy-job external-registration "$cluster" "$sha" verify) ||
    fail 'External checkpoint registration verification failed'
  grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$registration_result" || fail 'Native registration required'
  stop_native_proxy native-registration-proxy
  start_native_proxy native-checkpoint-proxy
  "${external_registration[@]}" run --rm --no-deps --pull never -T native-external-startup-proxy-compare \
    --server-external-proxy-compare "$cluster" "$sha" "${refs[@]}"
  stop_native_proxy native-checkpoint-proxy
  confirm 'Stop source for paired DBA backup; confirm independent source-write exclusion and destination'
  record "$KAORI_STATE_DIR/external-postgres-checkpoint-pending" "$binding $cluster $destination $certificate_evidence"
  "${compose[@]}" stop secret-store redis
  inventory=$(docker ps -q --filter "label=com.docker.compose.project=$project") || fail 'External source inventory unavailable'
  [[ -z "$inventory" ]] || fail 'External source not stopped'
  [[ "$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$KAORI_INSTANCE_VOLUME")" = "$project" ]] ||
    fail 'External instance volume ownership differs'
  (set -o noclobber; instance_archive > "$KAORI_STATE_DIR/external-postgres-instance.tar")
  validate_instance_archive "$KAORI_STATE_DIR/external-postgres-instance.tar"
  confirm 'Confirm DBA paired backup complete and independently approved metadata delivered to protected source state'
  [[ "$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER")" = "$certificate_evidence" ]] ||
    fail 'External checkpoint certificate custody changed'
  python3 "$SCRIPT_DIR/prepare-native-host.py" --external-checkpoint-commit \
    --project "$project" --target "$destination" --source "$sha" --application-image "$image" \
    --provider-image "$KAORI_SECRET_STORE_IMAGE" --redis-image "$KAORI_REDIS_IMAGE" \
    --certificate-fingerprints "${fingerprints[@]}" --lifecycle-lock-fd 8
  # Preserve the pending receipt as a permanent source stop boundary.
  echo 'EXTERNAL_PAIRED_CHECKPOINT=RECORDED; source fenced; runtime admission not granted'
}
# Undispatched External target archive continuation. The recovery orchestrator
# must already hold both lifecycle locks and admit the restored provider.
restore_external_instance_candidate() {
  local original_project="$1" checkpoint_digest="$2" original_state archive
  local -a host_phase
  [[ "$external_postgres" = true && "$report_active" = false && "$archive_active" = false &&
     "$original_project" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$original_project" != "$project" && ${#original_project} -le 63 &&
     "$checkpoint_digest" =~ ^[0-9a-f]{64}$ ]] || fail 'External instance recovery identity differs'
  original_state="/var/lib/kaori/targets/$original_project/deploy-state"
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$original_state/native-lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || fail 'External instance recovery locks unavailable'
  [[ "$KAORI_INSTANCE_VOLUME" = "$project-instance" ]] || fail 'External instance volume selector differs'
  archive="$original_state/external-postgres-instance.tar"
  private_checkpoint_file "$archive"
  verify_external_redis_binding
  confirm 'Restore original instance archive only into a virgin target; DBA pair and source-write fence independently approved'
  host_phase=(--source-project "$original_project" --target "$project" --source "$sha"
    --application-image "$image" --provider-image "$KAORI_SECRET_STORE_IMAGE"
    --redis-image "$KAORI_REDIS_IMAGE" --checkpoint-sha256 "$checkpoint_digest"
    --lifecycle-lock-fd 8 --source-lock-fd 9)
  python3 "$SCRIPT_DIR/prepare-native-host.py" --external-instance-restore-phase attempt "${host_phase[@]}" ||
    fail 'External instance restore attempt not admitted'
  prepare_native_restore_instance_volume
  restore_native_instance_archive "$archive"
  verify_external_redis_binding
  python3 "$SCRIPT_DIR/prepare-native-host.py" --external-instance-restore-phase complete "${host_phase[@]}" ||
    fail 'External instance restore read-back incomplete; preserve target'
  echo 'EXTERNAL_INSTANCE_RESTORE=RECORDED; authority and runtime admission pending'
}

# Internal continuation only; no public recovery dispatch. The existing
# paired DBA restore and committed instance read-back precede SQL admission.
admit_external_recovery_authority_candidate() {
  local original_project="$1" checkpoint_digest="$2" original_state candidate sql_evidence
  local -a host_phase
  [[ "$external_postgres" = true && "$original_project" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$original_project" != "$project" && ${#original_project} -le 63 &&
     "$checkpoint_digest" =~ ^[0-9a-f]{64}$ ]] || fail 'External recovery authority identity differs'
  original_state="/var/lib/kaori/targets/$original_project/deploy-state"
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$original_state/native-lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || fail 'External recovery authority locks unavailable'
  verify_external_redis_binding
  observe && [[ "$initialized" = true && "$sealed" = false &&
     "$observed_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'External restored provider unavailable'
  cluster="$observed_cluster"
  host_phase=(--source-project "$original_project" --target "$project" --source "$sha"
    --application-image "$image" --provider-image "$KAORI_SECRET_STORE_IMAGE"
    --redis-image "$KAORI_REDIS_IMAGE" --checkpoint-sha256 "$checkpoint_digest"
    --lifecycle-lock-fd 8 --source-lock-fd 9)
  candidate=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-recovery-authority-phase candidate "${host_phase[@]}") ||
    fail 'External recovery authority candidate unavailable'
  sql_evidence=$(printf '%s' "$candidate" | "${external_recovery_candidate[@]}" run --rm --no-deps --pull never -T \
    native-external-recovery-candidate external-recovery-candidate-admission "$cluster" "$sha") ||
    fail 'External restored SQL admission rejected'
  verify_external_redis_binding
  printf '%s' "$sql_evidence" | python3 "$SCRIPT_DIR/prepare-native-host.py" \
    --external-recovery-authority-phase publish "${host_phase[@]}" ||
    fail 'External recovery authority publication incomplete; preserve target'
  echo 'EXTERNAL_RECOVERY_AUTHORITY=RECORDED; independent quorum and runtime admission pending'
}

# Undispatched continuation; the existing quorum operator owns secret custody.
recover_external_startup_candidate() (
  set +x
  set +a
  local original_project="$1" checkpoint_digest="$2" original_state authority attempted recovered
  local -a host_phase refs=(FLASK_OPENBAO_VERSION=1 INTEGRATION_OPENBAO_VERSION=1
    RESOLVER_OPENBAO_VERSION=1 DATABASE_OPENBAO_VERSION=1 REDIS_OPENBAO_VERSION=1)
  [[ "$external_postgres" = true && "$original_project" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$original_project" != "$project" && ${#original_project} -le 63 &&
     "$checkpoint_digest" =~ ^[0-9a-f]{64}$ && -t 0 && -t 1 ]] ||
    fail 'External startup recovery requires private isolated target'
  original_state="/var/lib/kaori/targets/$original_project/deploy-state"
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$original_state/native-lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || fail 'External startup recovery locks unavailable'
  verify_external_redis_binding
  observe && [[ "$initialized" = true && "$sealed" = false &&
     "$observed_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'External restored provider unavailable'
  cluster="$observed_cluster"
  independent_recovery_model
  assert_no_writers
  host_phase=(--source-project "$original_project" --target "$project" --source "$sha"
    --application-image "$image" --provider-image "$KAORI_SECRET_STORE_IMAGE"
    --redis-image "$KAORI_REDIS_IMAGE" --checkpoint-sha256 "$checkpoint_digest"
    --lifecycle-lock-fd 8 --source-lock-fd 9)
  authority=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-material-phase recheck "${host_phase[@]}") ||
    fail 'Committed External recovery authority differs'
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-committed-recovery-admission "$cluster" "$sha" || fail 'External recovery SQL re-admission failed'
  confirm 'Recover exact startup material through independent quorum; preserve source fence and DBA custody'
  attempted=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-material-phase attempt "${host_phase[@]}") ||
    fail 'External startup recovery attempt not admitted'
  [[ "$attempted" = "$authority" ]] || fail 'External recovery authority changed'
  "${external_startup_recovery[@]}" run --rm --no-deps --pull never native-external-startup-recover \
    recover-external-startup "$cluster" "$sha" "${refs[@]}" ||
    fail 'External independent material recovery incomplete; preserve attempt and output'
  verify_external_redis_binding
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-committed-recovery-admission "$cluster" "$sha" || fail 'External post-recovery SQL re-admission failed'
  recovered=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-material-phase complete "${host_phase[@]}") ||
    fail 'External startup recovery evidence incomplete'
  [[ "$recovered" = "$authority" ]] || fail 'External recovery authority changed'
  echo 'EXTERNAL_STARTUP_MATERIAL=RECORDED; certificate and registration admission pending'
  fail 'External recovery runtime fenced pending certificate and registration qualification'
)

# Positive-only read-back; caller holds both locks and owns the receipt.
verify_external_recovery_proxies() {
  local registration_result
  local -a recovery_registration_model=("${external_registration[@]}" --profile external-recovery-registration)
  start_native_proxy native-registration-proxy || fail 'External registration Proxy unavailable'
  local registration_matched=false i
  for i in {1..30}; do
    if registration_result=$("${recovery_registration_model[@]}" run --rm --no-deps --pull never -T \
      native-external-recovery-registration-verify external-recovery-registration-verify "$cluster" "$sha") &&
      grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$registration_result"; then
      registration_matched=true
      break
    fi
    sleep 2
  done
  [[ "$registration_matched" = true ]] || fail 'External restored registration verification failed'
  grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$registration_result" || fail 'Native registration required'
  stop_native_proxy native-registration-proxy || fail 'External registration Proxy cleanup failed'
  start_native_proxy native-checkpoint-proxy || fail 'External checkpoint Proxy unavailable'
  local matched=false
  for i in {1..30}; do
    if "${external_registration[@]}" run --rm --no-deps --pull never -T native-external-startup-proxy-compare \
      --server-external-recovery-proxy-compare "$cluster" "$sha" "${refs[@]}"; then matched=true; break; fi
    sleep 2
  done
  [[ "$matched" = true ]] || fail 'External restored material comparison failed'
  stop_native_proxy native-checkpoint-proxy || fail 'External checkpoint Proxy cleanup failed'
}

# Source-only continuation. No public dispatch or negative-proof claim.
recover_external_certificates_candidate() (
  set +x
  set +a
  local original_project="$1" checkpoint_digest="$2" original_state plan observed replacement registration_result
  local -a host_phase fingerprints refs=(FLASK_OPENBAO_VERSION=1 INTEGRATION_OPENBAO_VERSION=1
    RESOLVER_OPENBAO_VERSION=1 DATABASE_OPENBAO_VERSION=1 REDIS_OPENBAO_VERSION=1)
  [[ "$external_postgres" = true && "$original_project" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$original_project" != "$project" && ${#original_project} -le 63 &&
     "$checkpoint_digest" =~ ^[0-9a-f]{64}$ && -t 0 && -t 1 ]] ||
    fail 'External certificate recovery requires private isolated target'
  original_state="/var/lib/kaori/targets/$original_project/deploy-state"
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$original_state/native-lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || fail 'External certificate recovery locks unavailable'
  observe && [[ "$initialized" = true && "$sealed" = false &&
     "$observed_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'External restored provider unavailable'
  cluster="$observed_cluster"
  independent_recovery_model
  assert_no_writers
  verify_external_redis_binding
  replacement=$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER") ||
    fail 'External replacement certificate custody differs'
  read -r -a fingerprints <<< "$replacement"
  [[ ${#fingerprints[@]} = 2 ]] || fail 'External replacement fingerprints differ'
  host_phase=(--source-project "$original_project" --target "$project" --source "$sha"
    --application-image "$image" --provider-image "$KAORI_SECRET_STORE_IMAGE"
    --redis-image "$KAORI_REDIS_IMAGE" --checkpoint-sha256 "$checkpoint_digest"
    --lifecycle-lock-fd 8 --source-lock-fd 9 --replacement "${fingerprints[@]}")
  plan=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-certificate-phase plan "${host_phase[@]}") ||
    fail 'External certificate recovery plan unavailable'
  read -r -a fingerprints <<< "$plan"
  [[ ${#fingerprints[@]} = 4 ]] || fail 'External certificate plan differs'
  local original_fingerprints scope old_leaf negative_attempt negative_complete
  original_fingerprints=$(native_proxy_fingerprints "/etc/kaori/targets/$original_project" "$KAORI_NATIVE_PROVIDER_USER") ||
    fail 'Original source certificate custody unavailable'
  [[ "$original_fingerprints" = "${fingerprints[0]} ${fingerprints[1]}" ]] || fail 'Original leaf fingerprint differs'
  for scope in checkpoint registration; do
    old_leaf="/etc/kaori/targets/$original_project/proxy-identities/$scope/client.crt"
    openssl verify -purpose sslclient -CAfile "/etc/kaori/targets/$project/secret-store/tls/client-ca.crt" \
      -no-CApath -no-CAstore "$old_leaf" >/dev/null 2>&1 || fail 'Original leaf not admitted by target TLS trust'
  done
  [[ -z "${KAORI_NEGATIVE_SOURCE_PROJECT:-}" ]] || fail 'Ambient negative custody selector refused'
  export KAORI_NEGATIVE_SOURCE_PROJECT="$original_project"
  recovery_operator+=(-f "$SCRIPT_DIR/secret-store/compose.native-recovery-certificates.yml"
    -f "$SCRIPT_DIR/secret-store/compose.native-recovery-negative.yml")
  local services volumes
  "${recovery_operator[@]}" config --quiet || fail 'certificate recovery model unavailable'
  services=$("${recovery_operator[@]}" config --services) &&
    volumes=$("${recovery_operator[@]}" config --volumes) || fail 'certificate model inventory unavailable'
  [[ "$services" = native-recovery-operator && -z "$volumes" ]] || fail 'certificate model differs'
  local -a recovery_registration_model=("${external_registration[@]}" --profile external-recovery-registration)
  "${recovery_registration_model[@]}" config --quiet || fail 'External recovery registration model unavailable'
  services=$("${recovery_registration_model[@]}" config --services | sort) &&
    volumes=$("${recovery_registration_model[@]}" config --volumes) || fail 'External recovery registration inventory unavailable'
  [[ "$services" = "$(printf '%s\n' native-checkpoint-proxy native-external-first-admin native-external-migrate native-external-preinit native-external-recovery-registration-verify native-external-registration-enroll native-external-registration-proxy-job native-external-startup-provision native-external-startup-proxy-compare native-registration-proxy)" &&
     "$volumes" = kaori_production_instance ]] || fail 'External recovery registration model differs'
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-committed-recovery-admission "$cluster" "$sha" || fail 'External certificate SQL re-admission failed'
  confirm 'Authorize original and replacement private leaf custody for one independent negative proof; preserve source and DBA custody'
  observed=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-certificate-phase attempt "${host_phase[@]}") ||
    fail 'External certificate attempt not admitted'
  [[ "$observed" = "$plan" ]] || fail 'External certificate plan changed'
  negative_attempt=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-negative-credential-phase attempt "${host_phase[@]}") ||
    fail 'External negative credential attempt not admitted'
  [[ "$negative_attempt" =~ ^[0-9a-f]{64}$ ]] || fail 'External negative credential attempt digest differs'
  "${recovery_operator[@]}" run --rm --no-deps --pull never native-recovery-operator \
    recover-certificates-negative "$cluster" "${fingerprints[@]}" || fail 'External negative credential proof incomplete; preserve attempt'
  [[ "$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER")" = "$replacement" ]] ||
    fail 'External replacement custody changed'
  observed=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-certificate-phase complete "${host_phase[@]}") ||
    fail 'External certificate evidence incomplete'
  [[ "$observed" = "$plan" ]] || fail 'External certificate plan changed'
  negative_complete=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-negative-credential-phase complete "${host_phase[@]}") ||
    fail 'External negative credential completion incomplete'
  [[ "$negative_complete" = "$negative_attempt" ]] || fail 'External negative credential digest differs'
  unset KAORI_NEGATIVE_SOURCE_PROJECT
  verify_external_recovery_proxies
  verify_external_redis_binding
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-committed-recovery-admission "$cluster" "$sha" || fail 'External post-Proxy SQL re-admission failed'
  [[ "$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER")" = "$replacement" ]] ||
    fail 'External replacement custody changed'
  observed=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-certificate-phase proxy-verified "${host_phase[@]}") ||
    fail 'External Proxy evidence incomplete'
  [[ "$observed" = "$plan" ]] || fail 'External certificate plan changed'
  echo 'EXTERNAL_CERTIFICATE_PROXY=RECORDED; positive verification only'
  fail 'External recovery runtime fenced pending restart continuity and final runtime admission'
)

# Internal pre-writer verification; host_phase and both locks belong to continuity caller.
verify_external_runtime_candidate() {
  local before after services volumes
  local -a runtime_preflight=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
    --project-name "$project" --profile external-recovery-runtime-preflight
    -f "$SCRIPT_DIR/secret-store/compose.external-postgres-operator.yml")
  "${runtime_preflight[@]}" config --quiet || fail 'External runtime preflight model unavailable'
  services=$("${runtime_preflight[@]}" config --services) &&
    volumes=$("${runtime_preflight[@]}" config --volumes) || fail 'External runtime preflight inventory unavailable'
  [[ "$services" = native-external-runtime-preflight && -z "$volumes" ]] ||
    fail 'External runtime preflight inventory differs'
  before=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-runtime-candidate-binding "${host_phase[@]}") ||
    fail 'External runtime pre-writer evidence unavailable'
  [[ "$before" =~ ^[0-9a-f]{64}$ ]] || fail 'External runtime candidate binding differs'
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-committed-recovery-admission "$cluster" "$sha" || fail 'External pre-writer SQL admission failed'
  "${runtime_preflight[@]}" run --rm --no-deps --pull never -T native-external-runtime-preflight \
    external-recovery-runtime-preflight "$cluster" "$sha" || fail 'External runtime material admission failed'
  verify_external_redis_binding
  after=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-runtime-candidate-binding "${host_phase[@]}") ||
    fail 'External runtime pre-writer evidence changed'
  [[ "$after" = "$before" ]] || fail 'External runtime pre-writer binding drift'
  echo 'EXTERNAL_RUNTIME_CANDIDATE=VERIFIED; read-only pre-writer evidence only'
}

# Source-only continuity; never admits normal runtime, even after positive checks.
recover_external_continuity_candidate() (
  set +x
  set +a
  local original_project="$1" checkpoint_digest="$2" original_state before observed replacement
  local -a host_phase fingerprints refs=(FLASK_OPENBAO_VERSION=1 INTEGRATION_OPENBAO_VERSION=1
    RESOLVER_OPENBAO_VERSION=1 DATABASE_OPENBAO_VERSION=1 REDIS_OPENBAO_VERSION=1)
  [[ "$external_postgres" = true && "$original_project" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$original_project" != "$project" && ${#original_project} -le 63 &&
     "$checkpoint_digest" =~ ^[0-9a-f]{64}$ && -t 0 && -t 1 ]] ||
    fail 'External continuity requires private isolated target'
  original_state="/var/lib/kaori/targets/$original_project/deploy-state"
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$original_state/native-lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || fail 'External continuity locks unavailable'
  observe && [[ "$initialized" = true && "$sealed" = false &&
     "$observed_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'External restored provider unavailable'
  cluster="$observed_cluster"
  independent_recovery_model
  assert_no_writers
  verify_external_redis_binding
  replacement=$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER") ||
    fail 'External replacement custody differs'
  read -r -a fingerprints <<< "$replacement"
  [[ ${#fingerprints[@]} = 2 ]] || fail 'External replacement fingerprints differ'
  host_phase=(--source-project "$original_project" --target "$project" --source "$sha"
    --application-image "$image" --provider-image "$KAORI_SECRET_STORE_IMAGE"
    --redis-image "$KAORI_REDIS_IMAGE" --checkpoint-sha256 "$checkpoint_digest"
    --lifecycle-lock-fd 8 --source-lock-fd 9 --replacement "${fingerprints[@]}")
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-committed-recovery-admission "$cluster" "$sha" || fail 'External pre-restart SQL admission failed'
  confirm 'Stop and start the same restored provider; preserve source fence and independent custody'
  before=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-continuity-phase attempt "${host_phase[@]}") ||
    fail 'External continuity attempt not admitted'
  [[ "$before" =~ ^[0-9a-f]{64}$ && "$(independent_restore_provider_id)" = "$before" ]] ||
    fail 'External provider restart identity differs'
  "${compose[@]}" stop secret-store || fail 'External provider stop failed'
  [[ "$(docker inspect --format '{{.State.Running}}' "$before")" = false ]] ||
    fail 'External provider stop not observed'
  "${compose[@]}" start secret-store || fail 'External provider start failed'
  wait_provider
  [[ "$(independent_restore_provider_id)" = "$before" && "$initialized" = true && "$sealed" = true ]] ||
    fail 'External restart not sealed or container changed'
  unseal
  [[ "$observed_cluster" = "$cluster" ]] || fail 'External restarted cluster differs'
  independent_recovery_model
  observed=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-continuity-phase restarted "${host_phase[@]}") ||
    fail 'External restart witness rejected'
  [[ "$observed" = "$before" ]] || fail 'External restarted container differs'
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-committed-recovery-admission "$cluster" "$sha" || fail 'External post-restart SQL admission failed'
  independent_recovery_proof
  verify_external_recovery_proxies
  verify_external_redis_binding
  "${external_recovery[@]}" run --rm --no-deps --pull never -T native-external-recovery-admission \
    external-committed-recovery-admission "$cluster" "$sha" || fail 'External final SQL admission failed'
  [[ "$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER")" = "$replacement" ]] ||
    fail 'External replacement custody changed'
  observed=$(python3 "$SCRIPT_DIR/prepare-native-host.py" --external-continuity-phase complete "${host_phase[@]}") ||
    fail 'External continuity evidence incomplete'
  [[ "$observed" = "$before" ]] || fail 'External continuity container differs'
  echo 'EXTERNAL_PROVIDER_CONTINUITY=RECORDED; positive continuity only'
  verify_external_runtime_candidate
  fail 'External recovery runtime fenced pending final runtime admission and integrated qualification'
)

source "$SCRIPT_DIR/native-physical-checkpoint.sh"
source "$SCRIPT_DIR/native-upgrade.sh"
source "$SCRIPT_DIR/native-resume-install.sh"
# Database-selected candidate is intentionally one bounded trial. Do not
# admit ordinary restart, backup/restore, upgrade or provider mutations.
if [[ "$report_database_profile" = true ]]; then
  case "$action" in
    --native-report-database-rollback|--native-doctor|--native-stop) ;;
    *) fail 'database Report candidate lifecycle limited to retained-reader rollback, doctor and stop' ;;
  esac
fi
case "$action" in
  --native-external-install-uat)
    [[ "$external_runtime_uat" = true && "$fresh_install_uat" = true && "$external_postgres" = true ]] ||
      fail 'Explicit new External database installation required'
    confirm 'Install a new application instance using external PostgreSQL; existing deployments remain unchanged' install-intent
    qualify_external_infrastructure
    bootstrap_external_candidate
    select_external_runtime_model "$cluster"
    "${compose[@]}" up -d --no-deps --pull never --wait web "${workers[@]}"
    verify_before_beat
    "${compose[@]}" up -d --no-deps --pull never beat
    verify_container_identity
    verify_all
    record "$qualified" "$binding $cluster"
    rm -- "$pending"
    cli_evidence 'Application services installed; verify first login and scheduled execution' 'NATIVE_EXTERNAL_INSTALL=PASS; human login and scheduled execution still required'
    ;;
  --native-resume-install) resume_pending_install ;;
  --native-finalize-install) finalize_pending_cloud_install ;;
  --native-report-publish) publish_native_report_candidate ;;
  --native-report-verify) verify_native_report_candidate ;;
  --native-report-stage) stage_native_report_activation ;;
  --native-report-database-prepare) prepare_report_database_checkpoint ;;
  --native-report-database-check-prepared) check_report_database_prepared ;;
  --native-report-database-activate) transition_report_database_candidate s3-write ;;
  --native-report-database-rollback) transition_report_database_candidate local-write-retain-s3 ;;
  --native-report-activate) activate_native_report ;;
  --native-archive-publish) publish_native_archive_candidate ;;
  --native-archive-verify) verify_native_archive_candidate ;;
  --native-archive-activate) activate_native_archive ;;
  --native-ldap-publish) run_native_ldap_candidate publish ;;
  --native-ldap-verify) run_native_ldap_candidate verify-candidate ;;
  --native-backup) capture_native_checkpoint ;;
  --native-physical-checkpoint-qualification) capture_native_physical_checkpoint_candidate ;;
  --native-physical-restore-proof) verify_native_physical_restore_candidate ;;
  --native-restore|--native-restore-qualification) restore_native_checkpoint ;;
  --native-resume) resume_native_checkpoint ;;
  --native-cloud-upgrade-preflight) preflight_native_cloud_upgrade ;;
  --native-cloud-upgrade) upgrade_native_cloud_candidate ;;
  --native-upgrade) upgrade_native_candidate ;;
  --native-rollback) restore_native_checkpoint ;;
  --native-stop-failed-upgrade) stop_failed_native_upgrade ;;
  --native-install)
    # The ordinary action remains fenced. The explicit isolated UAT action
    # executes the same lifecycle with independent proof before activation.
    [[ "$fresh_install_uat" = true || "$fresh_install_cloud" = true ]] ||
      fail 'Bundled install activation fenced pending independent recovery and integrated qualification'
    [[ "$report_active" = false && "$archive_active" = false ]] || fail 'virgin install must use Local Report and Archive profiles'
    [[ ! -e "$KAORI_STATE_DIR/host-recovery-intent" && ! -L "$KAORI_STATE_DIR/host-recovery-intent" ]] || fail 'recovery-prepared target cannot initialize a new provider'
    check_virgin
    confirm 'Install a new application instance with bundled PostgreSQL; existing deployments remain unchanged' install-intent
    python3 "$ROOT_DIR/scripts/verify_environment_contract.py" --fresh-storage-env "$KAORI_APP_ENV_FILE" ||
      fail 'fresh application storage ENV not qualified'
    confirm 'Initialize a genuinely virgin isolated target; external writers excluded and independent recovery custody prepared' install-intent
    record "$pending" "$binding"
    trap 'echo "Native install incomplete; preserve target and pending receipt. No automatic replay." >&2' ERR
    cli_status INFO 'Starting PostgreSQL and Redis.'
    "${compose[@]}" up -d --no-deps --pull never postgres redis
    wait_infra
    "${compose[@]}" run --rm --no-deps --pull never -T native-db-roles
    "${compose[@]}" run --rm --no-deps --pull never native-storage prepare
    "${compose[@]}" up -d --no-deps --pull never secret-store
    wait_provider
    [[ "$initialized" = false && "$sealed" = true ]] || fail 'expected virgin uninitialized provider'
    cli_status ACTION 'Prepare independent recovery custody. Never record this terminal.'
    if [[ "$fresh_install_authorized" != true ]]; then
      read -r -p 'Type INITIALIZE to confirm independent custody: ' answer
      [[ "$answer" = INITIALIZE ]] || fail 'native initialization not confirmed'
    fi
    initialize_native_provider || fail 'native initial bootstrap interrupted; use independent recovery custody'
    observe && [[ "$initialized" = true && "$sealed" = false &&
      "$observed_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || fail 'native initialization or unseal not verified'
    cluster="$observed_cluster"
    printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps --pull never -T native-startup-provision --server-provision "$cluster" --proxy-installer-stdin
    "${compose[@]}" run --rm --no-deps --pull never -T validate
    "${compose[@]}" run --rm --no-deps --pull never -T migrate
    "${compose[@]}" run --rm --no-deps --pull never db-bootstrap-admin
    "${compose[@]}" run --rm --no-deps --pull never -T db-verify
    # Verify native checkpoint access before retiring the initial root.
    version_refs
    compare_startup_material native_proxy
    independent_recovery_before_retirement
    start_native_proxy native-registration-proxy
    printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps --pull never -T native-registration-proxy-job \
      flask --app run:app bootstrap-secret-store --apply --cluster-id "$cluster" --installer-stdin --enroll-native-proxy
    wait_registration_proxy
    retirement_result=$(printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps --pull never -T native-registration-proxy-job \
      flask --app run:app bootstrap-secret-store --apply --cluster-id "$cluster" --installer-stdin --native-proxy)
    unset bootstrap_root
    grep -Fxq 'ROOT_TOKEN_RETIREMENT=PASS' <<< "$retirement_result" &&
      grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$retirement_result" ||
      fail 'Bundled registration or root retirement evidence missing'
    stop_native_proxy native-registration-proxy
    echo 'OPTIONAL_STATIC_CREDENTIAL_ENROLLMENT=NOT_REQUIRED; UI configuration remains separately qualified'
    verify_registration
    independent_recovery_after_retirement "$retirement_result"
    "${compose[@]}" up -d --no-deps --pull never --wait web "${workers[@]}"
    verify_before_beat
    "${compose[@]}" up -d --no-deps --pull never beat
    verify_container_identity
    verify_all
    record "$qualified" "$binding $cluster"
    rm -- "$pending"
    if [[ "$fresh_install_cloud" = true ]]; then
      cli_evidence 'Cloud application installed privately; Shared Edge publication requires separate acceptance' 'NATIVE_CLOUD_INSTALL=PASS; private runtime only; no active release receipt or public activation'
    else
      cli_evidence 'Application services installed; verify first login and scheduled execution' 'NATIVE_SERVER_INSTALL=PASS; isolated qualification only; human login and scheduled execution still required'
    fi
    ;;
  --native-start)
    require_qualified
    if [[ "$external_postgres" = true ]]; then select_external_runtime_model "$cluster"; fi
    verify_container_identity
    [[ -z "$(docker ps -q --filter "label=com.docker.compose.project=$project")" ]] || fail 'start requires fully stopped target'
    confirm 'Start the exact stopped qualified target without recreation'
    invalidate_latest_checkpoint
    if [[ "$external_postgres" = true ]]; then
      "${compose[@]}" start redis
    else
      "${compose[@]}" start postgres redis
    fi
    wait_infra
    "${compose[@]}" start secret-store
    unseal
    [[ "$observed_cluster" = "$cluster" ]] || fail 'provider identity mismatch'
    if [[ "$external_postgres" = true ]]; then
      verify_external_redis_binding
      verify_registration
      "${external_admin[@]}" run --rm --no-deps --pull never -T native-external-first-admin external-runtime-verify "$cluster" "$sha"
    else
      "${compose[@]}" run --rm --no-deps --pull never -T native-storage verify
      verify_registration
      "${compose[@]}" run --rm --no-deps --pull never -T db-verify
    fi
    "${compose[@]}" start web "${workers[@]}"
    # Wait for actual web and worker startup before final verification.
    for _ in {1..30}; do
      if [[ -n "${KAORI_LOCAL_WEB_PORT:-}" ]]; then
        if "${compose[@]}" exec -T web python -c 'import ssl,urllib.request; urllib.request.urlopen("https://localhost:5000/health/ready",context=ssl.create_default_context(cafile="/run/kaori/local-web-tls/ca.crt"),timeout=5).read()' >/dev/null 2>&1; then break; fi
      elif "${compose[@]}" exec -T web python -c 'import urllib.request; urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:5000/health/ready",headers={"Host":"localhost"}),timeout=5).read()' >/dev/null 2>&1; then break; fi
      sleep 3
    done
    verify_before_beat
    "${compose[@]}" start beat
    verify_all
    cli_evidence 'Application services started; existing release selection unchanged' 'NATIVE_SERVER_START=PASS; no release activation'
    echo 'CREDENTIAL_DURABILITY=NOT_ADMITTED'
    ;;
  --native-stop)
    require_qualified
    if [[ "$external_postgres" = true ]]; then select_external_runtime_model "$cluster"; fi
    verify_container_identity
    confirm 'Stop qualified target; external writers fenced and broker ready to drain'
    drain
    "${compose[@]}" stop secret-store
    if [[ "$external_postgres" = true ]]; then
      "${compose[@]}" stop redis
    else
      "${compose[@]}" stop postgres redis
    fi
    [[ -z "$(docker ps -q --filter "label=com.docker.compose.project=$project")" ]] || fail 'target still has running containers'
    cli_evidence 'Application services stopped' 'NATIVE_SERVER_STOP=PASS'
    ;;
  --native-cloud-stable-observe)
    require_qualified
    observe_native_cloud_stable_runtime "${stable_observe_args[@]}" ||
      fail 'stable runtime observation rejected; independent disposition required'
    ;;
  --native-version)
    require_qualified
    printf 'INSTALLED_RELEASE=v%s\nSOURCE_SHA=%s\nIMAGE=%s\n' "$APP_VERSION" "$APP_BUILD_SHA" "$KAORI_IMAGE"
    ;;
  --native-doctor)
    require_qualified
    if [[ "$external_postgres" = true ]]; then select_external_runtime_model "$cluster"; fi
    observe || fail 'provider status unavailable'
    # Doctor uses existing verification; no storage provisioning or app recreation.
    verify_container_identity
    verify_all
    if [[ -n "$doctor_source" ]]; then
      printf 'NATIVE_CLOUD_DOCTOR_HOST_SOURCE=PASS; installed=%s; reviewed=%s\n' "$sha" "$doctor_source"
    fi
    cli_evidence 'Application health checks completed; scheduled execution requires verification' 'NATIVE_SERVER_DOCTOR=PASS; actual scheduled execution is separate evidence'
    echo 'CREDENTIAL_DURABILITY=NOT_ADMITTED; core readiness is not lifetime evidence'
    ;;
  *) fail 'unsupported lifecycle action' ;;
esac
