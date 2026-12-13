#!/bin/bash
# Root-installed first-party delivery entrypoint; stdin is data, not shell.
set +x
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root
unset BASH_ENV ENV CDPATH DOCKER_HOST DOCKER_CONTEXT DOCKER_TLS_VERIFY COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_PROFILES COMPOSE_ENV_FILES
[[ $# -eq 0 && "$EUID" -eq 0 ]] || { echo 'Fixed root delivery entrypoint required.' >&2; exit 1; }
IFS= read -r operation
IFS= read -r request_source
IFS= read -r request_image
IFS= read -r request_version
extra=''
if IFS= read -r extra || [[ -n "$extra" ]]; then
  echo 'Unexpected delivery request data.' >&2
  exit 1
fi
case "$operation" in
  deploy|observe)
    [[ "$request_source" =~ ^[0-9a-f]{40}$ &&
       "$request_image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
       "$request_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ ]] || exit 1
    ;;
  publish)
    [[ -z "$request_version" ]] || exit 1
    if [[ -n "$request_source$request_image" ]]; then
      [[ "$request_source" =~ ^[0-9a-f]{40}$ &&
         "$request_image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ ]] || exit 1
    fi
    ;;
  *) echo 'Unsupported delivery operation.' >&2; exit 1 ;;
esac

# Release-bound observation only: no stable activation or provider mutation.
# Called under the same private qualification checks and lock as publication.
native_observe_qualified() {
  local service cid image_id runtime_version history candidate proof_hash parent_hash extra
  local derived physical captured_digest system_id network old_sha old_image old_project old_profile old_cluster
  for candidate in native-physical-checkpoint-captured native-physical-restore-proof-attempted \
    native-physical-restore-proof-verified native-physical-recovery-pointer native-physical-recovery-lineage; do
    [[ ! -e "$state_root/$candidate" && ! -L "$state_root/$candidate" ]] || exit 1
  done
  [[ "$(grep -Fxc "APP_VERSION=${request_version#v}" "$state_root/candidate-release.env")" = 1 ]] ||
    { echo 'BLOCK: native RC runtime version differs from accepted candidate.' >&2; exit 1; }
  [[ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$qualified_image")" = "$qualified_sha" &&
     "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "$qualified_image")" = "$request_version" ]] ||
    { echo 'BLOCK: native RC OCI identity differs.' >&2; exit 1; }
  image_id=$(docker image inspect --format '{{.Id}}' "$qualified_image")
  [[ "$image_id" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
  for service in web worker registry-security-worker maintenance-worker runtime-worker \
    validation-worker analytics-worker reports-worker forecasting-worker \
    resolver-execution-worker resolver-maintenance-worker beat; do
    cid=$(docker ps -q --filter "label=com.docker.compose.project=kaori-app-cloud" \
      --filter "label=com.docker.compose.service=$service")
    [[ "$cid" =~ ^[0-9a-f]{12,64}$ &&
       "$(docker inspect --format '{{.State.Status}}' "$cid")" = running &&
       "$(docker inspect --format '{{.Config.Image}}' "$cid")" = "$qualified_image" &&
       "$(docker inspect --format '{{.Image}}' "$cid")" = "$image_id" ]] ||
      { echo "BLOCK: native RC service identity differs: $service" >&2; exit 1; }
    runtime_version=$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$cid" |
      grep '^APP_VERSION=')
    [[ "$runtime_version" = "APP_VERSION=${request_version#v}" ]] ||
      { echo "BLOCK: native RC service version differs: $service" >&2; exit 1; }
    [[ "$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$cid" |
      grep '^APP_BUILD_SHA=')" = "APP_BUILD_SHA=$qualified_sha" ]] ||
      { echo "BLOCK: native RC service source differs: $service" >&2; exit 1; }
    network=$(docker inspect --format '{{range $name, $_ := .NetworkSettings.Networks}}{{println $name}}{{end}}' "$cid" |
      sed '/^$/d' | LC_ALL=C sort)
    if [[ "$service" = web ]]; then
      [[ "$network" = kaori-app-cloud || "$network" = "$(printf 'edge-public\nkaori-app-cloud')" ]] || exit 1
      [[ "$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid")" = healthy ]] || exit 1
    else
      [[ "$network" = kaori-app-cloud ]] || exit 1
    fi
  done
  for service in postgres redis secret-store; do
    cid=$(docker ps -q --filter 'label=com.docker.compose.project=kaori-app-cloud' \
      --filter "label=com.docker.compose.service=$service")
    [[ "$cid" =~ ^[0-9a-f]{12,64}$ &&
       "$(docker inspect --format '{{.State.Status}}' "$cid")" = running &&
       "$(docker inspect --format '{{json .NetworkSettings.Ports}}' "$cid")" != *HostPort* ]] || exit 1
    network=$(docker inspect --format '{{range $name, $_ := .NetworkSettings.Networks}}{{println $name}}{{end}}' "$cid" |
      sed '/^$/d' | LC_ALL=C sort)
    [[ "$network" = kaori-app-cloud ]] || exit 1
    if [[ "$service" != secret-store ]]; then
      [[ "$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid")" = healthy ]] || exit 1
    fi
  done
  # Locate exactly one committed native transition, not a legacy rollback receipt.
  history=''
  for candidate in "$state_root"/native-cloud-upgrade-history-*; do
    [[ -d "$candidate" && ! -L "$candidate" &&
       "$(stat -c %u:%a "$candidate")" = 0:700 ]] || continue
    private_file "$candidate/completed" || continue
    private_file "$candidate/new-qualification" || continue
    cmp -s "$candidate/completed" "$state_root/native-qualified" || continue
    cmp -s "$candidate/new-qualification" "$state_root/native-qualified" || exit 1
    [[ -z "$history" ]] || exit 1
    history="$candidate"
  done
  [[ -n "$history" ]] ||
    { echo 'BLOCK: committed native transition evidence unavailable.' >&2; exit 1; }
  for candidate in previous-qualification previous-release.env transition native-upgrade-pending \
    native-physical-checkpoint-pending native-physical-checkpoint-captured \
    native-physical-restore-proof-attempted native-physical-restore-proof-verified \
    native-physical-recovery-pointer native-physical-recovery-lineage; do
    private_file "$history/$candidate" || exit 1
  done
  read -r old_project old_sha old_image old_profile old_cluster extra < "$history/previous-qualification"
  [[ -z "$extra" && "$old_project" = kaori-app-cloud && "$old_sha" =~ ^[0-9a-f]{40}$ &&
     "$old_image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
     "$old_profile" =~ ^[0-9a-f]{64}$ && "$old_cluster" = "$qualified_cluster" &&
     "$(grep -Fxc "APP_BUILD_SHA=$old_sha" "$history/previous-release.env")" = 1 &&
     "$(grep -Fxc "KAORI_IMAGE=$old_image" "$history/previous-release.env")" = 1 &&
     "$(cat "$history/transition")" = "$old_sha $old_image $qualified_sha $qualified_image $qualified_cluster" &&
     "$(cat "$history/native-upgrade-pending")" = "$qualified_sha $qualified_image $qualified_cluster" ]] || exit 1
  read -r parent_hash proof_hash extra < "$history/native-physical-recovery-lineage"
  [[ -z "$extra" && "$parent_hash" =~ ^[0-9a-f]{64}$ &&
     "$proof_hash" =~ ^[0-9a-f]{64}$ &&
     "$history" = "$state_root/native-cloud-upgrade-history-$proof_hash" ]] || exit 1
  derived=$(cat "$history/native-physical-recovery-pointer")
  read -r physical captured_digest extra < "$history/native-physical-checkpoint-captured"
  [[ -z "$extra" && "$captured_digest" = "$parent_hash" &&
     "$physical" = /var/lib/kaori/targets/kaori-app-cloud/backups/physical-candidate.* &&
     "$derived" = /var/lib/kaori/targets/kaori-app-cloud/backups/physical-recovery.* ]] || exit 1
  for candidate in "$physical" "$derived"; do
    [[ "$candidate" = /var/lib/kaori/targets/kaori-app-cloud/backups/physical-* &&
       -d "$candidate" && ! -L "$candidate" &&
       "$(readlink -f "$candidate")" = "$candidate" &&
       "$(stat -c %u:%a "$candidate")" = 0:700 ]] || exit 1
    private_file "$candidate/SHA256SUMS" || exit 1
  done
  [[ "$(sha256sum "$physical/SHA256SUMS" | cut -d ' ' -f1)" = "$parent_hash" &&
     "$(sha256sum "$derived/SHA256SUMS" | cut -d ' ' -f1)" = "$proof_hash" ]] || exit 1
  read -r captured_digest system_id extra < "$history/native-physical-restore-proof-verified"
  [[ -z "$extra" && "$captured_digest" = "$parent_hash" && "$system_id" =~ ^[0-9]+$ &&
     "$(cat "$history/native-physical-restore-proof-attempted")" = "$parent_hash $system_id" &&
     "$(cat "$history/native-physical-checkpoint-pending")" = "$(cat "$history/previous-qualification") $system_id" ]] || exit 1
  (cd "$physical"; sha256sum -c --status SHA256SUMS) || exit 1
  (cd "$derived"; sha256sum -c --status SHA256SUMS) || exit 1
  # This is a read-only receipt and runtime snapshot, not independent recovery.
  printf '%s\n' 'NATIVE_RC_OBSERVATION=PASS; STABLE_CONVERGENCE=REQUIRED'
  printf '%s\n' 'LIMIT: independent recovery, stable runtime convergence and production acceptance remain required.'
  return 3
}

native_deploy() {
requested_sha="$request_source"
requested_image="$request_image"
requested_version="$request_version"
set -Eeuo pipefail
umask 077
config=/etc/kaori/targets/kaori-app-cloud
state=/var/lib/kaori/targets/kaori-app-cloud/deploy-state
root=/opt/kaori/targets/kaori-app-cloud
for parent in /etc /etc/kaori /etc/kaori/targets "$config" \
  /var/lib /var/lib/kaori /var/lib/kaori/targets /var/lib/kaori/targets/kaori-app-cloud "$state" \
  /opt /opt/kaori /opt/kaori/targets "$root"; do
  [[ -d "$parent" && ! -L "$parent" && "$(stat -c %u "$parent")" = 0 ]] || exit 1
  permissions="$(stat -c %a "$parent")"
  (( (8#$permissions & 022) == 0 )) || exit 1
done
private_file() {
  [[ -f "$1" && ! -L "$1" && "$(readlink -f -- "$1")" = "$1" &&
     "$(stat -c %u:%a:%h "$1")" = 0:600:1 && -s "$1" ]]
}
for file in "$config/deploy.env" "$config/native-cloud-upgrade-admission" \
  "$state/candidate-release.env" "$state/native-qualified"; do
  private_file "$file" || { echo 'Native recovery/upgrade admission or installed receipt missing.' >&2; exit 1; }
done
for marker in native-install-pending native-upgrade-pending native-recovery-fence native-stable-transition-pending \
  native-physical-checkpoint-pending native-upgrade-transition archive-activation-pending report-activation-pending; do
  [[ ! -e "$state/$marker" && ! -L "$state/$marker" ]] || { echo 'Incomplete native transition; independent disposition required.' >&2; exit 1; }
done
[[ "$requested_sha" =~ ^[0-9a-f]{40}$ &&
   "$requested_image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
   "$requested_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ ]] || exit 1
read_receipt() {
  local key="$1" line
  [[ "$(grep -c "^$key=" "$state/candidate-release.env")" = 1 ]] || exit 1
  line=$(grep "^$key=" "$state/candidate-release.env")
  printf '%s\n' "${line#*=}"
}
installed_image=$(read_receipt KAORI_IMAGE)
installed_sha=$(read_receipt APP_BUILD_SHA)
installed_version="v$(read_receipt APP_VERSION)"
[[ "$installed_image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
   "$installed_sha" =~ ^[0-9a-f]{40}$ &&
   "$installed_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ ]] || exit 1
# Refuse stale dispatch independently of the runner's earlier admission.
[[ "$(git ls-remote --refs https://github.com/OXY7O/KAORI.git refs/heads/kaori/staging | cut -f1)" = "$requested_sha" ]] ||
  { echo 'Staging advanced; refusing native delivery.' >&2; exit 1; }
# Reuse the RC publisher's versioned Cosign container. Do not
# install host packages, mount the Docker socket, forward registry
# credentials, or share recovery custody with the verifier.
for tool in git jq docker; do command -v "$tool" >/dev/null || exit 1; done
cosign_image=ghcr.io/sigstore/cosign/cosign:v3.1.3
docker pull "$cosign_image" >/dev/null
cosign_id=$(docker image inspect --format '{{.Id}}' "$cosign_image")
[[ "$cosign_id" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
verify_rc_attestation() {
  docker run --rm --pull never --user 0:0 --cap-drop ALL \
    --security-opt no-new-privileges:true "$cosign_id" verify-attestation "$@"
}
identity=https://github.com/OXY7O/KAORI/.github/workflows/publish-staging-image.yml@refs/heads/kaori/staging
verify_rc_attestation --certificate-identity "$identity" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com --type spdxjson \
  "$requested_image" >/dev/null
verify_rc_attestation --certificate-identity "$identity" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com --type slsaprovenance1 \
  "$requested_image" |
  jq -r '.payload' |
  while IFS= read -r payload; do printf '%s' "$payload" | base64 -d; printf '\n'; done |
  jq -s -e --arg sha "$requested_sha" --arg tag "$requested_version" '
    any(.[]; .predicateType == "https://slsa.dev/provenance/v1"
      and .predicate.buildDefinition.externalParameters.candidateTag == $tag
      and any(.predicate.buildDefinition.resolvedDependencies[]?; .digest.gitCommit == $sha))
  ' >/dev/null
releases="$root/releases"
if [[ ! -e "$releases" && ! -L "$releases" ]]; then mkdir -m 700 -- "$releases"; fi
[[ -d "$releases" && ! -L "$releases" && "$(stat -c %u:%a "$releases")" = 0:700 ]] || exit 1
release="$releases/$requested_sha"
if [[ ! -e "$release" && ! -L "$release" ]]; then
  scratch=$(mktemp -d "$releases/.checkout.XXXXXXXX")
  trap 'rm -rf -- "$scratch"' EXIT
  git -C "$scratch" init -q
  git -C "$scratch" fetch --no-tags https://github.com/OXY7O/KAORI.git \
    "refs/tags/$requested_version:refs/tags/$requested_version"
  [[ "$(git -C "$scratch" rev-parse "refs/tags/$requested_version^{commit}")" = "$requested_sha" ]] || exit 1
  # Tracked source is public; non-root container users need read access to bind mounts.
  # Keep the private checkout root, Git metadata and all host custody unchanged.
  (umask 022; git -C "$scratch" -c core.hooksPath=/dev/null checkout --detach "$requested_sha")
  mv -T -- "$scratch" "$release"
  trap - EXIT
fi
[[ -d "$release" && ! -L "$release" && "$(stat -c %u:%a "$release")" = 0:700 &&
   "$(git -C "$release" rev-parse HEAD)" = "$requested_sha" &&
   "$(git -C "$release" rev-parse "refs/tags/$requested_version^{commit}")" = "$requested_sha" &&
   -z "$(git -C "$release" status --porcelain --untracked-files=all)" ]] || exit 1
# An existing checkout may not be writable by a non-root identity.
[[ -z "$(find "$release" -xdev \( -type f -o -type d \) \( ! -uid 0 -o -perm /022 \) -print -quit)" ]] ||
  { echo 'Untrusted native release checkout.' >&2; exit 1; }
cmp -s /usr/local/sbin/kaori-cloud-delivery "$release/deploy/server/native-cloud-delivery.sh" ||
  { echo 'Reviewed host delivery adapter update required.' >&2; exit 1; }
docker pull "$requested_image"
export KAORI_DEPLOY_ENV_FILE="$config/deploy.env"
if [[ "$installed_sha $installed_image $installed_version" = "$requested_sha $requested_image $requested_version" ]]; then
  bash "$release/deploy/server/deploy.sh" --native-doctor \
    "$installed_image" "$installed_sha" "$installed_version"
else
  bash "$release/deploy/server/deploy.sh" --native-cloud-upgrade \
    "$installed_image" "$installed_sha" "$installed_version" \
    "$requested_image" "$requested_sha" "$requested_version"
fi
}

native_publish() {
expected_source="$request_source"
expected_image="$request_image"
set -Eeuo pipefail
config_root=/etc/kaori/targets/kaori-app-cloud
state_root=/var/lib/kaori/targets/kaori-app-cloud/deploy-state
for parent in /etc /etc/kaori /etc/kaori/targets "$config_root" \
  /var/lib /var/lib/kaori /var/lib/kaori/targets /var/lib/kaori/targets/kaori-app-cloud "$state_root"; do
  [[ -d "$parent" && ! -L "$parent" && "$(stat -c %u "$parent")" = 0 ]] || exit 1
  permissions="$(stat -c %a "$parent")"
  (( (8#$permissions & 022) == 0 )) || exit 1
done
private_file() {
  [[ -f "$1" && ! -L "$1" && "$(readlink -f -- "$1")" = "$1" &&
     "$(stat -c %u:%a:%h "$1")" = 0:600:1 ]]
}
# Reuse the existing lifecycle lock; do not create it or change custody.
lock="$state_root/native-lifecycle.lock"
private_file "$lock" || exit 1
exec 8<>"$lock"
flock -n 8 || { printf 'Native lifecycle is active; publication blocked.\n' >&2; exit 1; }
for marker in native-install-pending native-upgrade-pending native-recovery-fence native-stable-transition-pending \
  native-physical-checkpoint-pending native-upgrade-transition \
  archive-activation-pending report-activation-pending; do
  [[ ! -e "$state_root/$marker" && ! -L "$state_root/$marker" ]] || exit 1
done
for file in "$config_root/deploy.env" "$config_root/app.env" "$config_root/native-startup.env" \
  "$state_root/candidate-release.env" "$state_root/native-qualified"; do
  private_file "$file" || exit 1
done
[[ "$(grep -Fxc 'KAORI_COMPOSE_PROJECT=kaori-app-cloud' "$config_root/deploy.env")" = 1 &&
   "$(grep -Fxc 'KAORI_NETWORK_NAME=kaori-app-cloud' "$config_root/deploy.env")" = 1 &&
   "$(grep -Fxc 'KAORI_DEPLOY_ROOT=/opt/kaori/targets/kaori-app-cloud' "$config_root/deploy.env")" = 1 &&
   "$(grep -Fxc 'KAORI_APP_ENV_FILE=/etc/kaori/targets/kaori-app-cloud/app.env' "$config_root/deploy.env")" = 1 ]] || {
  printf 'Refusing canonical public-edge mutation for a distinct Compose runtime.\n' >&2
  exit 1
}
read -r qualified_project qualified_sha qualified_image qualified_profile qualified_cluster extra < "$state_root/native-qualified"
profile="$(sha256sum "$config_root/deploy.env" "$config_root/app.env" "$config_root/native-startup.env" "$state_root/candidate-release.env" | sha256sum | cut -d ' ' -f1)"
[[ "$qualified_project" = kaori-app-cloud && -z "$extra" &&
   "$qualified_sha" =~ ^[0-9a-f]{40}$ &&
   "$qualified_image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
   "$qualified_profile" = "$profile" &&
   "$qualified_cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
   "$(grep -Fxc "KAORI_IMAGE=$qualified_image" "$state_root/candidate-release.env")" = 1 &&
   "$(grep -Fxc "APP_BUILD_SHA=$qualified_sha" "$state_root/candidate-release.env")" = 1 ]] || {
  printf 'Native qualified release/profile identity mismatch.\n' >&2
  exit 1
}
if [[ -n "$expected_source$expected_image" ]]; then
  [[ "$qualified_sha" = "$expected_source" && "$qualified_image" = "$expected_image" ]] || {
    printf 'Native qualified release differs from accepted deployment.\n' >&2
    exit 1
  }
fi
if [[ "$operation" = observe ]]; then
  native_observe_qualified
  return
fi
printf '✅ Public-edge · native qualified release identity verified\n'
printf '⏳ Public-edge · checking external shared-edge authority\n'
edge_runtime=/opt/shared-edge/runtime
# Root must not execute a writable edge script or source a writable edge
# configuration. Preserve separate operator custody; never chown it here.
for directory in /opt/shared-edge "$edge_runtime" /opt/shared-edge/config; do
  [[ -d "$directory" && ! -L "$directory" && "$(stat -c %u "$directory")" = 0 ]] || exit 1
  mode=$(stat -c %a "$directory")
  (( (8#$mode & 022) == 0 )) || exit 1
done
[[ -z "$(find "$edge_runtime" /opt/shared-edge/config -xdev \( -type l -o ! -uid 0 -o -perm /022 \) -print -quit)" ]] ||
  { echo 'Shared Edge execution/configuration requires trusted root ownership.' >&2; exit 1; }
edge_publish=/opt/shared-edge/runtime/publish-container.sh
edge_apply=/opt/shared-edge/runtime/apply.sh
[[ -x "$edge_publish" ]] || {
  printf 'Shared-edge publication authority is unavailable: %s\n' "$edge_publish" >&2
  exit 1
}
[[ -x "$edge_apply" ]] || {
  printf 'Shared-edge apply authority is unavailable: %s\n' "$edge_apply" >&2
  exit 1
}

# Hostname authority is the deployed KAORI application configuration,
# not a hardcoded edge/domain value. Never print other app.env entries.
app_hostname="$(python3 - <<'PY'
import re
from pathlib import Path
from urllib.parse import urlsplit

app_env = Path('/etc/kaori/targets/kaori-app-cloud/app.env')
if not app_env.is_file() or app_env.is_symlink():
    raise SystemExit('KAORI application environment file is missing or unsafe')

settings = {}
for raw in app_env.read_text(encoding='utf-8').splitlines():
    line = raw.strip()
    if not line or line.startswith('#') or '=' not in line:
        continue
    key, value = line.split('=', 1)
    if key in {'KAORI_PUBLIC_BASE_URL', 'TRUSTED_HOSTS'}:
        if key in settings:
            raise SystemExit('Duplicate KAORI hostname configuration')
        settings[key] = value.strip().strip('"\'')

parsed = urlsplit(settings.get('KAORI_PUBLIC_BASE_URL', ''))
host = parsed.hostname or ''
if (host != 'app.kaori.cloud' or parsed.scheme != 'https' or parsed.netloc != host
        or parsed.path or parsed.query or parsed.fragment
        or not re.fullmatch(r'[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?)+', host)):
    raise SystemExit('Invalid canonical KAORI HTTPS hostname')
trusted = {item.strip() for item in settings.get('TRUSTED_HOSTS', '').split(',')}
if host not in trusted or 'localhost' not in trusted:
    raise SystemExit('Public hostname / internal readiness Trusted Hosts mismatch')
print(host)
PY
)"

printf '✅ Public-edge · canonical TLS hostname validated against application configuration\n'
printf '⏳ Public-edge · checking deployed KAORI web container readiness\n'
web_ids="$(docker ps -q \
  --filter label=com.docker.compose.project=kaori-app-cloud \
  --filter label=com.docker.compose.service=web)"
[[ -n "$web_ids" && "$web_ids" != *$'\n'* ]] || {
  printf 'Exactly one running native Cloud web container is required.\n' >&2
  exit 1
}
KAORI_WEB="$web_ids"

status="$(docker inspect --format '{{.State.Status}}' "$KAORI_WEB")"
health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$KAORI_WEB")"
if [[ "$status" != 'running' || "$health" != 'healthy' ]]; then
  printf 'Current KAORI web container is not publication-ready: status=%s health=%s\n' \
    "$status" "$health" >&2
  exit 1
fi

[[ "$(docker inspect --format '{{.Config.Image}}' "$KAORI_WEB")" = "$qualified_image" &&
   "$(docker inspect --format '{{.Image}}' "$KAORI_WEB")" = "$(docker image inspect --format '{{.Id}}' "$qualified_image")" &&
   "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$qualified_image")" = "$qualified_sha" ]] || {
  printf 'Native web image identity mismatch.\n' >&2
  exit 1
}
# Docker adds a record terminator after the template's println output.
networks="$(docker inspect --format '{{range $name, $_ := .NetworkSettings.Networks}}{{println $name}}{{end}}' "$KAORI_WEB" | sed '/^$/d' | LC_ALL=C sort)"
[[ "$networks" = kaori-app-cloud || "$networks" = "$(printf 'edge-public\nkaori-app-cloud')" ]] || exit 1
registration=/opt/shared-edge/config/sites/kaori.env
[[ -f "$registration" && ! -L "$registration" &&
   "$(grep -Fxc 'EDGE_DOMAIN=app.kaori.cloud' "$registration")" = 1 &&
   "$(grep -Fxc 'EDGE_UPSTREAM=kaori-web' "$registration")" = 1 &&
   "$(grep -Fxc 'EDGE_UPSTREAM_PORT=5000' "$registration")" = 1 &&
   "$(grep -Fxc 'EDGE_HEALTH_PATH=/health/ready' "$registration")" = 1 ]] || {
  printf 'Existing Cloud edge registration differs; separate operator review required.\n' >&2
  exit 1
}

printf '✅ Public-edge · active KAORI web container healthy\n'
cd "$edge_runtime"
printf '⏳ Public-edge · requesting idempotent container publication\n'
bash "$edge_publish" \
  --site-id kaori \
  --domain "$app_hostname" \
  --container "$KAORI_WEB" \
  --alias kaori-web \
  --port 5000 \
  --health-path /health/ready \
  --tls true \
  --websocket false \
  --client-max-body-size 25m

printf '✅ Public-edge · publication request completed\n'
printf '⏳ Public-edge · applying shared-edge authority\n'
bash "$edge_apply"
printf '✅ Public-edge · shared-edge apply PASS\n'
printf 'KAORI public publication reconciliation PASS · container=%s\n' "$KAORI_WEB"
printf 'ℹ️ Public-edge publication PASS is not independent human UAT acceptance.\n'
}

case "$operation" in
  deploy) native_deploy ;;
  publish|observe) native_publish ;;
esac
