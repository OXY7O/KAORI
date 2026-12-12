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
  # Only the read-only Cloud preflight may inspect a reviewed host-only
  # transition. The existing isolated upgrade keeps its original strict gate.
  if [[ "$action" = --native-cloud-upgrade-preflight ]]; then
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
