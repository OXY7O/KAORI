# Bounded app/schema-only upgrade on an isolated, exact-source candidate.
# Sourced by native-lifecycle.sh, under the target lifecycle lock.
invalidate_latest_checkpoint() {
  local pointer="$KAORI_STATE_DIR/latest-native-checkpoint"
  [[ ! -L "$pointer" ]] || fail 'unsafe checkpoint pointer'
  # Invalidate only the eligibility pointer; preserve all checkpoint payloads.
  if [[ -e "$pointer" ]]; then
    private_checkpoint_file "$pointer"
    rm -- "$pointer"
  fi
}
# Caller holds the existing target lock; no checkpoint, receipt or migration.
verify_native_upgrade_candidate() {
  [[ "$next_image" =~ @sha256:[0-9a-f]{64}$ && "$next_image" == */* &&
     "$next_sha" =~ ^[0-9a-f]{40}$ && "$next_sha" != "$sha" &&
     "$next_image" != "$image" &&
     "$next_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] || fail 'distinct immutable upgrade identity required'
  [[ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$next_image")" = "$next_sha" ]] ||
    fail 'candidate image revision mismatch'
  next_date="$(docker image inspect --format '{{.Created}}' "$next_image")"
  [[ -n "$next_date" ]] || fail 'candidate image timestamp missing'
  if git -C "$ROOT_DIR" symbolic-ref -q HEAD >/dev/null; then fail 'upgrade requires isolated detached checkout'; fi
  git -C "$ROOT_DIR" cat-file -e "$next_sha^{commit}" &&
    git -C "$ROOT_DIR" merge-base --is-ancestor "$sha" "$next_sha" || fail 'upgrade source must descend from admitted source'
  # The Cloud transition may inspect a reviewed host-only delta. The
  # existing isolated upgrade keeps its original strict gate. The exact
  # Environment credential preflight path is CI-only, never a host startup
  # or image runtime script; do not exempt the scripts directory.
  if [[ "$action" = --native-cloud-upgrade-preflight || "$action" = --native-cloud-upgrade ]]; then
    [[ "$project" = kaori-app-cloud &&
       "$next_image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
       "$next_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ &&
       "$(git -C "$ROOT_DIR" rev-parse --verify "refs/tags/$next_version^{commit}")" = "$next_sha" &&
       "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "$next_image")" = "$next_version" &&
       "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.source"}}' "$next_image")" = https://github.com/OXY7O/KAORI &&
       "$(docker image inspect --format '{{.Config.User}} {{.Os}} {{.Architecture}}' "$next_image")" = "$(docker image inspect --format '{{.Config.User}} {{.Os}} {{.Architecture}}' "$image")" ]] ||
      fail 'Cloud candidate release tag, OCI identity or runtime user/platform differs'
    git -C "$ROOT_DIR" diff --quiet --no-renames "$sha" "$next_sha" -- \
      deploy Dockerfile docker .dockerignore compose.yml compose.production.yml \
      .devcontainer scripts requirements requirements.txt requirements-dev.txt pyproject.toml kaori app/config app/security app/__init__.py \
      app/integrations/secrets_management/secrets_pki/providers/openbao \
      ':(exclude)deploy/server/deploy.sh' \
      ':(exclude)deploy/server/native-lifecycle.sh' \
      ':(exclude)deploy/server/native-recovery.sh' \
      ':(exclude)deploy/server/native-physical-checkpoint.sh' \
      ':(exclude)deploy/server/native-upgrade.sh' \
      ':(exclude)deploy/server/native-cloud-delivery.sh' \
      ':(exclude)deploy/server/prepare-native-host.py' \
      ':(exclude)scripts/environment-credential-preflight.sh' \
      ':(exclude)deploy/kaori-cloud/README.md' \
      ':(exclude)deploy/kaori-cloud/NATIVE_RECOVERY_QUALIFICATION.md' ||
      fail 'Cloud candidate changes startup or infrastructure authority; separate admission required'
  else
    # Restrict this increment to app/schema changes; keep infrastructure and
    # release authority exactly unchanged. Reject any modified/deleted old migration.
    git -C "$ROOT_DIR" diff --quiet "$sha" "$next_sha" -- deploy Dockerfile docker .dockerignore compose.yml compose.production.yml \
      .devcontainer scripts requirements requirements.txt requirements-dev.txt pyproject.toml kaori app/config app/security app/__init__.py \
      app/integrations/secrets_management/secrets_pki/providers/openbao ||
      fail 'deployment or startup authority changed; separate admission required'
  fi
  git -C "$ROOT_DIR" diff --quiet --diff-filter=DMRTUXB "$sha" "$next_sha" -- migrations ||
    fail 'existing migration history changed'
  before_heads="$(query_db kaori 'SELECT string_agg(version_num, chr(44) ORDER BY version_num) FROM public.alembic_version')"
  [[ -n "$before_heads" ]] || fail 'current Alembic heads unavailable'
  # Inspect the immutable candidate graph offline before checkpoint or DDL.
  docker run --rm --pull never --network none --entrypoint python "$next_image" -c '
from alembic.config import Config
from alembic.script import ScriptDirectory
import sys
cfg=Config("/app/migrations/alembic.ini")
cfg.set_main_option("script_location","/app/migrations")
graph=ScriptDirectory.from_config(cfg)
heads=graph.get_heads()
assert len(heads)==1 and set(sys.argv[1].split(",")) <= {r.revision for r in graph.walk_revisions()}
print("NATIVE_SERVER_MIGRATION_GRAPH=PASS")
' "$before_heads" || fail 'candidate Alembic ancestry is not admitted'
}

preflight_native_cloud_upgrade() {
  [[ "$project" = kaori-app-cloud && "$external_postgres" = false &&
     "$report_active" = false && "$archive_active" = false &&
     "$report_database_profile" = false ]] || fail 'bundled Local Cloud upgrade preflight required'
  require_qualified
  verify_container_identity
  local next_image="${next_identity[0]}" next_sha="${next_identity[1]}" next_version="${next_identity[2]}" next_date before_heads
  [[ "$(git -C "$ROOT_DIR" rev-parse HEAD)" = "$next_sha" ]] ||
    fail 'exact reviewed candidate host checkout required'
  [[ "$(printf '%s\n' "$version" "$next_version" | sort -V | tail -n1)" = "$next_version" &&
     "$version" != "$next_version" ]] || fail 'Cloud candidate must advance the release'
  observe || fail 'provider unavailable'
  [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] ||
    fail 'installed provider identity or seal differs'
  verify_native_upgrade_candidate
  printf 'NATIVE_CLOUD_UPGRADE_PREFLIGHT=PASS; installed=%s; candidate=%s; MUTATION=NONE; UPGRADE_ELIGIBILITY=NOT_ADMITTED\n' "$sha" "$next_sha"
}

upgrade_native_candidate() {
  require_qualified
  verify_container_identity
  [[ ! -e "$KAORI_STATE_DIR/native-upgrade-transition" && ! -L "$KAORI_STATE_DIR/native-upgrade-transition" ]] ||
    fail 'one bounded upgrade per target; retain prior rollback authority'
  local next_image="${next_identity[0]}" next_sha="${next_identity[1]}" next_version="${next_identity[2]}" next_date old_cluster old_ids before_heads
  verify_native_upgrade_candidate
  old_cluster="$cluster"
  old_ids="$(for service in "${infrastructure[@]}"; do "${compose[@]}" ps -a -q "$service"; done)"
  confirm 'Upgrade isolated candidate; paired checkpoint and independent rollback required'
  capture_native_checkpoint
  # Preserve exact prior authority before replacing any candidate state.
  record "$KAORI_STATE_DIR/native-upgrade-previous" "$(cat "$qualified")"
  record "$KAORI_STATE_DIR/native-upgrade-checkpoint" "$checkpoint"
  record "$KAORI_STATE_DIR/native-upgrade-transition" "$sha $image $next_sha $next_image $old_cluster"
  record "$KAORI_STATE_DIR/native-upgrade-pending" "$next_sha $next_image $old_cluster"
  invalidate_latest_checkpoint
  trap 'echo "Native upgrade incomplete; preserve transition and checkpoint. Never retry migration or downgrade in place." >&2' ERR
  git -C "$ROOT_DIR" switch --detach "$next_sha"
  local receipt
  receipt="$(mktemp "$KAORI_STATE_DIR/.candidate-release.XXXXXX")"
  printf 'KAORI_IMAGE=%s\nAPP_VERSION=%s\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\n' "$next_image" "${next_version#v}" "$next_sha" "$next_date" > "$receipt"
  chmod 600 "$receipt"
  mv -T -- "$receipt" "$KAORI_RELEASE_ENV_FILE"
  identity=("${next_identity[@]}")
  source "$SCRIPT_DIR/native-preflight.sh" "${identity[@]}"
  profile="$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)"
  binding="$project $sha $image $profile"
  cluster="$old_cluster"
  "${compose[@]}" start postgres redis
  wait_infra
  "${compose[@]}" start secret-store
  unseal
  [[ "$observed_cluster" = "$cluster" ]] || fail 'provider identity mismatch'
  "${compose[@]}" run --rm --no-deps --pull never -T native-storage verify
  "${compose[@]}" run --rm --no-deps --pull never -T validate
  "${compose[@]}" run --rm --no-deps --pull never -T migrate
  "${compose[@]}" run --rm --no-deps --pull never -T db-verify
  verify_registration
  "${compose[@]}" up -d --no-deps --pull never --force-recreate --wait web "${workers[@]}"
  verify_before_beat
  "${compose[@]}" up -d --no-deps --pull never --force-recreate beat
  verify_container_identity
  [[ "$(for service in "${infrastructure[@]}"; do "${compose[@]}" ps -a -q "$service"; done)" = "$old_ids" ]] ||
    fail 'infrastructure container identity changed'
  verify_all
  receipt="$(mktemp "$KAORI_STATE_DIR/.native-qualified.XXXXXX")"
  printf '%s\n' "$binding $cluster" > "$receipt"
  chmod 600 "$receipt"
  mv -T -- "$receipt" "$qualified"
  rm -- "$KAORI_STATE_DIR/native-upgrade-pending"
  echo 'NATIVE_SERVER_UPGRADE=PASS; independent rollback checkpoint retained; human acceptance pending'
}
# Authorization is distinct from actual recovery evidence. Bind the root
# operator's admission to the exact reviewed implementation and profile.
native_cloud_upgrade_admission_identity() {
  local implementation configuration
  implementation=$(git -C "$ROOT_DIR" ls-tree -r "$next_sha" -- deploy/server compose.production.yml \
    Dockerfile docker scripts/setup scripts/verify_environment_contract.py scripts/server_database_boundary.py |
    sha256sum | cut -d ' ' -f1) || fail 'upgrade implementation identity unavailable'
  configuration=$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" |
    sha256sum | cut -d ' ' -f1) || fail 'upgrade configuration identity unavailable'
  [[ "$implementation" =~ ^[0-9a-f]{64}$ && "$configuration" =~ ^[0-9a-f]{64}$ ]] ||
    fail 'invalid Cloud upgrade admission identity'
  printf '%s %s %s\n' "$implementation" "$configuration" "$cluster"
}

require_native_cloud_upgrade_admission() {
  local approval="/etc/kaori/targets/kaori-app-cloud/native-cloud-upgrade-admission"
  local admitted_implementation admitted_configuration admitted_cluster evidence extra
  private_checkpoint_file "$approval"
  [[ "$(readlink -f -- "$approval")" = "$approval" ]] || fail 'canonical upgrade admission policy required'
  read -r admitted_implementation admitted_configuration admitted_cluster evidence extra < "$approval"
  [[ -z "$extra" && "$evidence" =~ ^https://github\.com/OXY7O/KAORI/issues/6295#issuecomment-[0-9]+$ &&
     "$admitted_implementation $admitted_configuration $admitted_cluster" = "$(native_cloud_upgrade_admission_identity)" ]] ||
    fail 'independent reviewed recovery admission required for this exact implementation and profile'
  # Never generate this policy in the upgrade action or its CI caller.
  cloud_upgrade_authorized=true
}

# Shared application-only recreation after a caller-owned, fenced transition.
# The caller owns writer drain, receipt selection, checkpoint and authorization.
# Keep infrastructure untouched and Beat stopped until all other services prove
# the exact selected runtime identity (which may differ from the OCI RC tag).
verify_native_application_release_env() {
  local service cid release_env
  for service in "$@"; do
    cid=$("${compose[@]}" ps -q "$service") || fail "runtime service unavailable: $service"
    [[ "$cid" =~ ^[0-9a-f]{12,64}$ ]] || fail "missing or duplicate runtime service: $service"
    release_env=$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$cid" |
      grep -E '^APP_(VERSION|BUILD_SHA|BUILD_DATE)=' | LC_ALL=C sort) ||
      fail "runtime release identity unavailable: $service"
    [[ "$release_env" = "$(printf 'APP_BUILD_DATE=%s\nAPP_BUILD_SHA=%s\nAPP_VERSION=%s' "$APP_BUILD_DATE" "$sha" "${version#v}")" ]] ||
      fail "runtime release identity differs: $service"
  done
}

recreate_native_cloud_application() {
  local expected_infra="$1"
  [[ "$project" = kaori-app-cloud && -n "$expected_infra" &&
     "$(physical_infrastructure_identity)" = "$expected_infra" ]] ||
    fail 'Cloud infrastructure continuity differs before application recreation'
  assert_native_physical_storage_only
  "${compose[@]}" up -d --no-deps --pull never --force-recreate --wait web "${workers[@]}" ||
    fail 'application recreation incomplete; preserve transition fence'
  verify_before_beat
  verify_native_application_release_env web "${workers[@]}"
  "${compose[@]}" up -d --no-deps --pull never --force-recreate beat ||
    fail 'Beat recreation incomplete; preserve transition fence'
  verify_container_identity
  verify_native_application_release_env web "${workers[@]}" beat
  observe || fail 'provider unavailable after upgrade'
  [[ "$(physical_infrastructure_identity)" = "$expected_infra" ]] || fail 'infrastructure container identity changed'
  verify_all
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

# Production intent is distinct from the recurring DEV upgrade admission.
# These helpers are internal only; no dispatcher or lifecycle action calls them
# until supply-chain, release approval and recovery verification are integrated.
native_cloud_stable_intent_identity() {
  [[ $# -eq 5 ]] || return 1
  local stable_version="$1" main_sha="$2" prior_proof="$3" run_id="$4" run_attempt="$5"
  [[ "$project" = kaori-app-cloud &&
     "$sha" =~ ^[0-9a-f]{40}$ &&
     "$image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ &&
     "$stable_version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ &&
     "$version" =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-rc\.(0|[1-9][0-9]*)$ &&
     "$version" = "v$stable_version"-rc.* &&
     "$main_sha" =~ ^[0-9a-f]{40}$ &&
     "$profile" =~ ^[0-9a-f]{64}$ &&
     "$cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     "$prior_proof" =~ ^[0-9a-f]{64}$ &&
     "$run_id" =~ ^[1-9][0-9]*$ && "$run_attempt" =~ ^[1-9][0-9]*$ ]] || return 1
  printf 'production %s %s %s %s %s %s %s %s %s %s %s\n' \
    "$project" "$sha" "$image" "$version" "$stable_version" "$main_sha" "$profile" "$cluster" "$prior_proof" "$run_id" "$run_attempt"
}

# The policy is an operator admission record, not proof of the linked evidence.
# Match the complete canonical line (including its recovery review reference).
verify_native_cloud_stable_admission_file() {
  [[ $# -eq 3 ]] || return 1
  local approval="$1" expected="$2" evidence="$3"
  [[ "$evidence" =~ ^https://github\.com/OXY7O/KAORI/issues/(5117|6295)#issuecomment-[1-9][0-9]*$ ]] || return 1
  [[ -f "$approval" && ! -L "$approval" && -s "$approval" &&
     "$(readlink -f -- "$approval")" = "$approval" &&
     "$(stat -c %u:%a:%h "$approval")" = "$(id -u):600:1" ]] || return 1
  cmp -s -- "$approval" <(printf '%s %s\n' "$expected" "$evidence")
}

# Future stable caller must already hold the existing lifecycle lock and
# independently establish production approval and recovery evidence. The
# fence is intentionally not cleared here, even if subsequent work fails.
begin_native_cloud_stable_transition() {
  [[ $# -eq 6 ]] || fail 'exact stable transition intent required'
  local evidence="$6" intent marker
  [[ "$EUID" = 0 && "$KAORI_STATE_DIR" = /var/lib/kaori/targets/kaori-app-cloud/deploy-state &&
     "$KAORI_RELEASE_ENV_FILE" = "$KAORI_STATE_DIR/candidate-release.env" &&
     "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" ]] &&
    flock -n 8 || fail 'private Cloud lifecycle lock required'
  require_qualified
  intent=$(native_cloud_stable_intent_identity "${@:1:5}") || fail 'stable intent identity differs'
  verify_native_cloud_stable_admission_file \
    /etc/kaori/targets/kaori-app-cloud/native-cloud-stable-admission "$intent" "$evidence" ||
    fail 'independent production admission required'
  for marker in native-stable-transition-pending native-upgrade-transition native-physical-checkpoint-pending \
    native-physical-checkpoint-captured native-physical-restore-proof-attempted native-physical-restore-proof-verified \
    native-physical-recovery-pointer native-physical-recovery-lineage; do
    [[ ! -e "$KAORI_STATE_DIR/$marker" && ! -L "$KAORI_STATE_DIR/$marker" ]] ||
      fail 'unresolved native transition; preserve state'
  done
  native_cloud_stable_private_dir "$KAORI_STATE_DIR/native-cloud-upgrade-history-$3" &&
    native_cloud_stable_private_file "$KAORI_STATE_DIR/native-cloud-upgrade-history-$3/completed" &&
    cmp -s "$qualified" "$KAORI_STATE_DIR/native-cloud-upgrade-history-$3/completed" ||
    fail 'committed RC upgrade proof required before stable transition'
  verify_native_cloud_stable_source_identity "$2" "$version" || fail 'reviewed source or installed implementation differs'
  verify_native_cloud_stable_prior_history "$3" "$binding $cluster" || fail 'historical RC upgrade proof differs'
  record "$KAORI_STATE_DIR/native-stable-transition-pending" "$intent $evidence"
}

# A stable runtime changes the receipt bytes, not the artifact. Hash the
# historical receipt at the canonical runtime pathname to reproduce the
# original qualification profile without changing any live file.
native_cloud_profile_for_receipt() {
  [[ $# -eq 1 ]] || return 1
  local receipt="$1" digest
  digest=$(sha256sum -- "$receipt") || return 1
  digest="${digest%% *}"
  [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || return 1
  {
    sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" || return 1
    printf '%s  %s\n' "$digest" "$KAORI_RELEASE_ENV_FILE"
  } | sha256sum | cut -d ' ' -f1
}

native_cloud_stable_private_file() {
  [[ -f "$1" && ! -L "$1" && -s "$1" &&
     "$(readlink -f -- "$1")" = "$1" &&
     "$(stat -c %u:%a:%h "$1")" = "$(id -u):600:1" ]]
}

native_cloud_stable_private_dir() {
  [[ -d "$1" && ! -L "$1" && "$(readlink -f -- "$1")" = "$1" &&
     "$(stat -c %u:%a "$1")" = "$(id -u):700" ]]
}

# Validate an exact manifest inventory, not arbitrary paths supplied by an
# archive. This is integrity evidence, not independent provider recovery.
verify_native_cloud_stable_archive() (
  local directory="$1" digest="$2" file
  shift 2
  [[ "$digest" =~ ^[0-9a-f]{64}$ && $# -gt 0 ]] || return 1
  native_cloud_stable_private_dir "$directory" || return 1
  for file in "$@" SHA256SUMS; do
    native_cloud_stable_private_file "$directory/$file" || return 1
  done
  [[ "$(find "$directory" -mindepth 1 -maxdepth 1 -printf '.\n' | wc -l)" = "$(("$#"+1))" &&
     "$(sha256sum "$directory/SHA256SUMS" | cut -d ' ' -f1)" = "$digest" ]] || return 1
  cd -- "$directory" || return 1
  sha256sum "$@" | cmp -s - SHA256SUMS
)

# Read-only linkage for a future stable transition. The historical upgrade
# proof is not a recovery checkpoint of the accepted RC. Require separate
# capture/replay evidence whose source binding is the accepted RC itself.
# Verify the historical upgrade checkpoint independently of the fresh
# accepted-RC checkpoint. Reuse the exact native physical manifest schema,
# not an unrestricted checksum file or mutable latest-checkpoint pointer.
verify_native_cloud_stable_prior_history() (
  [[ $# -eq 2 ]] || return 1
  local proof="$1" rc_binding="$2" history marker old_project old_sha old_image old_profile old_cluster
  local current_project current_sha current_image current_profile current_cluster parent derived physical system_id value extra count=0 candidate
  [[ "$proof" =~ ^[0-9a-f]{64}$ ]] || return 1
  read -r current_project current_sha current_image current_profile current_cluster extra <<< "$rc_binding"
  [[ -z "$extra" && "$current_project" = kaori-app-cloud && "$current_sha" = "$sha" &&
     "$current_image" = "$image" && "$current_profile" =~ ^[0-9a-f]{64}$ && "$current_cluster" = "$cluster" ]] || return 1
  history="$KAORI_STATE_DIR/native-cloud-upgrade-history-$proof"
  native_cloud_stable_private_dir "$history" || return 1
  for marker in previous-qualification previous-release.env transition native-upgrade-pending completed new-qualification \
    native-physical-checkpoint-pending native-physical-checkpoint-captured native-physical-restore-proof-attempted \
    native-physical-restore-proof-verified native-physical-recovery-pointer native-physical-recovery-lineage; do
    native_cloud_stable_private_file "$history/$marker" || return 1
  done
  cmp -s "$history/completed" <(printf '%s\n' "$rc_binding") &&
    cmp -s "$history/new-qualification" "$history/completed" || return 1
  read -r old_project old_sha old_image old_profile old_cluster extra < "$history/previous-qualification" || return 1
  [[ -z "$extra" && "$old_project" = "$current_project" &&
     "$old_sha" =~ ^[0-9a-f]{40}$ && "$old_sha" != "$sha" &&
     "$old_image" =~ ^ghcr\.io/oxy7o/kaori@sha256:[0-9a-f]{64}$ && "$old_image" != "$image" &&
     "$old_profile" =~ ^[0-9a-f]{64}$ && "$old_cluster" = "$cluster" ]] || return 1
  [[ "$(grep -Fxc "APP_BUILD_SHA=$old_sha" "$history/previous-release.env")" = 1 &&
     "$(grep -Fxc "KAORI_IMAGE=$old_image" "$history/previous-release.env")" = 1 ]] || return 1
  cmp -s "$history/transition" <(printf '%s %s %s %s %s\n' "$old_sha" "$old_image" "$sha" "$image" "$cluster") &&
    cmp -s "$history/native-upgrade-pending" <(printf '%s %s %s\n' "$sha" "$image" "$cluster") || return 1
  read -r parent value extra < "$history/native-physical-recovery-lineage" || return 1
  [[ -z "$extra" && "$parent" =~ ^[0-9a-f]{64}$ && "$value" = "$proof" ]] || return 1
  read -r physical value extra < "$history/native-physical-checkpoint-captured" || return 1
  [[ -z "$extra" && "$value" = "$parent" && "$physical" = "$KAORI_BACKUP_DIR"/physical-candidate.* &&
     "$(dirname -- "$physical")" = "$KAORI_BACKUP_DIR" ]] || return 1
  derived=$(cat "$history/native-physical-recovery-pointer") || return 1
  [[ "$derived" = "$KAORI_BACKUP_DIR"/physical-recovery.* &&
     "$(dirname -- "$derived")" = "$KAORI_BACKUP_DIR" ]] || return 1
  read -r value system_id extra < "$history/native-physical-restore-proof-verified" || return 1
  [[ -z "$extra" && "$value" = "$parent" && "$system_id" =~ ^[0-9]+$ ]] || return 1
  cmp -s "$history/native-physical-restore-proof-attempted" "$history/native-physical-restore-proof-verified" &&
    cmp -s "$history/native-physical-checkpoint-pending" <(printf '%s %s\n' "$(cat "$history/previous-qualification")" "$system_id") || return 1
  verify_native_cloud_stable_archive "$physical" "$parent" \
    checkpoint-format source-binding infrastructure-images startup-versions proxy-fingerprints \
    postgres-cluster.tar archive-recovery-catalog.json instance.tar || return 1
  verify_native_cloud_stable_archive "$derived" "$proof" \
    "${checkpoint_manifest_v1[@]}" archive-recovery-catalog.json physical-parent.sha256 || return 1
  cmp -s "$physical/checkpoint-format" <(printf '%s\n' native-server-physical-candidate-v1) &&
    cmp -s "$physical/source-binding" "$history/native-physical-checkpoint-pending" &&
    cmp -s "$derived/checkpoint-format" <(printf '%s\n' native-server-physical-derived-v1) &&
    cmp -s "$derived/physical-parent.sha256" <(printf '%s\n' "$parent") &&
    cmp -s "$derived/source-project" <(printf '%s\n' "$old_project") &&
    cmp -s "$derived/source-sha" <(printf '%s\n' "$old_sha") &&
    cmp -s "$derived/app-image" <(printf '%s\n' "$old_image") &&
    cmp -s "$derived/cluster-id" <(printf '%s\n' "$old_cluster") &&
    cmp -s "$derived/startup-versions" "$physical/startup-versions" &&
    cmp -s "$derived/instance.tar" "$physical/instance.tar" &&
    cmp -s "$derived/archive-recovery-catalog.json" "$physical/archive-recovery-catalog.json" || return 1
  for candidate in "$KAORI_STATE_DIR"/native-cloud-upgrade-history-*; do
    [[ -e "$candidate" || -L "$candidate" ]] || continue
    native_cloud_stable_private_dir "$candidate" || return 1
    native_cloud_stable_private_file "$candidate/completed" || return 1
    if cmp -s "$candidate/completed" "$history/completed"; then count=$((count+1)); fi
  done
  [[ "$count" = 1 ]]
)

# The host can verify the immutable source relationship and exact installed
# implementation; a remote main ref is not proof of branch protection,
# Environment approval, human acceptance or workflow authenticity.
verify_native_cloud_stable_source_identity() (
  [[ $# -eq 2 ]] || return 1
  local main_sha="$1" rc_tag="$2" head remote implementation main_implementation status rc=0
  [[ "$main_sha" =~ ^[0-9a-f]{40}$ && "$sha" =~ ^[0-9a-f]{40}$ &&
     "$rc_tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ ]] || return 1
  head=$(git -C "$ROOT_DIR" rev-parse HEAD) || return 1
  [[ "$head" = "$sha" ]] || return 1
  git -C "$ROOT_DIR" symbolic-ref -q HEAD >/dev/null || rc=$?
  [[ "$rc" = 1 ]] || return 1
  status=$(git -C "$ROOT_DIR" status --porcelain --untracked-files=all) || return 1
  [[ -z "$status" ]] || return 1
  [[ "$(git -C "$ROOT_DIR" rev-parse --verify "refs/tags/$rc_tag^{commit}")" = "$sha" ]] || return 1
  remote=$(git ls-remote --refs https://github.com/OXY7O/KAORI.git refs/heads/main) || return 1
  [[ "$remote" = "$(printf '%s\trefs/heads/main' "$main_sha")" ]] || return 1
  git -C "$ROOT_DIR" merge-base --is-ancestor "$sha" "$main_sha" || return 1
  local -a implementation_paths=(deploy/server compose.production.yml Dockerfile docker scripts/setup
    scripts/verify_environment_contract.py scripts/server_database_boundary.py)
  implementation=$(git -C "$ROOT_DIR" ls-tree -r "$sha" -- "${implementation_paths[@]}" | sha256sum | cut -d ' ' -f1) || return 1
  main_implementation=$(git -C "$ROOT_DIR" ls-tree -r "$main_sha" -- "${implementation_paths[@]}" | sha256sum | cut -d ' ' -f1) || return 1
  [[ "$implementation" =~ ^[0-9a-f]{64}$ && "$implementation" = "$main_implementation" ]] || return 1
  verify_native_cloud_stable_installed_dispatcher
)

verify_native_cloud_stable_installed_dispatcher() {
  [[ -f /usr/local/sbin/kaori-cloud-delivery && ! -L /usr/local/sbin/kaori-cloud-delivery &&
     "$(stat -c %u:%a:%h /usr/local/sbin/kaori-cloud-delivery)" = 0:755:1 ]] || return 1
  cmp -s /usr/local/sbin/kaori-cloud-delivery "$ROOT_DIR/deploy/server/native-cloud-delivery.sh"
}

verify_native_cloud_stable_recovery_lineage() {
  [[ $# -eq 4 ]] || return 1
  local records="$1" prior_proof="$2" fresh_proof="$3" rc_binding="$4"
  local history marker physical parent_hash derived system_id extra config_hash
  [[ "$prior_proof" =~ ^[0-9a-f]{64}$ && "$fresh_proof" =~ ^[0-9a-f]{64}$ &&
     "$prior_proof" != "$fresh_proof" ]] || return 1
  history="$KAORI_STATE_DIR/native-cloud-upgrade-history-$prior_proof"
  native_cloud_stable_private_dir "$history" || return 1
  for marker in completed new-qualification native-physical-recovery-lineage; do
    native_cloud_stable_private_file "$history/$marker" || return 1
  done
  cmp -s "$history/completed" <(printf '%s\n' "$rc_binding") &&
    cmp -s "$history/new-qualification" "$history/completed" || return 1
  read -r parent_hash derived extra < "$history/native-physical-recovery-lineage" || return 1
  [[ "$parent_hash" =~ ^[0-9a-f]{64}$ && "$derived" = "$prior_proof" && -z "$extra" ]] || return 1
  native_cloud_stable_private_dir "$records" || return 1
  for marker in native-physical-checkpoint-pending native-physical-checkpoint-captured \
    native-physical-restore-proof-attempted native-physical-restore-proof-verified \
    native-physical-recovery-pointer native-physical-recovery-lineage; do
    native_cloud_stable_private_file "$records/$marker" || return 1
  done
  read -r physical parent_hash extra < "$records/native-physical-checkpoint-captured" || return 1
  [[ "$physical" = "$KAORI_BACKUP_DIR"/physical-candidate.* &&
     "$(dirname -- "$physical")" = "$KAORI_BACKUP_DIR" && -z "$extra" &&
     "$parent_hash" =~ ^[0-9a-f]{64}$ ]] || return 1
  derived=$(cat "$records/native-physical-recovery-pointer") || return 1
  [[ "$derived" = "$KAORI_BACKUP_DIR"/physical-recovery.* &&
     "$(dirname -- "$derived")" = "$KAORI_BACKUP_DIR" ]] || return 1
  cmp -s "$records/native-physical-recovery-lineage" <(printf '%s %s\n' "$parent_hash" "$fresh_proof") || return 1
  read -r marker system_id extra < "$records/native-physical-restore-proof-verified" || return 1
  [[ "$marker" = "$parent_hash" && "$system_id" =~ ^[0-9]+$ && -z "$extra" ]] || return 1
  cmp -s "$records/native-physical-restore-proof-verified" "$records/native-physical-restore-proof-attempted" &&
    cmp -s "$records/native-physical-checkpoint-pending" <(printf '%s %s\n' "$rc_binding" "$system_id") || return 1
  verify_native_cloud_stable_archive "$physical" "$parent_hash" \
    checkpoint-format source-binding infrastructure-images startup-versions proxy-fingerprints \
    postgres-cluster.tar archive-recovery-catalog.json instance.tar || return 1
  verify_native_cloud_stable_archive "$derived" "$fresh_proof" \
    "${checkpoint_manifest_v1[@]}" archive-recovery-catalog.json physical-parent.sha256 || return 1
  config_hash=$(sha256sum "$KAORI_APP_ENV_FILE" | cut -d ' ' -f1) || return 1
  [[ "$config_hash" =~ ^[0-9a-f]{64}$ ]] || return 1
  cmp -s "$derived/app-config.sha256" <(printf '%s\n' "$config_hash") &&
    cmp -s "$physical/infrastructure-images" <(printf '%s\n' "$KAORI_POSTGRES_IMAGE" "$KAORI_SECRET_STORE_IMAGE" "$KAORI_REDIS_IMAGE") &&
    cmp -s "$derived/postgres-image" <(printf '%s\n' "$KAORI_POSTGRES_IMAGE") &&
    cmp -s "$derived/provider-image" <(printf '%s\n' "$KAORI_SECRET_STORE_IMAGE") &&
    cmp -s "$derived/redis-image" <(printf '%s\n' "$KAORI_REDIS_IMAGE") &&
    cmp -s "$physical/checkpoint-format" <(printf '%s\n' native-server-physical-candidate-v1) &&
    cmp -s "$physical/source-binding" "$records/native-physical-checkpoint-pending" &&
    cmp -s "$derived/checkpoint-format" <(printf '%s\n' native-server-physical-derived-v1) &&
    cmp -s "$derived/physical-parent.sha256" <(printf '%s\n' "$parent_hash") &&
    cmp -s "$derived/source-project" <(printf '%s\n' "$project") &&
    cmp -s "$derived/source-sha" <(printf '%s\n' "$sha") &&
    cmp -s "$derived/app-image" <(printf '%s\n' "$image") &&
    cmp -s "$derived/cluster-id" <(printf '%s\n' "$cluster") &&
    cmp -s "$derived/startup-versions" "$physical/startup-versions" &&
    cmp -s "$derived/instance.tar" "$physical/instance.tar" &&
    cmp -s "$derived/archive-recovery-catalog.json" "$physical/archive-recovery-catalog.json"
}

# Validate the historical and proposed qualification receipts, returning the
# exact new binding only. The future transaction commits it after runtime,
# independent recovery and edge gates; this helper never writes or unfences.
render_native_cloud_stable_qualification() {
  [[ $# -eq 4 ]] || return 1
  local rc_receipt="$1" rc_qualified="$2" rc_tag="$3" stable_version="$4"
  local old_profile new_profile file
  [[ "$project" = kaori-app-cloud &&
     "$cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || return 1
  for file in "$rc_receipt" "$rc_qualified" "$KAORI_RELEASE_ENV_FILE"; do
    native_cloud_stable_private_file "$file" || return 1
  done
  local proposed
  proposed=$(render_native_stable_release_receipt "$rc_receipt" "$image" "$sha" "$rc_tag" "$stable_version" "$APP_BUILD_DATE") || return 1
  cmp -s "$KAORI_RELEASE_ENV_FILE" <(printf '%s\n' "$proposed") || return 1
  old_profile=$(native_cloud_profile_for_receipt "$rc_receipt") || return 1
  new_profile=$(native_cloud_profile_for_receipt "$KAORI_RELEASE_ENV_FILE") || return 1
  [[ "$old_profile" =~ ^[0-9a-f]{64}$ && "$new_profile" =~ ^[0-9a-f]{64}$ &&
     "$old_profile" != "$new_profile" ]] || return 1
  cmp -s "$rc_qualified" <(printf '%s %s %s %s %s\n' "$project" "$sha" "$image" "$old_profile" "$cluster") || return 1
  printf '%s %s %s %s %s\n' "$project" "$sha" "$image" "$new_profile" "$cluster"
}

# Finalization is deliberately separate from capture. The production intent
# binds the already committed RC upgrade proof; fresh proof is only known
# after capture and must receive distinct independent recovery admission.
# The caller must hold the lifecycle lock and have established fresh recovery,
# exact runtime verification and independent edge evidence. No public action
# invokes this helper. Never replay a partially committed transaction.
# Internal storage phase, invoked only after the production commit gates.
# Existing record() uses the no-overwrite native history convention.
persist_native_cloud_stable_qualification() {
  local history="$1" stable_binding="$2" intent="$3" evidence="$4" recovery_evidence="$5" edge_evidence="$6"
  local marker receipt pending_stable="$KAORI_STATE_DIR/native-stable-transition-pending"
  local -a markers=(native-physical-checkpoint-pending native-physical-checkpoint-captured
    native-physical-restore-proof-attempted native-physical-restore-proof-verified
    native-physical-recovery-pointer native-physical-recovery-lineage)
  for marker in new-qualification completed production-intent recovery-admission edge-admission native-stable-transition-pending; do
    [[ ! -e "$history/$marker" && ! -L "$history/$marker" ]] || fail 'stable commit already attempted'
  done
  cmp -s "$pending_stable" <(printf '%s %s\n' "$intent" "$evidence") ||
    fail 'pending production intent differs'
  for marker in "${markers[@]}"; do
    cmp -s "$KAORI_STATE_DIR/$marker" "$history/$marker" || fail 'physical marker changed before commit'
  done
  record "$history/production-intent" "$intent $evidence"
  record "$history/recovery-admission" "$recovery_evidence"
  record "$history/edge-admission" "$edge_evidence"
  record "$history/new-qualification" "$stable_binding"
  receipt=$(mktemp "$KAORI_STATE_DIR/.native-qualified.XXXXXX") || fail 'qualification temp unavailable'
  printf '%s\n' "$stable_binding" > "$receipt" || fail 'qualification write failed'
  chmod 600 "$receipt" || fail 'qualification permissions failed'
  mv -T -- "$receipt" "$qualified" || fail 'qualification replacement failed'
  for marker in "${markers[@]}"; do
    cmp -s "$KAORI_STATE_DIR/$marker" "$history/$marker" || fail 'physical marker changed during commit'
    rm -- "$KAORI_STATE_DIR/$marker" || fail 'physical marker archive incomplete'
  done
  record "$history/completed" "$stable_binding"
  # Release the pending fence last. No ordinary replay of a partial commit.
  cmp -s "$pending_stable" "$history/production-intent" || fail 'pending intent changed during commit'
  mv -T -- "$pending_stable" "$history/native-stable-transition-pending" ||
    fail 'pending intent archive incomplete'
}

# Read-only phase classification. A partial write is never a resume point.
# The caller owns the lifecycle lock, intent validation and runtime checks.
native_cloud_stable_phase() (
  [[ $# -eq 3 ]] || return 1
  local history="$1" expected_intent="$2" fresh_proof="$3" marker
  local pending_stable="$KAORI_STATE_DIR/native-stable-transition-pending"
  local -a physical_markers=(native-physical-checkpoint-pending native-physical-checkpoint-captured
    native-physical-restore-proof-attempted native-physical-restore-proof-verified
    native-physical-recovery-pointer native-physical-recovery-lineage)
  local -a commit_markers=(production-intent recovery-admission edge-admission new-qualification completed native-stable-transition-pending)
  [[ "$fresh_proof" =~ ^[0-9a-f]{64}$ &&
     "$history" = "$KAORI_STATE_DIR/native-cloud-stable-history-$fresh_proof" ]] || return 1
  native_cloud_stable_private_dir "$history" || return 1
  for marker in previous-release.env previous-qualification infrastructure-identity capture-intent "${physical_markers[@]}"; do
    native_cloud_stable_private_file "$history/$marker" || return 1
  done
  cmp -s "$history/capture-intent" <(printf '%s\n' "$expected_intent") || return 1
  native_cloud_stable_private_file "$qualified" &&
    native_cloud_stable_private_file "$KAORI_RELEASE_ENV_FILE" || return 1
  if [[ -e "$pending_stable" || -L "$pending_stable" ]]; then
    native_cloud_stable_private_file "$pending_stable" &&
      cmp -s "$pending_stable" "$history/capture-intent" &&
      cmp -s "$qualified" "$history/previous-qualification" || return 1
    for marker in "${commit_markers[@]}"; do
      [[ ! -e "$history/$marker" && ! -L "$history/$marker" ]] || return 1
    done
    for marker in "${physical_markers[@]}"; do
      native_cloud_stable_private_file "$KAORI_STATE_DIR/$marker" &&
        cmp -s "$KAORI_STATE_DIR/$marker" "$history/$marker" || return 1
    done
    if [[ ! -e "$history/activation-attempted" && ! -L "$history/activation-attempted" &&
          ! -e "$history/activation-verified" && ! -L "$history/activation-verified" ]]; then
      cmp -s "$KAORI_RELEASE_ENV_FILE" "$history/previous-release.env" || return 1
      printf '%s\n' capture-ready
      return 0
    fi
    native_cloud_stable_private_file "$history/activation-attempted" &&
      native_cloud_stable_private_file "$history/activation-verified" || return 1
    ! cmp -s "$KAORI_RELEASE_ENV_FILE" "$history/previous-release.env" || return 1
    printf '%s\n' commit-ready
    return 0
  fi
  # A completed directory alone is insufficient: the archived fence and
  # every commit record must exist, and no live physical marker may remain.
  for marker in "${commit_markers[@]}" activation-attempted activation-verified; do
    native_cloud_stable_private_file "$history/$marker" || return 1
  done
  for marker in "${physical_markers[@]}"; do
    [[ ! -e "$KAORI_STATE_DIR/$marker" && ! -L "$KAORI_STATE_DIR/$marker" ]] || return 1
  done
  cmp -s "$history/production-intent" "$history/capture-intent" &&
    cmp -s "$history/native-stable-transition-pending" "$history/capture-intent" &&
    cmp -s "$history/new-qualification" "$qualified" &&
    cmp -s "$history/completed" "$qualified" &&
    cmp -s "$history/activation-verified" "$qualified" || return 1
  ! cmp -s "$KAORI_RELEASE_ENV_FILE" "$history/previous-release.env" || return 1
  printf '%s\n' committed
)

# Read-only committed receipt verification. Historical proof integrity,
# independent recovery and edge authenticity still belong to the caller.
# This helper is not a publication authority or a runtime health check.
verify_native_cloud_stable_committed_state() (
  [[ $# -eq 10 ]] || return 1
  local stable_version="$1" rc_tag="$2" main_sha="$3" prior_proof="$4" fresh_proof="$5"
  local run_id="$6" run_attempt="$7" evidence="$8" recovery_evidence="$9" edge_evidence="${10}"
  local history rc_profile intent stable_binding marker count=0 candidate
  [[ "$version" = "v$stable_version" && "$fresh_proof" =~ ^[0-9a-f]{64}$ &&
     "$fresh_proof" != "$prior_proof" &&
     "$evidence" != "$recovery_evidence" && "$evidence" != "$edge_evidence" &&
     "$recovery_evidence" != "$edge_evidence" ]] || return 1
  for marker in native-install-pending native-upgrade-pending native-upgrade-transition native-recovery-fence \
    archive-activation-pending report-activation-pending native-stable-transition-pending; do
    [[ ! -e "$KAORI_STATE_DIR/$marker" && ! -L "$KAORI_STATE_DIR/$marker" ]] || return 1
  done
  history="$KAORI_STATE_DIR/native-cloud-stable-history-$fresh_proof"
  native_cloud_stable_private_dir "$history" || return 1
  native_cloud_stable_private_file "$history/previous-release.env" || return 1
  rc_profile=$(native_cloud_profile_for_receipt "$history/previous-release.env") || return 1
  intent=$(version="$rc_tag" profile="$rc_profile" native_cloud_stable_intent_identity \
    "$stable_version" "$main_sha" "$prior_proof" "$run_id" "$run_attempt") || return 1
  [[ "$(native_cloud_stable_phase "$history" "$intent $evidence" "$fresh_proof")" = committed ]] || return 1
  for marker in production-intent recovery-admission edge-admission; do
    native_cloud_stable_private_file "$history/$marker" || return 1
  done
  verify_native_cloud_stable_admission_file "$history/production-intent" "$intent" "$evidence" &&
    verify_native_cloud_stable_admission_file "$history/recovery-admission" "$intent $fresh_proof" "$recovery_evidence" &&
    verify_native_cloud_stable_admission_file "$history/edge-admission" "$intent $fresh_proof" "$edge_evidence" || return 1
  cmp -s "$history/activation-attempted" <(printf '%s %s %s\n' "$intent" "$fresh_proof" "$recovery_evidence") || return 1
  stable_binding=$(render_native_cloud_stable_qualification "$history/previous-release.env" \
    "$history/previous-qualification" "$rc_tag" "$stable_version") || return 1
  cmp -s "$qualified" <(printf '%s\n' "$stable_binding") || return 1
  verify_native_cloud_stable_prior_history "$prior_proof" "$project $sha $image $rc_profile $cluster" || return 1
  verify_native_cloud_stable_recovery_lineage "$history" "$prior_proof" "$fresh_proof" \
    "$project $sha $image $rc_profile $cluster" || return 1
  # Exactly one completed history may claim the current qualification.
  for candidate in "$KAORI_STATE_DIR"/native-cloud-stable-history-*; do
    [[ -e "$candidate" || -L "$candidate" ]] || continue
    native_cloud_stable_private_dir "$candidate" || return 1
    if [[ -e "$candidate/completed" || -L "$candidate/completed" ]]; then
      native_cloud_stable_private_file "$candidate/completed" || return 1
      if cmp -s "$candidate/completed" "$qualified"; then
        count=$((count+1))
      fi
    else
      return 1
    fi
  done
  [[ "$count" = 1 ]] || return 1
  printf '%s\n' 'NATIVE_STABLE_COMMITTED_STATE=PASS; RUNTIME_AND_EDGE_OBSERVATION=REQUIRED'
)

# A stable no-op must prove the actual running fleet, not only the receipt.
# Keep this strictly observational: no compose run, exec-based application
# validation, restart, network connect or provider credential operation.
verify_native_cloud_stable_running_inventory() {
  local service cid health ports expected actual
  local -a observed=()
  [[ "$project" = kaori-app-cloud && "$external_postgres" = false &&
     "$KAORI_NETWORK_NAME" = kaori-app-cloud &&
     "${#app[@]}" = 12 && "${#infrastructure[@]}" = 3 ]] || return 1
  for service in "${infrastructure[@]}" "${app[@]}"; do
    cid=$("${compose[@]}" ps -q "$service") || return 1
    [[ "$cid" =~ ^[0-9a-f]{12,64}$ &&
       "$(docker inspect --format '{{.State.Status}}' "$cid")" = running &&
       "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$cid")" = "$service" ]] || return 1
    observed+=("$cid")
    health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid") || return 1
    case "$service" in
      web|postgres|redis) [[ "$health" = healthy ]] || return 1 ;;
      *) [[ "$health" = healthy || "$health" = none ]] || return 1 ;;
    esac
    # This target publishes only through the shared edge, never host ports.
    ports=$(docker inspect --format '{{json .NetworkSettings.Ports}}' "$cid") || return 1
    [[ -n "$ports" && "$ports" != *HostPort* ]] || return 1
  done
  actual=$(docker ps -q --no-trunc --filter "label=com.docker.compose.project=$project") || return 1
  # Compose may use abbreviated IDs. Resolve them before comparing the entire
  # project inventory; reject extra running containers and duplicate IDs.
  local -a canonical=()
  for cid in "${observed[@]}"; do
    cid=$(docker inspect --format '{{.Id}}' "$cid") || return 1
    [[ "$cid" =~ ^[0-9a-f]{64}$ ]] || return 1
    canonical+=("$cid")
  done
  [[ "$(printf '%s\n' "${canonical[@]}" | LC_ALL=C sort -u | wc -l)" = 15 ]] || return 1
  expected=$(printf '%s\n' "${canonical[@]}" | LC_ALL=C sort) || return 1
  [[ "$(printf '%s\n' "$actual" | LC_ALL=C sort)" = "$expected" ]]
}

# Internal local observation only; never a substitute for protected-main
# admission or externally observed edge readiness. The fixed dispatcher must
# independently establish checkout/transport authority before invoking this.
observe_native_cloud_stable_runtime() (
  [[ $# -eq 10 ]] || return 1
  local history fresh_proof="$5" rc_tag="$2"
  local action=--native-doctor
  [[ "$EUID" = 0 && "$project" = kaori-app-cloud &&
     "$KAORI_STATE_DIR" = /var/lib/kaori/targets/kaori-app-cloud/deploy-state &&
     "$KAORI_RELEASE_ENV_FILE" = "$KAORI_STATE_DIR/candidate-release.env" &&
     "$qualified" = "$KAORI_STATE_DIR/native-qualified" &&
     "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" ]] &&
    flock -n 8 || return 1
  verify_native_cloud_stable_source_identity "$3" "$rc_tag" || return 1
  verify_native_cloud_stable_committed_state "$@" || return 1
  history="$KAORI_STATE_DIR/native-cloud-stable-history-$fresh_proof"
  # OCI identity remains the accepted RC, not the stable runtime version.
  [[ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")" = "$sha" &&
     "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "$image")" = "$rc_tag" &&
     "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.source"}}' "$image")" = https://github.com/OXY7O/KAORI &&
     "$(docker image inspect --format '{{.Created}}' "$image")" = "$APP_BUILD_DATE" ]] || return 1
  verify_container_identity
  verify_native_cloud_stable_running_inventory || return 1
  verify_native_application_release_env "${app[@]}"
  [[ "$(physical_infrastructure_identity)" = "$(cat "$history/infrastructure-identity")" ]] || return 1
  observe || return 1
  [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] || return 1
  printf '%s\n' 'NATIVE_STABLE_RUNTIME_OBSERVATION=PASS; EXTERNAL_EDGE_AND_RELEASE_AUTHORITY=REQUIRED'
)

commit_native_cloud_stable_qualification() {
  [[ $# -eq 10 ]] || fail 'exact stable commit inputs required'
  local stable_version="$1" rc_tag="$2" main_sha="$3" prior_proof="$4" fresh_proof="$5"
  local run_id="$6" run_attempt="$7" evidence="$8" recovery_evidence="$9" edge_evidence="${10}"
  local marker history rc_binding stable_binding intent rc_profile file
  local pending_stable="$KAORI_STATE_DIR/native-stable-transition-pending"
  [[ "$EUID" = 0 && "$project" = kaori-app-cloud &&
     "$KAORI_STATE_DIR" = /var/lib/kaori/targets/kaori-app-cloud/deploy-state &&
     "$KAORI_RELEASE_ENV_FILE" = "$KAORI_STATE_DIR/candidate-release.env" &&
     "$qualified" = "$KAORI_STATE_DIR/native-qualified" &&
     "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" ]] &&
    flock -n 8 || fail 'private Cloud lifecycle lock required'
  [[ "$version" = "v$stable_version" && "$prior_proof" =~ ^[0-9a-f]{64}$ &&
     "$fresh_proof" =~ ^[0-9a-f]{64}$ && "$prior_proof" != "$fresh_proof" ]] ||
    fail 'stable commit identity differs'
  history="$KAORI_STATE_DIR/native-cloud-stable-history-$fresh_proof"
  native_cloud_stable_private_dir "$history" || fail 'prepared stable history required'
  for file in "$pending_stable" "$qualified" "$history/previous-release.env" "$history/previous-qualification"; do
    native_cloud_stable_private_file "$file" || fail 'private stable transition receipt required'
  done
  cmp -s "$qualified" "$history/previous-qualification" || fail 'original qualification no longer active'
  rc_profile=$(native_cloud_profile_for_receipt "$history/previous-release.env") || fail 'original profile unavailable'
  rc_binding="$project $sha $image $rc_profile $cluster"
  intent=$(version="$rc_tag" profile="$rc_profile" native_cloud_stable_intent_identity \
    "$stable_version" "$main_sha" "$prior_proof" "$run_id" "$run_attempt") || fail 'stable commit intent differs'
  verify_native_cloud_stable_admission_file \
    /etc/kaori/targets/kaori-app-cloud/native-cloud-stable-admission "$intent" "$evidence" ||
    fail 'production admission differs at commit'
  cmp -s "$pending_stable" <(printf '%s %s\n' "$intent" "$evidence") ||
    fail 'pending production intent differs'
  [[ "$(native_cloud_stable_phase "$history" "$intent $evidence" "$fresh_proof")" = commit-ready ]] ||
    fail 'stable transition not ready for commit; independent disposition required'
  # This separate root-owned policy binds the actual fresh proof. A matching
  # line is not evidence of recovery by itself; the caller must verify the
  # linked independent recovery and edge acceptance before invoking commit.
  [[ "$evidence" != "$recovery_evidence" && "$evidence" != "$edge_evidence" && "$recovery_evidence" != "$edge_evidence" ]] ||
    fail 'distinct production, recovery and edge evidence required'
  verify_native_cloud_stable_admission_file \
    /etc/kaori/targets/kaori-app-cloud/native-cloud-stable-recovery-admission \
    "$intent $fresh_proof" "$recovery_evidence" || fail 'fresh independent recovery admission required'
  verify_native_cloud_stable_admission_file \
    /etc/kaori/targets/kaori-app-cloud/native-cloud-stable-edge-admission \
    "$intent $fresh_proof" "$edge_evidence" || fail 'independent edge admission required'
  verify_native_cloud_stable_source_identity "$main_sha" "$rc_tag" || fail 'reviewed source or installed implementation differs'
  verify_native_cloud_stable_prior_history "$prior_proof" "$rc_binding" || fail 'historical RC upgrade proof differs'
  verify_native_cloud_stable_recovery_lineage "$history" "$prior_proof" "$fresh_proof" "$rc_binding" ||
    fail 'fresh recovery lineage differs'
  local -a markers=(native-physical-checkpoint-pending native-physical-checkpoint-captured
    native-physical-restore-proof-attempted native-physical-restore-proof-verified
    native-physical-recovery-pointer native-physical-recovery-lineage)
  for marker in "${markers[@]}"; do
    native_cloud_stable_private_file "$KAORI_STATE_DIR/$marker" &&
      cmp -s "$KAORI_STATE_DIR/$marker" "$history/$marker" ||
      fail 'live physical marker differs from committed history'
  done
  stable_binding=$(render_native_cloud_stable_qualification "$history/previous-release.env" \
    "$history/previous-qualification" "$rc_tag" "$stable_version") || fail 'stable qualification differs'
  for marker in capture-intent infrastructure-identity activation-attempted activation-verified; do
    native_cloud_stable_private_file "$history/$marker" || fail 'stable activation evidence missing'
  done
  cmp -s "$history/capture-intent" "$pending_stable" &&
    cmp -s "$history/activation-attempted" <(printf '%s %s %s\n' "$intent" "$fresh_proof" "$recovery_evidence") &&
    cmp -s "$history/activation-verified" <(printf '%s\n' "$stable_binding") &&
    [[ "$(physical_infrastructure_identity)" = "$(cat "$history/infrastructure-identity")" ]] ||
    fail 'stable activation evidence or infrastructure differs'
  # Recheck actual local runtime and provider before committing. External
  # edge readiness and independent restore remain caller-owned authorities.
  verify_container_identity
  verify_native_application_release_env "${app[@]}"
  observe || fail 'provider unavailable before stable commit'
  verify_all
  persist_native_cloud_stable_qualification "$history" "$stable_binding" "$intent" "$evidence" \
    "$intent $fresh_proof $recovery_evidence" "$intent $fresh_proof $edge_evidence"
}

# Internal first phase, never a dispatcher action. The caller must verify
# protected-main approval, accepted RC artifact and historical archive proof
# before invoking it. Capture leaves writers stopped and the fence retained.
prepare_native_cloud_stable_capture() {
  [[ $# -eq 6 ]] || fail 'exact stable capture intent required'
  local stable_version="$1" main_sha="$2" prior_proof="$3" run_id="$4" run_attempt="$5" evidence="$6"
  local old_infra derived fresh_proof history marker
  local action=--native-cloud-stable-capture-internal cloud_stable_capture_authorized=false
  begin_native_cloud_stable_transition "$stable_version" "$main_sha" "$prior_proof" "$run_id" "$run_attempt" "$evidence"
  cloud_stable_capture_authorized=true
  old_infra=$(physical_infrastructure_identity) || fail 'infrastructure identity unavailable'
  [[ "$(grep -c ' true ' <<< "$old_infra")" = 3 ]] || fail 'infrastructure not running'
  capture_native_physical_checkpoint_candidate
  verify_native_physical_restore_candidate
  private_checkpoint_file "$KAORI_STATE_DIR/native-physical-recovery-pointer"
  derived=$(cat "$KAORI_STATE_DIR/native-physical-recovery-pointer") || fail 'fresh checkpoint unavailable'
  private_checkpoint_file "$derived/SHA256SUMS"
  fresh_proof=$(sha256sum "$derived/SHA256SUMS" | cut -d ' ' -f1) || fail 'fresh checkpoint hash unavailable'
  [[ "$(physical_infrastructure_identity)" = "$old_infra" ]] || fail 'infrastructure changed during capture'
  verify_native_cloud_stable_recovery_lineage "$KAORI_STATE_DIR" "$prior_proof" "$fresh_proof" "$binding $cluster" ||
    fail 'fresh accepted RC recovery lineage differs'
  history="$KAORI_STATE_DIR/native-cloud-stable-history-$fresh_proof"
  mkdir -m 700 -- "$history" || fail 'stable transition history already exists'
  record "$history/previous-qualification" "$(cat "$qualified")"
  record "$history/previous-release.env" "$(cat "$KAORI_RELEASE_ENV_FILE")"
  record "$history/infrastructure-identity" "$old_infra"
  record "$history/capture-intent" "$(cat "$KAORI_STATE_DIR/native-stable-transition-pending")"
  local -a markers=(native-physical-checkpoint-pending native-physical-checkpoint-captured
    native-physical-restore-proof-attempted native-physical-restore-proof-verified
    native-physical-recovery-pointer native-physical-recovery-lineage)
  for marker in "${markers[@]}"; do
    private_checkpoint_file "$KAORI_STATE_DIR/$marker"
    record "$history/$marker" "$(cat "$KAORI_STATE_DIR/$marker")"
  done
  invalidate_latest_checkpoint
  printf 'NATIVE_STABLE_CAPTURE=PASS; FRESH_PROOF=%s; RUNTIME=FENCED; INDEPENDENT_RECOVERY=REQUIRED\n' "$fresh_proof"
}

# Isolated file replacement with no service or qualification mutation.
# Only the already-fenced activation phase may call this storage helper.
install_native_cloud_stable_receipt() {
  [[ $# -eq 3 ]] || fail 'exact stable receipt inputs required'
  local original="$1" stable_version="$2" rc_tag="$3" receipt proposed
  native_cloud_stable_private_file "$original" &&
    native_cloud_stable_private_file "$KAORI_RELEASE_ENV_FILE" &&
    cmp -s "$original" "$KAORI_RELEASE_ENV_FILE" || fail 'original RC receipt differs'
  proposed=$(render_native_stable_release_receipt "$original" "$image" "$sha" "$rc_tag" "$stable_version" "$APP_BUILD_DATE") ||
    fail 'stable receipt identity differs'
  receipt=$(mktemp "$KAORI_STATE_DIR/.candidate-release.XXXXXX") || fail 'receipt temp unavailable'
  printf '%s\n' "$proposed" > "$receipt" || fail 'receipt write failed'
  chmod 600 "$receipt" || fail 'receipt permissions failed'
  mv -T -- "$receipt" "$KAORI_RELEASE_ENV_FILE" || fail 'stable receipt replacement failed'
}

# Internal second phase: independently admitted fresh recovery must already
# be verified by the caller. No ordinary resume, no migration, no edge
# mutation, no qualification commit. Only the separate commit phase unfences.
activate_native_cloud_stable_candidate() {
  [[ $# -eq 8 ]] || fail 'exact stable activation intent required'
  local stable_version="$1" main_sha="$2" prior_proof="$3" fresh_proof="$4"
  local run_id="$5" run_attempt="$6" evidence="$7" recovery_evidence="$8"
  local history intent marker old_infra old_cluster rc_tag old_sha old_image old_date
  local pending_stable="$KAORI_STATE_DIR/native-stable-transition-pending"
  [[ "$EUID" = 0 && "$project" = kaori-app-cloud &&
     "$KAORI_STATE_DIR" = /var/lib/kaori/targets/kaori-app-cloud/deploy-state &&
     "$KAORI_RELEASE_ENV_FILE" = "$KAORI_STATE_DIR/candidate-release.env" &&
     "$qualified" = "$KAORI_STATE_DIR/native-qualified" &&
     "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" ]] &&
    flock -n 8 || fail 'private Cloud lifecycle lock required'
  require_qualified
  [[ "$fresh_proof" =~ ^[0-9a-f]{64}$ && "$fresh_proof" != "$prior_proof" &&
     "$evidence" != "$recovery_evidence" ]] || fail 'fresh recovery identity required'
  intent=$(native_cloud_stable_intent_identity "$stable_version" "$main_sha" "$prior_proof" "$run_id" "$run_attempt") ||
    fail 'activation intent differs'
  verify_native_cloud_stable_admission_file \
    /etc/kaori/targets/kaori-app-cloud/native-cloud-stable-admission "$intent" "$evidence" ||
    fail 'production admission differs'
  verify_native_cloud_stable_admission_file \
    /etc/kaori/targets/kaori-app-cloud/native-cloud-stable-recovery-admission \
    "$intent $fresh_proof" "$recovery_evidence" || fail 'independent fresh recovery admission required'
  history="$KAORI_STATE_DIR/native-cloud-stable-history-$fresh_proof"
  native_cloud_stable_private_dir "$history" || fail 'prepared capture history required'
  for marker in previous-qualification previous-release.env infrastructure-identity capture-intent; do
    native_cloud_stable_private_file "$history/$marker" || fail 'capture receipt missing'
  done
  native_cloud_stable_private_file "$pending_stable" &&
    cmp -s "$pending_stable" <(printf '%s %s\n' "$intent" "$evidence") &&
    cmp -s "$pending_stable" "$history/capture-intent" &&
    cmp -s "$qualified" "$history/previous-qualification" &&
    cmp -s "$KAORI_RELEASE_ENV_FILE" "$history/previous-release.env" || fail 'prepared capture identity differs'
  [[ "$(native_cloud_stable_phase "$history" "$intent $evidence" "$fresh_proof")" = capture-ready ]] ||
    fail 'stable transition not ready for activation; independent disposition required'
  verify_native_cloud_stable_source_identity "$main_sha" "$version" || fail 'reviewed source or installed implementation differs'
  verify_native_cloud_stable_prior_history "$prior_proof" "$binding $cluster" || fail 'historical RC upgrade proof differs'
  verify_native_cloud_stable_recovery_lineage "$history" "$prior_proof" "$fresh_proof" "$binding $cluster" ||
    fail 'fresh recovery lineage differs'
  local -a markers=(native-physical-checkpoint-pending native-physical-checkpoint-captured
    native-physical-restore-proof-attempted native-physical-restore-proof-verified
    native-physical-recovery-pointer native-physical-recovery-lineage)
  for marker in "${markers[@]}"; do
    native_cloud_stable_private_file "$KAORI_STATE_DIR/$marker" &&
      cmp -s "$KAORI_STATE_DIR/$marker" "$history/$marker" || fail 'live capture marker differs'
  done
  old_infra=$(cat "$history/infrastructure-identity")
  [[ "$(physical_infrastructure_identity)" = "$old_infra" ]] || fail 'infrastructure continuity differs'
  assert_native_physical_storage_only
  observe || fail 'provider unavailable before activation'
  [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] ||
    fail 'provider continuity differs'
  old_cluster="$cluster"
  old_sha="$sha"
  old_image="$image"
  old_date="$APP_BUILD_DATE"
  rc_tag="$version"
  record "$history/activation-attempted" "$intent $fresh_proof $recovery_evidence"
  install_native_cloud_stable_receipt "$history/previous-release.env" "$stable_version" "$rc_tag"
  identity=("$old_image" "$old_sha" "v$stable_version")
  source "$SCRIPT_DIR/native-preflight.sh" "${identity[@]}"
  [[ "$sha" = "$old_sha" && "$image" = "$old_image" && "$APP_BUILD_DATE" = "$old_date" ]] ||
    fail 'artifact identity changed during stable activation'
  profile=$(native_cloud_profile_for_receipt "$KAORI_RELEASE_ENV_FILE") || fail 'stable profile unavailable'
  binding="$project $sha $image $profile"
  cluster="$old_cluster"
  recreate_native_cloud_application "$old_infra"
  record "$history/activation-verified" "$binding $cluster"
  echo 'NATIVE_STABLE_RUNTIME=PASS; QUALIFICATION=NOT_COMMITTED; EDGE_ACCEPTANCE=REQUIRED'
}

upgrade_native_cloud_candidate() {
  local cloud_upgrade_authorized=false
  local next_image="${next_identity[0]}" next_sha="${next_identity[1]}" next_version="${next_identity[2]}"
  local next_date old_cluster old_infra history derived derived_hash receipt marker
  preflight_native_cloud_upgrade
  require_native_cloud_upgrade_admission
  [[ ! -e "$KAORI_STATE_DIR/native-upgrade-transition" && ! -L "$KAORI_STATE_DIR/native-upgrade-transition" ]] ||
    fail 'unresolved earlier transition'
  old_cluster="$cluster"
  old_infra=$(physical_infrastructure_identity) || fail 'infrastructure identity unavailable'
  next_date=$(docker image inspect --format '{{.Created}}' "$next_image")
  [[ -n "$next_date" ]] || fail 'candidate image timestamp unavailable'
  # Capture fences the source before drain. Keep all infrastructure alive.
  capture_native_physical_checkpoint_candidate
  verify_native_physical_restore_candidate
  private_checkpoint_file "$KAORI_STATE_DIR/native-physical-recovery-pointer"
  derived=$(cat "$KAORI_STATE_DIR/native-physical-recovery-pointer")
  private_checkpoint_file "$derived/SHA256SUMS"
  derived_hash=$(sha256sum "$derived/SHA256SUMS" | cut -d ' ' -f1)
  [[ "$derived_hash" =~ ^[0-9a-f]{64}$ &&
     "$(physical_infrastructure_identity)" = "$old_infra" ]] || fail 'checkpoint or infrastructure continuity differs'
  history="$KAORI_STATE_DIR/native-cloud-upgrade-history-$derived_hash"
  mkdir -m 700 -- "$history" || fail 'checkpoint transition already exists'
  record "$history/previous-qualification" "$(cat "$qualified")"
  record "$history/previous-release.env" "$(cat "$KAORI_RELEASE_ENV_FILE")"
  record "$history/transition" "$sha $image $next_sha $next_image $old_cluster"
  record "$KAORI_STATE_DIR/native-upgrade-transition" "$sha $image $next_sha $next_image $old_cluster"
  record "$KAORI_STATE_DIR/native-upgrade-pending" "$next_sha $next_image $old_cluster"
  local -a markers=(native-physical-checkpoint-pending native-physical-checkpoint-captured
    native-physical-restore-proof-attempted native-physical-restore-proof-verified
    native-physical-recovery-pointer native-physical-recovery-lineage)
  for marker in "${markers[@]}"; do
    private_checkpoint_file "$KAORI_STATE_DIR/$marker"
    record "$history/$marker" "$(cat "$KAORI_STATE_DIR/$marker")"
  done
  invalidate_latest_checkpoint
  trap 'echo "Native Cloud upgrade incomplete; preserve physical checkpoint and transition. Never replay migration or downgrade in place." >&2' ERR
  receipt=$(mktemp "$KAORI_STATE_DIR/.candidate-release.XXXXXX")
  printf 'KAORI_IMAGE=%s\nAPP_VERSION=%s\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\n' \
    "$next_image" "${next_version#v}" "$next_sha" "$next_date" > "$receipt"
  chmod 600 "$receipt"
  mv -T -- "$receipt" "$KAORI_RELEASE_ENV_FILE"
  identity=("${next_identity[@]}")
  source "$SCRIPT_DIR/native-preflight.sh" "${identity[@]}"
  profile=$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" |
    sha256sum | cut -d ' ' -f1)
  binding="$project $sha $image $profile"
  cluster="$old_cluster"
  [[ "$(physical_infrastructure_identity)" = "$old_infra" ]] || fail 'infrastructure changed before migration'
  observe || fail 'provider unavailable before migration'
  [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] || fail 'provider continuity differs'
  assert_native_physical_storage_only
  verify_registration
  version_refs
  compare_startup_material
  "${compose[@]}" run --rm --no-deps --pull never -T native-storage verify
  "${compose[@]}" run --rm --no-deps --pull never -T validate
  "${compose[@]}" run --rm --no-deps --pull never -T migrate
  "${compose[@]}" run --rm --no-deps --pull never -T db-verify
  verify_registration
  recreate_native_cloud_application "$old_infra"
  record "$history/new-qualification" "$binding $cluster"
  receipt=$(mktemp "$KAORI_STATE_DIR/.native-qualified.XXXXXX")
  printf '%s\n' "$binding $cluster" > "$receipt"
  chmod 600 "$receipt"
  mv -T -- "$receipt" "$qualified"
  # Keep every prior identity and proof. Release the global fence last.
  for marker in "${markers[@]}"; do
    private_checkpoint_file "$KAORI_STATE_DIR/$marker"
    [[ "$(cat "$KAORI_STATE_DIR/$marker")" = "$(cat "$history/$marker")" ]] || fail 'transition evidence differs'
    rm -- "$KAORI_STATE_DIR/$marker"
  done
  private_checkpoint_file "$KAORI_STATE_DIR/native-upgrade-transition"
  [[ "$(cat "$KAORI_STATE_DIR/native-upgrade-transition")" = "$(cat "$history/transition")" ]] || fail 'transition identity differs'
  rm -- "$KAORI_STATE_DIR/native-upgrade-transition"
  record "$history/completed" "$binding $cluster"
  mv -T -- "$KAORI_STATE_DIR/native-upgrade-pending" "$history/native-upgrade-pending"
  echo 'NATIVE_CLOUD_UPGRADE=PASS; infrastructure preserved; public publication and human UAT separate'
}

stop_failed_native_upgrade() {
  private_checkpoint_file "$KAORI_STATE_DIR/native-upgrade-pending"
  private_checkpoint_file "$KAORI_STATE_DIR/native-upgrade-transition"
  local old_sha old_image next_sha next_image old_cluster extra service count=0
  read -r old_sha old_image next_sha next_image old_cluster extra < "$KAORI_STATE_DIR/native-upgrade-transition"
  [[ -z "$extra" && "$(cat "$KAORI_STATE_DIR/native-upgrade-pending")" = "$next_sha $next_image $old_cluster" &&
     ( "$sha $image" = "$old_sha $old_image" || "$sha $image" = "$next_sha $next_image" ) ]] ||
    fail 'failed upgrade identity mismatch'
  [[ ! -e "$KAORI_STATE_DIR/native-recovery-fence" && ! -L "$KAORI_STATE_DIR/native-recovery-fence" ]] || fail 'source already fenced'
  confirm 'Stop failed upgrade without removing resources; exclude external writers'
  for service in "${workers[@]}"; do
    if [[ -n "$("${compose[@]}" ps -q "$service")" ]]; then count=$((count+1)); fi
  done
  if [[ "$count" = 10 ]]; then
    drain
  elif [[ "$count" = 0 ]]; then
    "${compose[@]}" stop web beat
    if [[ -n "$("${compose[@]}" ps -q redis)" ]]; then assert_broker_empty; fi
  else
    fail 'partial worker fleet; independently drain and inspect before shutdown'
  fi
  assert_no_writers
  "${compose[@]}" stop secret-store postgres redis
  [[ -z "$(docker ps -q --filter "label=com.docker.compose.project=$project")" ]] || fail 'failed source remains active'
  echo 'NATIVE_SERVER_FAILED_UPGRADE_STOP=PASS; retain receipts and restore independently'
}
