# Late-install repair only: initial image and pending receipt remain authoritative
# until independently re-proved and the exact reviewed replacement is admitted.
# Sourced under the native lifecycle lock. No provisioning or migration replay.
resume_pending_install() {
  local old_binding="$binding" old_cluster old_ids next_image="${next_identity[0]}" next_sha="${next_identity[1]}"
  local next_version="${next_identity[2]}" next_date receipt path service
  local transition="$KAORI_STATE_DIR/native-install-repair-attempted"
  private_checkpoint_file "$pending"
  [[ "$(cat "$pending")" = "$binding" ]] || fail 'original pending install identity differs'
  for path in "$qualified" "$transition" "$KAORI_STATE_DIR/host-recovery-intent" "$KAORI_STATE_DIR/native-recovery-fence" "$KAORI_STATE_DIR/native-upgrade-pending"; do
    [[ ! -e "$path" && ! -L "$path" ]] || fail 'conflicting qualification or transition; preserve state'
  done
  private_checkpoint_file "$KAORI_STATE_DIR/host-prepared"
  [[ "$(cat "$KAORI_STATE_DIR/host-prepared")" = "$project $sha $image" ]] || fail 'host preparation identity differs'
  [[ "$next_sha" =~ ^[0-9a-f]{40}$ && "$next_sha" != "$sha" && "$next_image" != "$image" &&
     "$next_image" == */* && "$next_image" =~ @sha256:[0-9a-f]{64}$ &&
     "$next_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] || fail 'distinct exact repair identity required'
  git -C "$ROOT_DIR" merge-base --is-ancestor "$sha" "$next_sha" || fail 'repair is not a descendant'
  # Only this reviewed verifier repair and its continuation plumbing are allowed.
  # No app, migrations, Dockerfile, Compose, dependencies, or startup changes.
  while IFS= read -r path; do
    case "$path" in
      deploy/server/verify.sh|deploy/server/native-lifecycle.sh|deploy/server/native-resume-install.sh|deploy/server/deploy.sh|scripts/setup/environment.sh|deploy/server/README.md|tests/unit/test_native_setup_consolidation.py) ;;
      *) fail 'repair changes exceed late-install verifier scope' ;;
    esac
  done < <(git -C "$ROOT_DIR" diff --name-only "$sha" "$next_sha")
  [[ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$next_image")" = "$next_sha" ]] || fail 'repair image revision mismatch'
  next_date="$(docker image inspect --format '{{.Created}}' "$next_image")"
  [[ -n "$next_date" ]] || fail 'repair image build date absent'
  [[ "$(docker image inspect --format '{{.Config.User}}' "$image")" = "$(docker image inspect --format '{{.Config.User}}' "$next_image")" ]] || fail 'runtime user changed'
  # The original installation must have reached exactly the pre-Beat boundary.
  [[ -z "$("${compose[@]}" ps -a -q beat)" ]] || fail 'Beat already created; separate inspection required'
  [[ "$(docker ps -aq --filter "label=com.docker.compose.project=$project" | wc -l)" = 14 ]] || fail 'unexpected original container topology'
  local -a app=(web "${workers[@]}")
  verify_container_identity
  observe || fail 'provider unavailable'
  [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" =~ ^[0-9a-f-]{36}$ ]] || fail 'original provider not active'
  cluster="$observed_cluster"
  old_cluster="$cluster"
  old_ids="$(for service in "${infrastructure[@]}"; do "${compose[@]}" ps -a -q "$service"; done)"
  wait_infra
  # Re-prove native policy, registration, schema, DB role, and exact original
  # five protected material scopes without writing provider or database state.
  version_refs
  "${compose[@]}" run --rm --no-deps --pull never -T native-storage verify
  verify_registration
  "${compose[@]}" run --rm --no-deps --pull never -T validate
  "${compose[@]}" run --rm --no-deps --pull never -T db-verify
  [[ "$(query_db kaori 'SELECT count(*) FROM users')" != 0 ]] || fail 'administrator bootstrap not observed'
  [[ "$(query_db kaori 'SELECT count(*) FROM alembic_version')" = 1 ]] || fail 'schema head absent or ambiguous'
  # Corrected host verifier intentionally checks ORIGINAL image identity here.
  bash "$SCRIPT_DIR/verify.sh" --native-before-beat "${identity[@]}"
  confirm 'Complete pending isolated install with exact verifier-only replacement; external writers fenced and original custody retained'
  compare_startup_material
  # Durable attempt marker before any service or receipt mutation. Any interruption
  # after this point requires independent inspection; never replay initial writes.
  record "$transition" "$old_binding $old_cluster $next_sha $next_image"
  drain
  receipt="$(mktemp "$KAORI_STATE_DIR/.candidate-release.XXXXXX")"
  printf 'KAORI_IMAGE=%s\nAPP_VERSION=%s\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\n' "$next_image" "${next_version#v}" "$next_sha" "$next_date" > "$receipt"
  chmod 600 "$receipt"
  mv -T -- "$receipt" "$KAORI_RELEASE_ENV_FILE"
  identity=("${next_identity[@]}")
  source "$SCRIPT_DIR/native-preflight.sh" "${identity[@]}"
  profile="$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)"
  binding="$project $sha $image $profile"
  observe || fail 'provider unavailable after repair'
  [[ "$observed_cluster" = "$old_cluster" && "$sealed" = false ]] || fail 'provider identity changed'
  "${compose[@]}" run --rm --no-deps --pull never -T validate
  "${compose[@]}" run --rm --no-deps --pull never -T db-verify
  verify_registration
  "${compose[@]}" up -d --no-deps --pull never --force-recreate --wait web "${workers[@]}"
  verify_before_beat
  "${compose[@]}" up -d --no-deps --pull never beat
  app=(web "${workers[@]}" beat)
  verify_container_identity
  [[ "$(for service in "${infrastructure[@]}"; do "${compose[@]}" ps -a -q "$service"; done)" = "$old_ids" ]] || fail 'infrastructure container identity changed'
  verify_all
  record "$qualified" "$binding $cluster"
  rm -- "$pending"
  echo 'NATIVE_SERVER_INSTALL_RESUME=PASS; exact repaired image admitted; original infrastructure and custody preserved'
}

# Complete only an already-running, post-Beat Cloud installation. The
# original candidate identity and all independent custody remain authoritative.
# Called under the existing exclusive lifecycle lock.
finalize_pending_cloud_install() {
  local path changes receipt retirement_binding current_inventory expected_inventory
  local finalization="$KAORI_STATE_DIR/native-install-finalized"
  [[ "$project" = kaori-app-cloud && "$external_postgres" = false &&
     "$report_active" = false && "$archive_active" = false ]] || fail 'fresh bundled Cloud profile required'
  [[ "$finalize_source" != "$sha" ]] || fail 'distinct reviewed host continuation source required'
  git -C "$ROOT_DIR" merge-base --is-ancestor "$sha" "$finalize_source" || fail 'continuation is not a descendant'
  changes=$(git -C "$ROOT_DIR" diff --name-only "$sha" "$finalize_source") || fail 'continuation delta unavailable'
  [[ -n "$changes" ]] || fail 'empty continuation delta'
  while IFS= read -r path; do
    case "$path" in
      deploy/server/native-lifecycle.sh|deploy/server/native-resume-install.sh|deploy/server/deploy.sh|scripts/setup/environment.sh|deploy/server/README.md|tests/unit/test_native_setup_consolidation.py) ;;
      *) fail 'continuation changes exceed host finalization scope' ;;
    esac
  done <<< "$changes"
  private_checkpoint_file "$pending"
  [[ "$(cat "$pending")" = "$binding" ]] || fail 'original pending install identity differs'
  private_checkpoint_file "$KAORI_STATE_DIR/host-prepared"
  [[ "$(cat "$KAORI_STATE_DIR/host-prepared")" = "$project $sha $image" ]] || fail 'host preparation identity differs'
  for path in "$qualified" "$finalization" "$KAORI_STATE_DIR/native-install-repair-attempted" \
    "$KAORI_STATE_DIR/host-recovery-intent" "$KAORI_STATE_DIR/native-recovery-fence" \
    "$KAORI_STATE_DIR/native-upgrade-pending" "$KAORI_STATE_DIR/archive-activation-pending" \
    "$KAORI_STATE_DIR/report-activation-pending"; do
    [[ ! -e "$path" && ! -L "$path" ]] || fail 'conflicting qualification or transition; preserve state'
  done
  observe || fail 'provider unavailable'
  [[ "$initialized" = true && "$sealed" = false ]] || fail 'original provider not active'
  cluster="$observed_cluster"
  retirement_binding=$(independent_retirement_binding) || fail 'original retirement binding unavailable'
  for receipt in native-operator-enrollment-attempted native-operator-pre-retirement native-operator-post-retirement; do
    private_checkpoint_file "$KAORI_STATE_DIR/$receipt"
    printf '%s\n' "$retirement_binding" | cmp -s - "$KAORI_STATE_DIR/$receipt" ||
      fail 'independent recovery evidence differs'
  done
  expected_inventory=$(printf '%s\n' "${infrastructure[@]}" "${app[@]}" | sort)
  current_inventory=$(docker ps --filter "label=com.docker.compose.project=$project" \
    --format '{{.Label "com.docker.compose.service"}}' | sort) || fail 'target inventory unavailable'
  [[ "$current_inventory" = "$expected_inventory" ]] || fail 'expected complete running post-Beat topology'
  verify_container_identity
  confirm 'Finalize the existing private Cloud installation without replay or image replacement'
  wait_infra
  version_refs
  verify_registration
  compare_startup_material
  verify_all
  observe || fail 'provider unavailable after verification'
  [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] ||
    fail 'provider identity changed during finalization'
  verify_container_identity
  current_inventory=$(docker ps --filter "label=com.docker.compose.project=$project" \
    --format '{{.Label "com.docker.compose.service"}}' | sort) || fail 'target inventory unavailable'
  [[ "$current_inventory" = "$expected_inventory" ]] || fail 'target inventory changed during finalization'
  [[ "$(independent_retirement_binding)" = "$retirement_binding" ]] || fail 'retirement binding changed'
  for receipt in native-operator-enrollment-attempted native-operator-pre-retirement native-operator-post-retirement; do
    private_checkpoint_file "$KAORI_STATE_DIR/$receipt"
    printf '%s\n' "$retirement_binding" | cmp -s - "$KAORI_STATE_DIR/$receipt" ||
      fail 'independent recovery evidence changed'
  done
  record "$finalization" "$retirement_binding $finalize_source"
  record "$qualified" "$binding $cluster"
  rm -- "$pending"
  echo 'NATIVE_CLOUD_INSTALL_FINALIZE=PASS; original image and independent custody preserved; no public activation'
}
