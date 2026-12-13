# Shared server candidate checkpoint/recovery actions (#5659).
# Loaded only by native-lifecycle.sh after target preflight and lock.
checkpoint_manifest_v1=(kaori.dump openbao.dump instance.tar source-project source-sha app-image
  provider-image postgres-image redis-image cluster-id startup-versions app-config.sha256 checkpoint-format)
checkpoint_manifest=("${checkpoint_manifest_v1[@]}" archive-recovery-catalog.json)
# Independent OpenBao authority proof (#5968). These helpers are intentionally
# not dispatched until the exact provider and lifecycle candidate are qualified.
independent_recovery_model() {
  [[ "${KAORI_NETWORK_NAME:-}" = "$project" &&
     "${KAORI_COMPOSE_PROJECT:-}" = "$project" &&
     "${KAORI_IMAGE:-}" = "$image" &&
     "$(readlink -- "/proc/$$/fd/8")" = "$KAORI_STATE_DIR/native-lifecycle.lock" ]] ||
    fail 'independent recovery target, image or lifecycle lock differs'
  flock -n 8 || fail 'independent recovery lifecycle lock unavailable'
  [[ -z "${COMPOSE_REMOVE_ORPHANS:-}${COMPOSE_FILE:-}${COMPOSE_ENV_FILES:-}${COMPOSE_PROFILES:-}" ]] ||
    fail 'ambient Compose override refused for independent recovery'
  observe && [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] ||
    fail 'independent recovery provider identity differs'
  recovery_operator=(docker compose --project-directory "$ROOT_DIR" --env-file "$deploy_env"
    --project-name "$project" --profile native-recovery-operator
    -f "$SCRIPT_DIR/secret-store/compose.native-recovery-operator.yml")
  local services volumes
  "${recovery_operator[@]}" config --quiet ||
    fail 'independent recovery operator model not qualified'
  services=$("${recovery_operator[@]}" config --services) &&
    volumes=$("${recovery_operator[@]}" config --volumes) ||
    fail 'independent recovery operator inventory unavailable'
  [[ "$services" = native-recovery-operator && -z "$volumes" ]] ||
    fail 'independent recovery operator model not qualified'
  # The verified operator-only model intentionally excludes running
  # infrastructure and proxy containers in the same project. Scope Compose's
  # orphan detection override to this model, never to the normal runtime.
  # Do not remove siblings or suppress any other Compose error/warning.
  recovery_presentation=()
  if [[ "${fresh_install_authorized:-false}" = true && "${KAORI_TECHNICAL_OUTPUT:-0}" != 1 ]]; then
    recovery_operator=(env COMPOSE_IGNORE_ORPHANS=true COMPOSE_REMOVE_ORPHANS=false "${recovery_operator[@]}")
    recovery_presentation=(-e KAORI_TECHNICAL_OUTPUT=0)
  fi
}
independent_recovery_proof() (
  independent_recovery_model
  local proof_action=verify-recovery
  if [[ "${fresh_install_authorized:-false}" = true ]]; then
    independent_retirement_binding >/dev/null || fail 'installation recovery binding unavailable'
    proof_action=verify-install-recovery
  fi
  "${recovery_operator[@]}" run --rm --no-deps --pull never "${recovery_presentation[@]}" native-recovery-operator "$proof_action" "$cluster" ||
    fail 'independent recovery proof incomplete; preserve custody'
)
independent_retirement_binding() {
  private_checkpoint_file "$pending"
  printf '%s\n' "$binding" | cmp -s - "$pending" ||
    fail 'initial retirement pending binding differs'
  [[ "$cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     ! -e "$qualified" && ! -L "$qualified" ]] ||
    fail 'initial retirement requires exact pending bootstrap'
  printf '%s %s\n' "$binding" "$cluster"
}
independent_recovery_before_retirement() (
  set +x
  set +a
  unset recovery_password recovery_confirmation
  local recovery_password recovery_confirmation
  local LC_ALL=C
  [[ -t 0 && -t 1 && -n "${bootstrap_root:-}" ]] || fail 'private installer authority required'
  independent_recovery_model
  assert_no_writers
  local retirement_binding receipt
  retirement_binding=$(independent_retirement_binding) || fail 'initial retirement binding unavailable'
  for receipt in native-operator-enrollment-attempted native-operator-pre-retirement native-operator-post-retirement; do
    [[ ! -e "$KAORI_STATE_DIR/$receipt" && ! -L "$KAORI_STATE_DIR/$receipt" ]] ||
      fail 'independent enrollment already attempted; preserve custody'
  done
  confirm 'Enroll independent native recovery operator before initial root retirement' install-intent
  printf 'Set the independent recovery operator password. This is separate from the application administrator.\n'
  # Validate before committing the durable attempt receipt; no provider call on invalid input.
  while :; do
    read -r -s -p 'Independent OpenBao operator password (32-64 printable non-space ASCII characters): ' recovery_password </dev/tty ||
      fail 'independent password input incomplete'
    printf '\n' >/dev/tty
    if [[ ! "$recovery_password" =~ ^[!-~]{32,64}$ || "$recovery_password" = "$bootstrap_root" ]]; then
      printf '%s\n' 'Choose a distinct password of 32-64 printable non-space ASCII characters.' >&2
      unset recovery_password
      continue
    fi
    read -r -s -p 'Confirm independent OpenBao operator password: ' recovery_confirmation </dev/tty ||
      fail 'independent password confirmation incomplete'
    printf '\n' >/dev/tty
    if [[ "$recovery_password" = "$recovery_confirmation" ]]; then break; fi
    printf '%s\n' 'Passwords do not match. Enter the independent operator password again.' >&2
    unset recovery_password recovery_confirmation
  done
  record "$KAORI_STATE_DIR/native-operator-enrollment-attempted" "$retirement_binding"
  printf '%s\n' "$project" "$bootstrap_root" "$recovery_password" "$recovery_confirmation" |
    "${recovery_operator[@]}" run --rm --no-deps --pull never -T "${recovery_presentation[@]}" native-recovery-operator enroll-installer-stdin "$cluster" ||
    fail 'independent enrollment incomplete; preserve initial authority and target'
  unset recovery_password recovery_confirmation
  printf 'Recovery verification 1/2: prove access before retiring initial authority.\n'
  independent_recovery_proof
  record "$KAORI_STATE_DIR/native-operator-pre-retirement" "$retirement_binding"
)
independent_recovery_after_retirement() (
  set +x
  set +a
  [[ ! -v bootstrap_root ]] || fail 'transient initial authority must be unset'
  independent_recovery_model
  assert_no_writers
  local retirement_binding receipt retirement_result="${1:-}"
  [[ $# = 1 ]] || fail 'initial root retirement evidence required'
  retirement_binding=$(independent_retirement_binding) || fail 'initial retirement binding unavailable'
  for receipt in native-operator-enrollment-attempted native-operator-pre-retirement; do
    private_checkpoint_file "$KAORI_STATE_DIR/$receipt"
    printf '%s\n' "$retirement_binding" | cmp -s - "$KAORI_STATE_DIR/$receipt" ||
      fail 'independent pre-retirement evidence differs'
  done
  [[ ! -e "$KAORI_STATE_DIR/native-operator-post-retirement" &&
     ! -L "$KAORI_STATE_DIR/native-operator-post-retirement" ]] ||
    fail 'post-retirement proof already recorded'
  [[ "$(grep -Fxc 'ROOT_TOKEN_RETIREMENT=PASS' <<< "$retirement_result")" = 1 &&
     "$(grep -Fxc 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$retirement_result")" = 1 ]] ||
    fail 'initial root retirement evidence missing'
  printf 'Recovery verification 2/2: independently prove access after retiring initial authority.\n'
  independent_recovery_proof
  record "$KAORI_STATE_DIR/native-operator-post-retirement" "$retirement_binding"
)
# Candidate only: use the existing bundled recovery service and its narrowly
# scoped input/output mounts, not the independent CA-only operator service.
independent_recover_startup_candidate() (
  set +x
  set +a
  [[ "${external_postgres:-false}" = false ]] ||
    fail 'External startup recovery requires separately qualified database authority'
  [[ "$(readlink -- "/proc/$$/fd/9")" = "$source_state/native-lifecycle.lock" ]] &&
    flock -n 9 || fail 'independent recovery source lock unavailable'
  local receipt running
  for receipt in "$pending" "$KAORI_STATE_DIR/native-restore-data-ready" \
    "$KAORI_STATE_DIR/native-restore-material-attempted" "$source_state/native-recovery-fence"; do
    private_checkpoint_file "$receipt"
  done
  [[ "$(cat "$pending")" = "$recovery_binding" &&
     "$(cat "$KAORI_STATE_DIR/native-restore-data-ready")" = "$recovery_binding" &&
     "$(cat "$KAORI_STATE_DIR/native-restore-material-attempted")" = "$recovery_binding" &&
     "$(cat "$source_state/native-recovery-fence")" = "$project $cluster $checkpoint_hash" &&
     ! -e "$qualified" && ! -L "$qualified" ]] ||
    fail 'independent startup recovery requires exact fenced restore boundary'
  independent_recovery_model
  assert_no_writers
  running=$(docker ps -q --filter "label=com.docker.compose.project=$source_project") ||
    fail 'recovery source inventory unavailable'
  [[ -z "$running" ]] || fail 'recovery source is not stopped'
  "${compose[@]}" run --rm --no-deps --pull never --entrypoint python native-startup-recover \
    -m scripts.openbao_native_recovery recover-startup "$cluster" "${refs[@]}" ||
    fail 'independent startup recovery incomplete; preserve attempt and output'
  record "$KAORI_STATE_DIR/native-restore-material-recovered" "$recovery_binding"
)
# Public certificate evidence, bound to the existing paired checkpoint and
# source-state custody. No private key or new backup format is introduced.
native_proxy_fingerprints() {
  local root="$1" owner="$2" scope directory cert key ca path mode digest cert_key key_public
  local -a fingerprints=()
  [[ "$root" = /* && "$owner" =~ ^[1-9][0-9]*:[1-9][0-9]*$ &&
     "$(readlink -f -- "$root")" = "$root" &&
     -d "$root" && "$(stat -c %u:%a "$root")" = 0:700 ]] ||
    fail 'unqualified proxy certificate custody root'
  ca="$root/secret-store/tls/client-ca.crt"
  [[ -f "$ca" && ! -L "$ca" && "$(readlink -f -- "$ca")" = "$ca" &&
     "$(stat -c %u:%g:%a:%h "$ca")" = "$owner:644:1" && -s "$ca" ]] ||
    fail 'unqualified provider client trust'
  for scope in checkpoint registration; do
    directory="$root/proxy-identities/$scope"
    [[ -d "$directory" && ! -L "$directory" && "$(readlink -f -- "$directory")" = "$directory" &&
       "$(stat -c %u:%g:%a "$directory")" = "$owner:700" ]] ||
      fail 'unqualified proxy identity directory'
    cert="$directory/client.crt"
    key="$directory/client.key"
    for path in "$cert" "$key"; do
      mode=644
      if [[ "$path" = "$key" ]]; then mode=600; fi
      [[ -f "$path" && ! -L "$path" && -s "$path" && "$(readlink -f -- "$path")" = "$path" &&
         "$(stat -c %u:%g:%a:%h "$path")" = "$owner:$mode:1" ]] ||
        fail 'unqualified proxy certificate or key'
    done
    openssl verify -purpose sslclient -CAfile "$ca" -no-CApath -no-CAstore "$cert" >/dev/null 2>&1 &&
      openssl x509 -in "$cert" -noout -checkend 86400 >/dev/null 2>&1 ||
      fail 'proxy client leaf or listener trust not qualified'
    cert_key=$(openssl x509 -in "$cert" -pubkey -noout 2>/dev/null) &&
      key_public=$(openssl pkey -in "$key" -passin pass: -pubout 2>/dev/null) &&
      [[ -n "$cert_key" && "$cert_key" = "$key_public" ]] ||
      fail 'proxy client key pair not qualified'
    digest=$(openssl x509 -in "$cert" -outform DER 2>/dev/null | sha256sum | cut -d ' ' -f1) ||
      fail 'proxy certificate fingerprint unavailable'
    [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || fail 'invalid proxy certificate fingerprint'
    fingerprints+=("$digest")
  done
  [[ "${fingerprints[0]}" != "${fingerprints[1]}" ]] || fail 'proxy certificate reuse refused'
  printf '%s %s\n' "${fingerprints[@]}"
}
native_checkpoint_certificate_evidence() {
  local evidence="$1" source="$2" identity="$3" digest="$4" line old_checkpoint old_registration
  private_checkpoint_file "$evidence"
  line=$(cat -- "$evidence") || fail 'checkpoint certificate evidence unavailable'
  read -r old_checkpoint old_registration <<< "${line#"$source $identity $digest "}"
  [[ "$source" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$identity" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     "$digest" =~ ^[0-9a-f]{64}$ &&
     "$old_checkpoint" =~ ^[0-9a-f]{64}$ && "$old_registration" =~ ^[0-9a-f]{64}$ &&
     "$old_checkpoint" != "$old_registration" &&
     "$line" = "$source $identity $digest $old_checkpoint $old_registration" ]] &&
    printf '%s\n' "$line" | cmp -s - "$evidence" ||
    fail 'checkpoint certificate evidence binding differs'
  printf '%s %s\n' "$old_checkpoint" "$old_registration"
}
native_restore_certificate_plan() {
  local previous replacement old_checkpoint old_registration new_checkpoint new_registration
  previous=$(native_checkpoint_certificate_evidence "$source_state/native-checkpoint-certificates-$checkpoint_hash" \
    "$source_project" "$cluster" "$checkpoint_hash") || fail 'original certificate custody evidence required'
  if [[ "${action:-}" = --native-restore-qualification ]]; then
    require_disposable_restore_pair "$source_project" "$project"
    [[ "$(native_proxy_fingerprints "/etc/kaori/targets/$source_project" "$KAORI_NATIVE_PROVIDER_USER")" = "$previous" ]] ||
      fail 'original disposable certificate custody differs from checkpoint'
    # Original login must be a genuine positive control on the restored
    # listener, not an unrelated TLS rejection after role replacement.
    local old_scope old_leaf restored_ca="/etc/kaori/targets/$project/secret-store/tls/client-ca.crt"
    for old_scope in checkpoint registration; do
      old_leaf="/etc/kaori/targets/$source_project/proxy-identities/$old_scope/client.crt"
      openssl verify -purpose sslclient -CAfile "$restored_ca" -no-CApath -no-CAstore "$old_leaf" >/dev/null 2>&1 ||
        fail 'original disposable leaf is not trusted by restored listener'
    done
  fi
  replacement=$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER") ||
    fail 'replacement certificate custody not qualified'
  read -r old_checkpoint old_registration <<< "$previous"
  read -r new_checkpoint new_registration <<< "$replacement"
  [[ "$new_checkpoint" != "$old_checkpoint" && "$new_checkpoint" != "$old_registration" &&
     "$new_registration" != "$old_checkpoint" && "$new_registration" != "$old_registration" ]] ||
    fail 'previous certificate reuse refused'
  printf '%s %s\n' "$previous" "$replacement"
}
# Source-only restore continuation; the public restore dispatch remains fenced.
# The caller must already hold both lifecycle locks and validated checkpoint.
independent_recover_certificates_candidate() (
  set +x
  set +a
  [[ "${external_postgres:-false}" = false ]] || fail 'External recovery authority not qualified'
  [[ "$(readlink -- "/proc/$$/fd/9")" = "$source_state/native-lifecycle.lock" ]] &&
    flock -n 9 || fail 'independent recovery source lock unavailable'
  independent_recovery_model
  local receipt running plan previous replacement old_checkpoint old_registration new_checkpoint new_registration
  for receipt in "$pending" "$KAORI_STATE_DIR/native-restore-data-ready" \
    "$KAORI_STATE_DIR/native-restore-material-attempted" "$KAORI_STATE_DIR/native-restore-material-recovered" \
    "$source_state/native-recovery-fence"; do
    private_checkpoint_file "$receipt"
  done
  [[ "$(cat "$pending")" = "$recovery_binding" &&
     "$(cat "$KAORI_STATE_DIR/native-restore-data-ready")" = "$recovery_binding" &&
     "$(cat "$KAORI_STATE_DIR/native-restore-material-attempted")" = "$recovery_binding" &&
     "$(cat "$KAORI_STATE_DIR/native-restore-material-recovered")" = "$recovery_binding" &&
     "$(cat "$source_state/native-recovery-fence")" = "$project $cluster $checkpoint_hash" &&
     ! -e "$qualified" && ! -L "$qualified" ]] || fail 'certificate recovery restore boundary differs'
  [[ ! -e "$KAORI_STATE_DIR/native-restore-certificates-attempted" &&
     ! -L "$KAORI_STATE_DIR/native-restore-certificates-attempted" &&
     ! -e "$KAORI_STATE_DIR/native-restore-certificates-replaced" &&
     ! -L "$KAORI_STATE_DIR/native-restore-certificates-replaced" ]] || fail 'certificate recovery already attempted'
  assert_no_writers
  running=$(docker ps -q --filter "label=com.docker.compose.project=$source_project") ||
    fail 'recovery source inventory unavailable'
  [[ -z "$running" ]] || fail 'recovery source is not stopped'
  plan=$(native_restore_certificate_plan) || fail 'certificate recovery plan not qualified'
  [[ "$plan" = "$restore_certificate_plan" ]] || fail 'certificate recovery plan changed after material admission'
  read -r old_checkpoint old_registration new_checkpoint new_registration <<< "$plan"
  previous="$old_checkpoint $old_registration"
  replacement="$new_checkpoint $new_registration"
  recovery_operator+=(-f "$SCRIPT_DIR/secret-store/compose.native-recovery-certificates.yml")
  if [[ "${action:-}" = --native-restore-qualification ]]; then
    require_disposable_restore_pair "$source_project" "$project"
    [[ ! -e "$KAORI_STATE_DIR/native-restore-credential-negative-verified" &&
       ! -L "$KAORI_STATE_DIR/native-restore-credential-negative-verified" ]] ||
      fail 'restore credential negative proof already recorded'
    export KAORI_NEGATIVE_SOURCE_PROJECT="$source_project"
    recovery_operator+=(-f "$SCRIPT_DIR/secret-store/compose.native-recovery-negative.yml")
  fi
  "${recovery_operator[@]}" config --quiet || fail 'certificate recovery operator model not qualified'
  local services volumes
  services=$("${recovery_operator[@]}" config --services) &&
    volumes=$("${recovery_operator[@]}" config --volumes) ||
    fail 'certificate recovery operator inventory unavailable'
  [[ "$services" = native-recovery-operator && -z "$volumes" ]] || fail 'certificate recovery operator model differs'
  confirm 'Replace both native proxy identities; preserve original checkpoint and independent custody'
  record "$KAORI_STATE_DIR/native-restore-certificates-attempted" "$recovery_binding $previous $replacement"
  if [[ "${action:-}" = --native-restore-qualification ]]; then
    # Keep the original leaf login, replacement, rejection, token retirement
    # and root/operator retirement in one private TTY process. Never capture
    # its output or export a credential into the host environment.
    "${recovery_operator[@]}" run --rm --no-deps --pull never native-recovery-operator \
      recover-certificates-negative "$cluster" "$old_checkpoint" "$old_registration" "$new_checkpoint" "$new_registration" ||
      fail 'credential retirement proof incomplete; no automatic replay'
  else
    "${recovery_operator[@]}" run --rm --no-deps --pull never native-recovery-operator \
      recover-certificates "$cluster" "$old_checkpoint" "$old_registration" "$new_checkpoint" "$new_registration" ||
      fail 'certificate replacement incomplete; no automatic replay'
  fi
  [[ "$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER")" = "$replacement" ]] ||
    fail 'replacement certificate custody changed during recovery'
  record "$KAORI_STATE_DIR/native-restore-certificates-replaced" "$recovery_binding $previous $replacement"
  if [[ "${action:-}" = --native-restore-qualification ]]; then
    [[ "$(native_restore_certificate_plan)" = "$plan" ]] || fail 'credential proof custody changed'
    record "$KAORI_STATE_DIR/native-restore-credential-negative-verified" "$recovery_binding $plan"
  fi
)
# Ordered candidate only. Existing finish_native_recovery owns this continuation;
# public restore dispatch remains fenced until integrated qualification.
independent_restore_material_and_certificates_candidate() (
  [[ "${external_postgres:-false}" = false ]] || fail 'External recovery authority not qualified'
  [[ "$(readlink -- "/proc/$$/fd/9")" = "$source_state/native-lifecycle.lock" ]] &&
    flock -n 9 || fail 'independent recovery source lock unavailable'
  independent_recovery_model
  local restore_certificate_plan
  restore_certificate_plan=$(native_restore_certificate_plan) || fail 'certificate plan required before material recovery'
  independent_recover_startup_candidate
  independent_recover_certificates_candidate
  # Application database grants and the existing Proxy comparison and
  # registration verifiers are separate required lifecycle gates.
)
independent_restore_proxy_admission_candidate() (
  [[ "${external_postgres:-false}" = false ]] || fail 'External restore authority not qualified'
  [[ "$(readlink -- "/proc/$$/fd/9")" = "$source_state/native-lifecycle.lock" ]] &&
    flock -n 9 || fail 'independent recovery source lock unavailable'
  independent_recovery_model
  local receipt expected plan running
  for receipt in "$pending" "$KAORI_STATE_DIR/native-restore-data-ready" \
    "$KAORI_STATE_DIR/native-restore-material-attempted" "$KAORI_STATE_DIR/native-restore-material-recovered"; do
    private_checkpoint_file "$receipt"
    printf '%s\n' "$recovery_binding" | cmp -s - "$receipt" ||
      fail 'restore material admission binding differs'
  done
  private_checkpoint_file "$source_state/native-recovery-fence"
  printf '%s\n' "$project $cluster $checkpoint_hash" | cmp -s - "$source_state/native-recovery-fence" ||
    fail 'restore source fence differs'
  [[ ! -e "$qualified" && ! -L "$qualified" ]] || fail 'restore already qualified'
  [[ ! -e "$KAORI_STATE_DIR/native-restore-proxy-verified" &&
     ! -L "$KAORI_STATE_DIR/native-restore-proxy-verified" ]] || fail 'restore Proxy admission already attempted'
  assert_no_writers
  running=$(docker ps -q --filter "label=com.docker.compose.project=$source_project") ||
    fail 'recovery source inventory unavailable'
  [[ -z "$running" ]] || fail 'recovery source is not stopped'
  plan=$(native_restore_certificate_plan) || fail 'restore certificate plan unavailable'
  expected="$recovery_binding $plan"
  for receipt in native-restore-certificates-attempted native-restore-certificates-replaced; do
    private_checkpoint_file "$KAORI_STATE_DIR/$receipt"
    printf '%s\n' "$expected" | cmp -s - "$KAORI_STATE_DIR/$receipt" ||
      fail 'restore certificate evidence differs'
  done
  # Reuse the existing canonical application and native Proxy owners.
  # Neither read-back is a substitute for old-credential negative proof.
  verify_registration
  compare_startup_material
  assert_no_writers
  [[ "$(native_restore_certificate_plan)" = "$plan" ]] || fail 'restore certificate plan changed'
  record "$KAORI_STATE_DIR/native-restore-proxy-verified" "$expected"
)
# Verify the exact existing provider container, not a replacement or a new
# image. This helper is restricted to the fenced disposable restore candidate.
independent_restore_provider_id() {
  local cid actual expected
  cid=$("${compose[@]}" ps -a -q secret-store) || fail 'restore provider inventory unavailable'
  [[ "$cid" =~ ^[0-9a-f]{12,64}$ ]] || fail 'restore provider container missing or ambiguous'
  actual=$(docker inspect --format '{{.Image}}' "$cid") &&
    expected=$(docker image inspect --format '{{.Id}}' "$KAORI_SECRET_STORE_IMAGE") ||
    fail 'restore provider image inspection unavailable'
  [[ "$actual" =~ ^sha256:[0-9a-f]{64}$ && "$actual" = "$expected" &&
     "$(docker inspect --format '{{.Config.Image}}' "$cid")" = "$KAORI_SECRET_STORE_IMAGE" &&
     "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$cid")" = "$project" &&
     "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$cid")" = secret-store &&
     "$(docker inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$cid")" = "$KAORI_NETWORK_NAME" ]] ||
    fail 'restore provider identity differs'
  printf '%s\n' "$cid"
}
independent_restore_continuity_candidate() (
  [[ "${external_postgres:-false}" = false ]] || fail 'External restore authority not qualified'
  [[ "$(readlink -- "/proc/$$/fd/9")" = "$source_state/native-lifecycle.lock" ]] &&
    flock -n 9 || fail 'independent recovery source lock unavailable'
  independent_recovery_model
  local receipt plan expected before running
  for receipt in "$pending" "$KAORI_STATE_DIR/native-restore-data-ready" "$KAORI_STATE_DIR/native-restore-material-recovered"; do
    private_checkpoint_file "$receipt"
    printf '%s\n' "$recovery_binding" | cmp -s - "$receipt" ||
      fail 'restore continuity binding differs'
  done
  private_checkpoint_file "$source_state/native-recovery-fence"
  printf '%s\n' "$project $cluster $checkpoint_hash" | cmp -s - "$source_state/native-recovery-fence" ||
    fail 'restore source fence differs'
  [[ ! -e "$qualified" && ! -L "$qualified" ]] || fail 'restore already qualified'
  for receipt in native-restore-continuity-attempted native-restore-continuity-verified; do
    [[ ! -e "$KAORI_STATE_DIR/$receipt" && ! -L "$KAORI_STATE_DIR/$receipt" ]] ||
      fail 'restore continuity already attempted; preserve target'
  done
  plan=$(native_restore_certificate_plan) || fail 'restore certificate plan unavailable'
  expected="$recovery_binding $plan"
  for receipt in native-restore-certificates-replaced native-restore-proxy-verified; do
    private_checkpoint_file "$KAORI_STATE_DIR/$receipt"
    printf '%s\n' "$expected" | cmp -s - "$KAORI_STATE_DIR/$receipt" ||
      fail 'restore positive identity evidence differs'
  done
  assert_no_writers
  running=$(docker ps -q --filter "label=com.docker.compose.project=$source_project") ||
    fail 'recovery source inventory unavailable'
  [[ -z "$running" ]] || fail 'recovery source is not stopped'
  before=$(independent_restore_provider_id) || fail 'restore provider identity unavailable'
  confirm 'Stop and start the same restored provider; verify sealed restart and independent custody'
  record "$KAORI_STATE_DIR/native-restore-continuity-attempted" "$expected $before"
  "${compose[@]}" stop secret-store || fail 'restore provider stop failed'
  [[ "$(docker inspect --format '{{.State.Running}}' "$before")" = false ]] ||
    fail 'restore provider stop not verified'
  "${compose[@]}" start secret-store || fail 'restore provider start failed'
  wait_provider
  [[ "$(independent_restore_provider_id)" = "$before" &&
     "$initialized" = true && "$sealed" = true ]] ||
    fail 'restore provider restart not sealed or identity changed'
  unseal
  independent_recovery_model
  [[ "$(independent_restore_provider_id)" = "$before" ]] || fail 'restore provider identity changed'
  independent_recovery_proof
  verify_registration
  compare_startup_material
  assert_no_writers
  [[ "$(native_restore_certificate_plan)" = "$plan" &&
     "$(independent_restore_provider_id)" = "$before" ]] ||
    fail 'restore continuity identity drift'
  record "$KAORI_STATE_DIR/native-restore-continuity-verified" "$expected $before"
)
private_checkpoint_file() {
  [[ -f "$1" && ! -L "$1" && -s "$1" && "$(stat -c %h "$1")" = 1 && "$(stat -c %u "$1")" = "$(id -u)" &&
     "$(stat -c %a "$1")" = 600 ]] || fail 'checkpoint file is incomplete or not private'
}
version_refs() {
  local prefix line
  refs=()
  for prefix in FLASK INTEGRATION RESOLVER DATABASE REDIS; do
    line="$(grep "^${prefix}_OPENBAO_VERSION=" "$KAORI_NATIVE_STARTUP_ENV_FILE")"
    [[ "$line" =~ ^[A-Z]+_OPENBAO_VERSION=[1-9][0-9]{0,9}$ ]] || fail 'invalid exact version selector'
    refs+=("$line")
  done
}
query_db() {
  "${compose[@]}" exec -T postgres sh -ec 'psql -X -w -U "$POSTGRES_USER" -d "$1" -At -v ON_ERROR_STOP=1 -c "$2"' sh "$1" "$2"
}
assert_no_writers() {
  local running
  running="$(docker ps --filter "label=com.docker.compose.project=$project" --format '{{.Label "com.docker.compose.service"}}')" ||
    fail 'target writer inventory unavailable'
  while IFS= read -r service; do
    case "$service" in ''|postgres|redis|secret-store) ;; *) fail 'unexpected running writer';; esac
  done <<< "$running"
}
# Use exact local app image, no network, no runtime ENV or implicit volume creation.
instance_archive() {
  docker volume inspect "$KAORI_INSTANCE_VOLUME" >/dev/null || fail 'instance volume absent'
  docker run --rm --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --mount "type=volume,source=$KAORI_INSTANCE_VOLUME,target=/data,readonly" \
    --entrypoint tar "$image" -C /data -cf - .
}
validate_instance_archive() {
  python3 - "$1" <<'PY'
import pathlib, sys, tarfile
with tarfile.open(sys.argv[1], "r:") as archive:
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
            raise SystemExit("ABORT: unsupported instance archive member")
PY
}
# Shared virgin instance-volume preparation and non-root extraction. Callers
# own the lifecycle locks, durable attempt, checkpoint admission and read-back.
prepare_native_restore_instance_volume() {
  local volumes identity attachments
  volumes=$(docker volume ls --format '{{.Name}}') || fail 'instance volume inventory unavailable'
  if grep -Fxq -- "$KAORI_INSTANCE_VOLUME" <<< "$volumes"; then
    fail 'destination instance volume already exists; preserve target'
  fi
  # Explicitly create only the virgin target volume using canonical Compose labels.
  # Mount at the image's existing instance path to seed non-root ownership.
  docker volume create --label "com.docker.compose.project=$project" \
    --label com.docker.compose.volume=kaori_production_instance "$KAORI_INSTANCE_VOLUME" >/dev/null ||
    fail 'instance volume creation failed'
  identity=$(docker volume inspect --format '{{.Driver}} {{.Scope}} {{index .Labels "com.docker.compose.project"}} {{index .Labels "com.docker.compose.volume"}} {{len .Options}}' "$KAORI_INSTANCE_VOLUME") ||
    fail 'instance volume identity unavailable'
  attachments=$(docker ps -aq --filter "volume=$KAORI_INSTANCE_VOLUME") || fail 'instance volume attachment inventory unavailable'
  [[ "$identity" = "local local $project kaori_production_instance 0" && -z "$attachments" ]] ||
    fail 'instance volume binding differs'
  docker run --rm --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --mount "type=volume,source=$KAORI_INSTANCE_VOLUME,target=/app/instance" \
    --entrypoint sh "$image" -ec 'test -w /app/instance; entries=$(find /app/instance -mindepth 1 ! -type d -print -quit); test -z "$entries"' ||
    fail 'instance volume seed not qualified'
}
restore_native_instance_archive() {
  local archive="$1"
  private_checkpoint_file "$archive"
  validate_instance_archive "$archive" || fail 'instance archive validation failed'
  # Non-root extraction into the freshly created app instance volume. Never replay Beat state.
  docker run --rm -i --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --mount "type=volume,source=$KAORI_INSTANCE_VOLUME,target=/app/instance" \
    --entrypoint python "$image" -c '
import pathlib, sys, tarfile
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|*") as archive:
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
            raise SystemExit("ABORT: unsupported archive member")
        if path.parts and path.parts[0] == "celery-beat":
            continue
        archive.extract(member, path="/app/instance", filter="data")
' < "$archive" || fail 'instance archive extraction incomplete; preserve target'
}

# The current paired checkpoint format requires a quiesced provider and
# application. Separate payload creation from the lifecycle shutdown; do not
# treat a live-provider dump as a qualified paired checkpoint.
assert_native_checkpoint_storage_only() {
  local inventory
  inventory=$(docker ps --filter "label=com.docker.compose.project=$project" \
    --format '{{.Label "com.docker.compose.service"}}' | LC_ALL=C sort) ||
    fail 'checkpoint storage inventory unavailable'
  [[ "$inventory" = "$(printf '%s\n' postgres redis)" ]] ||
    fail 'paired checkpoint requires only PostgreSQL and Redis running'
}
write_native_checkpoint_payload() {
  assert_native_checkpoint_storage_only
  [[ "$(query_db kaori "SELECT cluster_id FROM openbao_instances WHERE internal_slot='bundled'")" = "$cluster" ]] ||
    fail 'canonical registration differs from provider identity'
  [[ -d "$KAORI_BACKUP_DIR" && ! -L "$KAORI_BACKUP_DIR" &&
     "$(readlink -f -- "$KAORI_BACKUP_DIR")" = "$KAORI_BACKUP_DIR" &&
     "$(stat -c %u "$KAORI_BACKUP_DIR")" = "$(id -u)" &&
     "$(stat -c %a "$KAORI_BACKUP_DIR")" = 700 ]] || fail 'private backup directory required'
  checkpoint="$(mktemp -d "$KAORI_BACKUP_DIR/checkpoint.XXXXXXXX")"
  printf '%s\n' "$project" > "$checkpoint/source-project"
  printf '%s\n' "$sha" > "$checkpoint/source-sha"
  printf '%s\n' "$image" > "$checkpoint/app-image"
  printf '%s\n' "$KAORI_SECRET_STORE_IMAGE" > "$checkpoint/provider-image"
  printf '%s\n' "$KAORI_POSTGRES_IMAGE" > "$checkpoint/postgres-image"
  printf '%s\n' "$KAORI_REDIS_IMAGE" > "$checkpoint/redis-image"
  printf '%s\n' "$cluster" > "$checkpoint/cluster-id"
  printf '%s\n' "${refs[@]}" > "$checkpoint/startup-versions"
  sha256sum "$KAORI_APP_ENV_FILE" | cut -d ' ' -f1 > "$checkpoint/app-config.sha256"
  printf '%s\n' native-server-v2 > "$checkpoint/checkpoint-format"
  "${compose[@]}" exec -T postgres sh -ec 'pg_dump -U "$POSTGRES_USER" -d kaori --format=custom --no-owner --no-acl' > "$checkpoint/kaori.dump"
  "${compose[@]}" exec -T postgres sh -ec 'pg_dump -U "$POSTGRES_USER" -d kaori_secret_store --format=custom --data-only --table=public.openbao_kv_store --no-owner --no-acl' > "$checkpoint/openbao.dump"
  "${compose[@]}" exec -T postgres pg_restore --list < "$checkpoint/kaori.dump" >/dev/null
  "${compose[@]}" exec -T postgres pg_restore --list < "$checkpoint/openbao.dump" >/dev/null
  # Independent catalog: retain only non-secret exact object evidence, no runtime credential columns.
  query_db kaori "$(cat "$SCRIPT_DIR/archive-recovery-catalog.sql")" > "$checkpoint/archive-recovery-catalog.json"
  instance_archive > "$checkpoint/instance.tar"
  validate_instance_archive "$checkpoint/instance.tar"
  assert_native_checkpoint_storage_only
  for file in "${checkpoint_manifest[@]}"; do private_checkpoint_file "$checkpoint/$file"; done
  (cd "$checkpoint"; sha256sum "${checkpoint_manifest[@]}" > SHA256SUMS; sha256sum -c --status SHA256SUMS)
  assert_native_checkpoint_storage_only
}

capture_native_checkpoint() {
  require_qualified
  verify_container_identity
  observe || fail 'provider unavailable'
  verify_all
  if [[ "$report_active" = true ]]; then
    confirm 'Confirm independent original Report reader identity and S3 CA custody, external S3 artifact protection and fenced external writers'
  fi
  if [[ "$archive_active" = true ]]; then
    confirm 'Confirm independent original Archive reader identity and S3 CA custody, external Archive artifact protection and fenced external writers'
  fi
  confirm 'Capture paired checkpoint and stop source; external writers fenced, independent custody ready'
  version_refs
  # Verify exact native material, not merely local selector syntax.
  local certificate_evidence
  certificate_evidence=$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER") ||
    fail 'original certificate custody not qualified'
  compare_startup_material
  if [[ "$action" = --native-report-database-prepare ]]; then report_database_before_checkpoint_drain; fi
  drain
  if [[ "$action" = --native-report-database-prepare ]]; then report_database_after_checkpoint_drain; fi
  "${compose[@]}" stop secret-store
  assert_no_writers
  write_native_checkpoint_payload
  "${compose[@]}" stop postgres redis
  local stopped_inventory certificate_checkpoint_hash
  stopped_inventory=$(docker ps -q --filter "label=com.docker.compose.project=$project") ||
    fail 'checkpoint source inventory unavailable'
  [[ -z "$stopped_inventory" ]] || fail 'source not fully stopped'
  [[ "$(native_proxy_fingerprints "/etc/kaori/targets/$project" "$KAORI_NATIVE_PROVIDER_USER")" = "$certificate_evidence" ]] ||
    fail 'source certificate custody changed during checkpoint'
  certificate_checkpoint_hash=$(sha256sum "$checkpoint/SHA256SUMS" | cut -d ' ' -f1)
  record "$KAORI_STATE_DIR/native-checkpoint-certificates-$certificate_checkpoint_hash" \
    "$project $cluster $certificate_checkpoint_hash $certificate_evidence"
  # Publish only the completed private checkpoint; never overwrite an old pointer until complete.
  pointer="$(mktemp "$KAORI_STATE_DIR/.latest-checkpoint.XXXXXX")"
  printf '%s\n' "$checkpoint" > "$pointer"
  mv -T -- "$pointer" "$KAORI_STATE_DIR/latest-native-checkpoint"
  printf 'NATIVE_SERVER_CHECKPOINT=PASS; source stopped; %s\n' "$checkpoint"
}
require_disposable_restore_pair() {
  local source="$1" target="$2" run_id
  [[ "$action" = --native-restore-qualification && "${external_postgres:-}" = false &&
     "${report_active:-}" = false && "${archive_active:-}" = false &&
     -z "${KAORI_LOCAL_WEB_PORT:-}" && "$KAORI_NETWORK_NAME" = "$target" &&
     "$KAORI_COMPOSE_PROJECT" = "$target" && "$project" = "$target" ]] ||
    fail 'disposable restore qualification requires a private bundled Local target'
  [[ "$source" =~ ^kaori-app-uat-recovery-source-([a-z0-9]{1,16})$ ]] ||
    fail 'disposable recovery source name required'
  run_id="${BASH_REMATCH[1]}"
  [[ "$target" = "kaori-app-uat-recovery-target-$run_id" ]] ||
    fail 'disposable recovery pair identity differs'
  [[ "$(grep -Fxc "KAORI_PUBLIC_BASE_URL=https://$source.invalid" "$KAORI_APP_ENV_FILE")" = 1 ]] ||
    fail 'disposable recovery requires original nonpublic invalid hostname'
}

validate_native_checkpoint() {
  checkpoint="$requested_checkpoint"
  [[ "$checkpoint" = /* && -d "$checkpoint" && ! -L "$checkpoint" &&
     "$(readlink -f -- "$checkpoint")" = "$checkpoint" &&
     "$(stat -c %u "$checkpoint")" = "$(id -u)" && "$(stat -c %a "$checkpoint")" = 700 ]] ||
    fail 'canonical owner-only checkpoint directory required'
  private_checkpoint_file "$checkpoint/checkpoint-format"
  local recovery_format
  recovery_format=$(cat "$checkpoint/checkpoint-format")
  case "$recovery_format" in
    native-server-v1) checkpoint_manifest=("${checkpoint_manifest_v1[@]}");;
    native-server-v2) checkpoint_manifest=("${checkpoint_manifest_v1[@]}" archive-recovery-catalog.json);;
    native-server-physical-derived-v1)
      [[ "$action" = --native-restore-qualification ]] || fail 'physical-derived recovery limited to disposable qualification'
      checkpoint_manifest=("${checkpoint_manifest_v1[@]}" archive-recovery-catalog.json physical-parent.sha256);;
    *) fail 'unsupported checkpoint format';;
  esac
  for file in "${checkpoint_manifest[@]}" SHA256SUMS; do private_checkpoint_file "$checkpoint/$file"; done
  [[ "$(find "$checkpoint" -mindepth 1 -maxdepth 1 -printf '.\n' | wc -l)" = "$((${#checkpoint_manifest[@]}+1))" ]] ||
    fail 'unexpected checkpoint files'
  (cd "$checkpoint"; sha256sum "${checkpoint_manifest[@]}" | cmp -s - SHA256SUMS) || fail 'checkpoint checksum mismatch'
  [[ "$(cat "$checkpoint/source-sha")" = "$sha" && "$(cat "$checkpoint/app-image")" = "$image" &&
     "$(cat "$checkpoint/provider-image")" = "$KAORI_SECRET_STORE_IMAGE" &&
     "$(cat "$checkpoint/postgres-image")" = "$KAORI_POSTGRES_IMAGE" &&
     "$(cat "$checkpoint/redis-image")" = "$KAORI_REDIS_IMAGE" &&
     "$(cat "$checkpoint/app-config.sha256")" = "$(sha256sum "$KAORI_APP_ENV_FILE" | cut -d ' ' -f1)" ]] ||
    fail 'exact checkpoint image/source/configuration continuity required'
  source_project="$(cat "$checkpoint/source-project")"
  cluster="$(cat "$checkpoint/cluster-id")"
  [[ "$source_project" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ && "$source_project" != "$project" &&
     "$cluster" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    fail 'invalid or same-target recovery'
  if [[ "$action" = --native-restore-qualification ]]; then
    require_disposable_restore_pair "$source_project" "$project"
  fi
  if [[ "$report_active" = true ]]; then
    [[ "$(grep -c "^KAORI_REPORT_NATIVE_CLUSTER_ID=$cluster$" "$KAORI_APP_ENV_FILE")" = 1 ]] || fail 'recovered Report profile cluster differs from checkpoint'
  fi
  if [[ "$archive_active" = true ]]; then
    [[ "$(grep -c "^KAORI_ARCHIVE_NATIVE_CLUSTER_ID=$cluster$" "$KAORI_APP_ENV_FILE")" = 1 ]] || fail 'recovered Archive profile cluster differs from checkpoint'
  fi
  version_refs
  [[ "$(printf '%s\n' "${refs[@]}")" = "$(cat "$checkpoint/startup-versions")" ]] || fail 'exact version selectors differ'
  validate_instance_archive "$checkpoint/instance.tar"
  checkpoint_hash="$(sha256sum "$checkpoint/SHA256SUMS" | cut -d ' ' -f1)"
  private_checkpoint_file "$KAORI_STATE_DIR/host-recovery-intent"
  [[ "$(cat "$KAORI_STATE_DIR/host-recovery-intent")" = "$checkpoint_hash" ]] || fail 'prepared recovery intent differs from checkpoint'
  recovery_binding="$binding $cluster $source_project $checkpoint_hash"
  source_state="/var/lib/kaori/targets/$source_project/deploy-state"
  [[ -d "$source_state" && ! -L "$source_state" && "$(readlink -f -- "$source_state")" = "$source_state" &&
     "$(stat -c %u "$source_state")" = "$(id -u)" && "$(stat -c %a "$source_state")" = 700 &&
     -f "$source_state/native-lifecycle.lock" && ! -L "$source_state/native-lifecycle.lock" ]] ||
    fail 'same-host source state and lock required'
  exec 9<>"$source_state/native-lifecycle.lock"
  flock -n 9 || fail 'source lifecycle is active'
  [[ ! -e "$source_state/native-stable-transition-pending" && ! -L "$source_state/native-stable-transition-pending" ]] ||
    fail 'stable source transition pending; ordinary recovery cannot claim source custody'
  for transition in report archive; do
    [[ ! -e "$source_state/$transition-activation-pending" && ! -L "$source_state/$transition-activation-pending" ]] ||
      fail 'source has an incomplete storage activation; independent inspection required'
  done
  # Ordinary recovery requires a still-current stopped source. Rollback binds
  # the explicitly retained pre-upgrade receipt, even after the new source was admitted.
  source_receipt="$source_state/native-qualified"
  source_pointer="$source_state/latest-native-checkpoint"
  if [[ "$recovery_format" = native-server-physical-derived-v1 ]]; then
    source_pointer="$source_state/native-physical-recovery-pointer"
    local parent original_archive original_digest extra_parent
    parent=$(cat "$checkpoint/physical-parent.sha256")
    [[ "$parent" =~ ^[0-9a-f]{64}$ ]] || fail 'invalid physical parent digest'
    for file in native-physical-recovery-lineage native-physical-checkpoint-captured \
      native-physical-restore-proof-verified native-physical-checkpoint-pending; do
      private_checkpoint_file "$source_state/$file"
    done
    [[ "$(cat "$source_state/native-physical-recovery-lineage")" = "$parent $checkpoint_hash" ]] ||
      fail 'physical-derived recovery lineage differs'
    read -r original_archive original_digest extra_parent < "$source_state/native-physical-checkpoint-captured"
    [[ "$original_digest" = "$parent" && -z "$extra_parent" &&
       "$original_archive" = /var/lib/kaori/targets/"$source_project"/*/physical-candidate.* &&
       -d "$original_archive" && ! -L "$original_archive" &&
       "$(readlink -f -- "$original_archive")" = "$original_archive" &&
       "$(stat -c %u:%a "$original_archive")" = 0:700 ]] ||
      fail 'original physical archive unavailable'
    private_checkpoint_file "$original_archive/SHA256SUMS"
    private_checkpoint_file "$original_archive/source-binding"
    [[ "$(sha256sum "$original_archive/SHA256SUMS" | cut -d ' ' -f1)" = "$parent" &&
       "$(cat "$source_state/native-physical-checkpoint-pending")" = "$(cat "$original_archive/source-binding")" ]] ||
      fail 'physical parent manifest or source fence differs'
    local op os oi oh oc system extra
    read -r op os oi oh oc system extra < "$original_archive/source-binding"
    private_checkpoint_file "$source_receipt"
    [[ "$op $os $oi $oc" = "$source_project $sha $image $cluster" &&
       "$system" =~ ^[0-9]+$ && -z "$extra" &&
       "$(cat "$source_state/native-physical-restore-proof-verified")" = "$parent $system" &&
       "$(cat "$source_receipt")" = "$op $os $oi $oh $oc" ]] ||
      fail 'physical replay proof/source binding differs'
    [[ ! -e "$source_state/native-upgrade-pending" && ! -L "$source_state/native-upgrade-pending" ]] ||
      fail 'physical-derived recovery not admitted for pending upgrade'
  elif [[ "$action" = --native-rollback || ( "$action" = --native-resume && -f "$source_state/native-upgrade-checkpoint" && "$(cat "$source_state/native-upgrade-checkpoint")" = "$checkpoint" ) ]]; then
    source_receipt="$source_state/native-upgrade-previous"
    source_pointer="$source_state/native-upgrade-checkpoint"
    private_checkpoint_file "$source_state/native-upgrade-transition"
    read -r old_sha old_image upgraded_sha upgraded_image old_cluster transition_extra < "$source_state/native-upgrade-transition"
    [[ "$old_sha $old_image $old_cluster" = "$sha $image $cluster" &&
       "$upgraded_sha" =~ ^[0-9a-f]{40}$ && "$upgraded_sha" != "$sha" &&
       "$upgraded_image" =~ @sha256:[0-9a-f]{64}$ && "$upgraded_image" != "$image" &&
       -z "$transition_extra" ]] || fail 'rollback transition identity mismatch'
    private_checkpoint_file "$source_state/native-qualified"
    read -r current_project current_sha current_image current_profile current_cluster current_extra < "$source_state/native-qualified"
    [[ "$current_project $current_cluster" = "$source_project $cluster" && -z "$current_extra" ]] ||
      fail 'rollback source receipt mismatch'
    if [[ -e "$source_state/native-upgrade-pending" || -L "$source_state/native-upgrade-pending" ]]; then
      private_checkpoint_file "$source_state/native-upgrade-pending"
      [[ "$(cat "$source_state/native-upgrade-pending")" = "$upgraded_sha $upgraded_image $cluster" &&
         ( "$current_sha $current_image" = "$old_sha $old_image" ||
           "$current_sha $current_image" = "$upgraded_sha $upgraded_image" ) ]] ||
        fail 'pending rollback transition mismatch'
    else
      [[ "$current_sha $current_image" = "$upgraded_sha $upgraded_image" ]] ||
        fail 'rollback requires completed or pending upgrade'
    fi
  elif [[ -e "$source_state/native-upgrade-pending" || -L "$source_state/native-upgrade-pending" ]]; then
    fail 'pending upgrade requires independent rollback, not ordinary restore'
  fi
  private_checkpoint_file "$source_receipt"
  private_checkpoint_file "$source_pointer"
  [[ "$(cat "$source_pointer")" = "$checkpoint" ]] || fail 'checkpoint no longer eligible for this recovery action'
  read -r sp ss si sh sc extra < "$source_receipt"
  [[ "$sp $ss $si $sc" = "$source_project $sha $image $cluster" && -z "$extra" &&
     -z "$(docker ps -q --filter "label=com.docker.compose.project=$source_project")" &&
     -n "$(docker ps -aq --filter "label=com.docker.compose.project=$source_project")" ]] ||
    fail 'source identity or stopped state not proven'
}
restore_native_checkpoint() {
  [[ "$action" = --native-restore-qualification ]] ||
    fail 'Bundled restore activation fenced pending independent recovery and integrated qualification'
  [[ "$project" =~ ^kaori-app-uat-recovery-target-[a-z0-9]{1,16}$ && "$external_postgres" = false &&
     -t 0 && -t 1 && -t 2 ]] || fail 'private terminal and disposable restore target required'
  check_virgin
  validate_native_checkpoint
  native_restore_certificate_plan >/dev/null || fail 'certificate plan required before restore mutation'
  [[ ! -e "$source_state/native-recovery-fence" && ! -L "$source_state/native-recovery-fence" ]] || fail 'source already fenced'
  confirm 'Restore independently into virgin target with original recovery custody; source remains fenced'
  # Write source fence while holding its lock, before any target mutation.
  (set -o noclobber; printf '%s\n' "$project $cluster $checkpoint_hash" > "$source_state/native-recovery-fence")
  record "$pending" "$recovery_binding"
  "${compose[@]}" up -d --no-deps --pull never postgres redis
  wait_infra
  "${compose[@]}" run --rm --no-deps --pull never -T native-db-roles
  "${compose[@]}" run --rm --no-deps --pull never native-storage prepare
  assert_no_writers
  [[ "$(query_db kaori "SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace")" = 0 &&
     "$(query_db kaori "SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace")" = 0 &&
     "$(query_db kaori "SELECT count(*) FROM pg_type WHERE typnamespace='public'::regnamespace")" = 0 &&
     "$(query_db kaori_secret_store "SELECT count(*) FROM public.openbao_kv_store")" = 0 ]] ||
    fail 'destination is not empty'
  "${compose[@]}" exec -T postgres pg_restore --list < "$checkpoint/kaori.dump" >/dev/null
  "${compose[@]}" exec -T postgres pg_restore --list < "$checkpoint/openbao.dump" >/dev/null
  prepare_native_restore_instance_volume
  "${compose[@]}" exec -T postgres sh -ec 'pg_restore -U "$POSTGRES_USER" -d kaori --role=kaori_migrator --no-owner --no-acl --single-transaction --exit-on-error' < "$checkpoint/kaori.dump"
  "${compose[@]}" exec -T postgres sh -ec 'pg_restore -U "$POSTGRES_USER" -d kaori_secret_store --role=kaori_secret_store_owner --data-only --no-owner --no-acl --single-transaction --exit-on-error' < "$checkpoint/openbao.dump"
  restore_native_instance_archive "$checkpoint/instance.tar"
  [[ "$(query_db kaori "SELECT cluster_id FROM openbao_instances WHERE internal_slot='bundled'")" = "$cluster" ]] || fail 'restored registration identity mismatch'
  "${compose[@]}" run --rm --no-deps --pull never -T native-storage verify
  record "$KAORI_STATE_DIR/native-restore-data-ready" "$recovery_binding"
  finish_native_recovery
}
resume_native_checkpoint() {
  fail 'Bundled restore resume fenced pending independent recovery and integrated qualification'
  validate_native_checkpoint
  native_restore_certificate_plan >/dev/null || fail 'certificate plan required before restore continuation'
  [[ -f "$pending" && ! -L "$pending" && "$(cat "$pending")" = "$recovery_binding" &&
     -f "$KAORI_STATE_DIR/native-restore-data-ready" && ! -L "$KAORI_STATE_DIR/native-restore-data-ready" &&
     "$(cat "$KAORI_STATE_DIR/native-restore-data-ready")" = "$recovery_binding" &&
     -f "$source_state/native-recovery-fence" && ! -L "$source_state/native-recovery-fence" &&
     "$(cat "$source_state/native-recovery-fence")" = "$project $cluster $checkpoint_hash" &&
     ! -e "$qualified" && ! -L "$qualified" ]] || fail 'no verified recovery boundary'
  confirm 'Resume original unseal and material recovery; no database replay'
  finish_native_recovery
}
finish_native_recovery() {
  [[ ! -e "$KAORI_STATE_DIR/native-restore-material-attempted" &&
     ! -L "$KAORI_STATE_DIR/native-restore-material-attempted" &&
     -z "$(find "$KAORI_NATIVE_STARTUP_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]] ||
    fail 'partial material recovery; independent inspection required'
  assert_no_writers
  "${compose[@]}" up -d --no-deps --no-recreate --pull never secret-store
  unseal
  [[ "$observed_cluster" = "$cluster" ]] || fail 'restored native identity mismatch'
  record "$KAORI_STATE_DIR/native-restore-material-attempted" "$recovery_binding"
  independent_restore_material_and_certificates_candidate
  # Restored DB role is pre-provisioned from independently held original runtime password;
  # prove material and grants rather than rotating or overwriting credentials.
  "${compose[@]}" run --rm --no-deps --pull never -T migrate python -m scripts.server_database_boundary grant
  "${compose[@]}" run --rm --no-deps --pull never -T db-verify
  independent_restore_proxy_admission_candidate
  "${compose[@]}" run --rm --no-deps --pull never -T validate
  independent_restore_continuity_candidate
  # Positive evidence and continuity are not old certificate/token denial.
  if [[ "$action" = --native-restore-qualification ]]; then
    require_disposable_restore_pair "$source_project" "$project"
    assert_no_writers
    [[ ! -e "$qualified" && ! -L "$qualified" ]] || fail 'unexpected runtime qualification'
    local final_plan
    final_plan=$(native_restore_certificate_plan) || fail 'final credential proof plan unavailable'
    private_checkpoint_file "$KAORI_STATE_DIR/native-restore-credential-negative-verified"
    printf '%s\n' "$recovery_binding $final_plan" |
      cmp -s - "$KAORI_STATE_DIR/native-restore-credential-negative-verified" ||
      fail 'credential negative proof binding differs'
    echo 'NATIVE_DISPOSABLE_RESTORE_QUALIFICATION=PASS; material, credential negatives and continuity verified; RUNTIME=FENCED'
    return 0
  fi
  fail 'restore runtime admission fenced pending old-credential denial and continuity qualification'
  "${compose[@]}" up -d --no-deps --pull never --wait web "${workers[@]}"
  verify_before_beat
  "${compose[@]}" up -d --no-deps --pull never beat
  verify_container_identity
  verify_all
  record "$qualified" "$binding $cluster"
  rm -- "$pending"
  echo 'NATIVE_SERVER_RECOVERY=PASS; source fenced; login and actual scheduled execution pending'
}
