# Fresh install only; caller holds the canonical lock and transient root.
# All private identities stay on the host outside the checkout, never stdin.
prepare_native_storage_identities() {
  local scope="$1" owner name
  [[ "$scope" = report || "$scope" = archive || "$scope" =~ ^ldap-[1-9][0-9]{0,9}$ ]] || fail 'unsupported identity scope'
  local directory="/etc/kaori/targets/$project/$scope-candidate"
  local -a names=(secret-id web.secret-id maintenance-worker.secret-id publisher.pem)
  if [[ "$scope" = report ]]; then names+=(reports-worker.secret-id); fi
  if [[ "$scope" = ldap-* ]]; then names=(secret-id web.secret-id publisher.pem); fi
  [[ ! -e "$directory" && ! -L "$directory" ]] || fail 'Report candidate identity custody already exists'
  owner="$(stat -c '%u:%g' "$KAORI_NATIVE_STARTUP_DIR")"
  [[ "$owner" =~ ^[1-9][0-9]*:[1-9][0-9]*$ ]] || fail 'measured runtime UID/GID required'
  command -v openssl >/dev/null || fail 'OpenSSL required for independent signing identities'
  mkdir -m 0700 "$directory" || fail 'Report custody creation failed'
  for name in "${names[@]}"; do
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$directory/$name" 2>/dev/null ||
      fail 'Report identity generation failed'
    chmod 0600 "$directory/$name" && chown "$owner" "$directory/$name" ||
      fail 'Report identity custody failed'
  done
  python3 -c 'import json,subprocess,sys
from pathlib import Path
root=Path(sys.argv[1])
scope=sys.argv[2]
names=sys.argv[3:]
items=[]
for name in names:
    public=subprocess.check_output(["openssl","pkey","-in",str(root/name),"-pubout"],stderr=subprocess.DEVNULL,text=True)
    items.append({"scope":scope+"-publisher" if name=="publisher.pem" else scope,"public_key":public})
print(json.dumps(items))' "$directory" "$scope" "${names[@]}"
}

# Sourced under canonical native lifecycle lock. No active-profile mutation.
report_candidate_context() {
  require_qualified
  verify_container_identity
  observe || fail 'provider status unavailable'
  [[ "$sealed" = false && "$observed_cluster" = "$cluster" ]] || fail 'provider identity mismatch'
  # Explicit virgin Local profile; app defaults may otherwise couple Archive to Report.
  [[ "$(grep -c '^REPORT_STORAGE_BACKEND=local$' "$KAORI_APP_ENV_FILE")" = 1 &&
     "$(grep -c '^REPORT_STORAGE_BACKEND=' "$KAORI_APP_ENV_FILE")" = 1 ]] || fail 'active Local backend required'
  if grep -Eq '^(AWS_CA_BUNDLE=|REPORT_S3_CREDENTIAL_SOURCE|REPORT_OPENBAO_|ARCHIVE_S3_BUCKET=.+|ARCHIVE_STORAGE_BACKEND=s3)' "$KAORI_APP_ENV_FILE"; then
    fail 'existing native selector or Archive dependency requires separate admission'
  fi
  candidate_dir="/etc/kaori/targets/$project/report-candidate"
  settings="$candidate_dir/settings.env"
  reader="$candidate_dir/secret-id"
  [[ -d "$candidate_dir" && ! -L "$candidate_dir" &&
     "$(readlink -f -- "$candidate_dir")" = "$candidate_dir" &&
     "$(stat -c %u:%a "$candidate_dir")" = 0:700 ]] || fail 'private candidate directory required'
  private_checkpoint_file "$settings"
  [[ -f "$reader" && ! -L "$reader" && -s "$reader" &&
     "$(readlink -f -- "$reader")" = "$reader" && "$(stat -c %a "$reader")" = 600 &&
     "$(stat -c %h "$reader")" = 1 ]] || fail 'private independent reader delivery required'
  local generation
  web_uid=$("${compose[@]}" exec -T web id -u)
  [[ "$web_uid" =~ ^[1-9][0-9]*$ && "$(stat -c %u "$reader")" = "$web_uid" ]] || fail 'reader ownership differs from runtime'
  s3_ca="$candidate_dir/s3-ca.crt"
  selectors="$(python3 "$SCRIPT_DIR/report-candidate-settings.py" "$settings" "$s3_ca")"
  read -r candidate_provider candidate_version candidate_role candidate_trust <<< "$selectors"
  candidate_hash="$(sha256sum "$settings" | cut -d ' ' -f1)"
  # Bind delivery generation by filesystem identity, not a digest of the secret.
  generation="$(stat -c '%d:%i:%s:%y:%z' "$reader")"
  before="$binding $cluster $selectors $candidate_hash $generation"
}
report_candidate_compose_trust() {
  # The settings validator binds the explicit trust mode and public CA digest.
  # Do not inherit a caller-selected path or mount CA material into normal services.
  unset KAORI_REPORT_CANDIDATE_CA_FILE
  if [[ "$selectors" != *" system" ]]; then
    export KAORI_REPORT_CANDIDATE_CA_FILE="$s3_ca"
    candidate_compose+=(-f "$SCRIPT_DIR/secret-store/compose.report-candidate-ca.yml")
  fi
}
publish_native_report_candidate() {
  report_candidate_context
  [[ "$candidate_role" = kaori-report-reader-jwt ]] || fail 'native Report reader profile required'
  local publisher="$candidate_dir/publisher.pem"
  [[ -f "$publisher" && ! -L "$publisher" && "$(readlink -f -- "$publisher")" = "$publisher" &&
     "$(stat -c %u:%a:%h "$publisher")" = "$web_uid:600:1" ]] || fail 'independent publisher identity missing'
  # Compare public identities, never raw credentials or credential digests.
  python3 "$SCRIPT_DIR/report-activation-admission.py" distinct-jwt "$publisher" "$reader" \
    "$candidate_dir/web.secret-id" "$candidate_dir/maintenance-worker.secret-id" "$candidate_dir/reports-worker.secret-id" ||
    fail 'publisher and reader identities must be independent'
  confirm 'Publish virgin Report material with enrolled native publisher only; Local remains active'
  local -a candidate_compose=("${compose[@]}" -f "$SCRIPT_DIR/secret-store/compose.report-candidate.yml")
  export KAORI_REPORT_CANDIDATE_ENV_FILE="$settings" KAORI_REPORT_CANDIDATE_SECRET_ID_FILE="$reader"
  export KAORI_REPORT_PUBLISHER_IDENTITY_FILE="$publisher"
  "${candidate_compose[@]}" config --quiet || fail 'publisher Compose render rejected'
  "${candidate_compose[@]}" run --rm --no-deps --pull never native-report-publisher "$cluster"
  echo 'REPORT_PUBLICATION_COMPLETE; run report-verify then report-stage; Local remains active'
}

verify_native_report_candidate() {
  report_candidate_context
  local original="$before"
  [[ ! -e "$KAORI_STATE_DIR/report-candidate-verified" && ! -L "$KAORI_STATE_DIR/report-candidate-verified" ]] ||
    fail 'existing candidate evidence; inspect and dispose independently'
  confirm 'Verify isolated Report S3 candidate only; approved endpoint and independent reader custody confirmed'
  export KAORI_REPORT_CANDIDATE_ENV_FILE="$settings" KAORI_REPORT_CANDIDATE_SECRET_ID_FILE="$reader"
  local -a candidate_compose=("${compose[@]}" -f "$SCRIPT_DIR/secret-store/compose.report-candidate.yml")
  report_candidate_compose_trust
  "${candidate_compose[@]}" config --quiet || fail 'candidate Compose render rejected'
  "${candidate_compose[@]}" run --rm --no-deps --pull never -T native-report-candidate
  report_candidate_context
  [[ "$original" = "$before" ]] || fail 'candidate settings, trust or delivery changed during verification'
  require_qualified
  record "$KAORI_STATE_DIR/report-candidate-verified" "$before $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo 'REPORT_CANDIDATE_VERIFICATION=PASS; private evidence only; Local remains active'
}

# Stage evidence, not live configuration. The canonical runtime remains Local.
stage_native_report_activation() {
  report_candidate_context
  local receipt="$KAORI_STATE_DIR/report-candidate-verified"
  private_checkpoint_file "$receipt"
  python3 "$SCRIPT_DIR/report-activation-admission.py" receipt "$receipt" "$before" ||
    fail 'candidate receipt is stale or does not match current context'
  [[ ! -e "$KAORI_STATE_DIR/report-activation-staged" && ! -L "$KAORI_STATE_DIR/report-activation-staged" ]] ||
    fail 'activation evidence already staged; inspect independently'
  local -a consumers=(web maintenance-worker reports-worker)
  local -a files=()
  local service uid file
  for service in "${consumers[@]}"; do
    file="$candidate_dir/$service.secret-id"
    uid=$("${compose[@]}" exec -T "$service" id -u)
    [[ "$uid" =~ ^[1-9][0-9]*$ && "$uid" = "$web_uid" ]] ||
      fail 'candidate job and consumer must have the same qualified image UID'
    [[ -f "$file" && ! -L "$file" && "$(readlink -f -- "$file")" = "$file" &&
       "$(stat -c %u:%a:%h "$file")" = "$uid:600:1" ]] ||
      fail 'independent private consumer reader missing'
    files+=("$file")
  done
  # No raw material or credential hash goes into stdout, argv or receipts.
  local identity_mode=distinct
  if [[ "$candidate_role" = kaori-report-reader-jwt ]]; then identity_mode=distinct-jwt; fi
  python3 "$SCRIPT_DIR/report-activation-admission.py" "$identity_mode" "$reader" "${files[@]}" ||
    fail 'consumer reader deliveries are not independent'
  local delivery
  delivery="$(stat -c '%d:%i:%s:%y:%z' "${files[@]}" | paste -sd, -)"
  confirm 'Stage Report activation evidence only; independently issued readers and approved S3 endpoint confirmed'
  local -a candidate_compose=("${compose[@]}" -f "$SCRIPT_DIR/secret-store/compose.report-candidate.yml")
  report_candidate_compose_trust
  export KAORI_REPORT_CANDIDATE_ENV_FILE="$settings"
  for file in "${files[@]}"; do
    export KAORI_REPORT_CANDIDATE_SECRET_ID_FILE="$file"
    "${candidate_compose[@]}" config --quiet || fail 'consumer candidate render rejected'
    "${candidate_compose[@]}" run --rm --no-deps --pull never -T native-report-candidate
  done
  local original="$before"
  report_candidate_context
  [[ "$original" = "$before" && "$delivery" = "$(stat -c '%d:%i:%s:%y:%z' "${files[@]}" | paste -sd, -)" ]] ||
    fail 'candidate profile or delivery changed during checks'
  python3 "$SCRIPT_DIR/report-activation-admission.py" receipt "$receipt" "$before" ||
    fail 'candidate evidence expired during checks'
  record "$KAORI_STATE_DIR/report-activation-staged" "$before $delivery $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo 'REPORT_ACTIVATION_STAGED=PASS; three independent candidate probes; Local remains active'
}


# Explicit transition after the existing candidate and staged evidence, under
# the same exclusive lifecycle lock. No provider or infrastructure mutation.
activate_native_report() {
  report_candidate_context
  [[ "$candidate_role" = kaori-report-reader-jwt ]] || fail 'active Report requires native JWT readers'
  verify_registration
  grep -Fxq 'REGISTRATION_AUTH_METHOD=jwt' <<< "$registration_result" || fail 'native registration required'
  local receipt="$KAORI_STATE_DIR/report-activation-staged"
  private_checkpoint_file "$receipt"
  local -a files=("$candidate_dir/web.secret-id" "$candidate_dir/maintenance-worker.secret-id" "$candidate_dir/reports-worker.secret-id")
  local delivery original="$before" file
  for file in "${files[@]}"; do
    [[ -f "$file" && ! -L "$file" && "$(readlink -f -- "$file")" = "$file" &&
       "$(stat -c %u:%a:%h "$file")" = "$web_uid:600:1" ]] || fail 'protected consumer identity missing'
  done
  python3 "$SCRIPT_DIR/report-activation-admission.py" distinct-jwt "$reader" "${files[@]}" ||
    fail 'independent Report readers required'
  delivery="$(stat -c '%d:%i:%s:%y:%z' "${files[@]}" | paste -sd, -)"
  python3 "$SCRIPT_DIR/report-activation-admission.py" receipt "$receipt" "$before $delivery" ||
    fail 'staged evidence stale or changed'
  confirm 'Activate isolated Report S3; external writers fenced, Local artifacts retained, independently protected reader and CA custody confirmed'
  report_candidate_context
  [[ "$before" = "$original" && "$delivery" = "$(stat -c '%d:%i:%s:%y:%z' "${files[@]}" | paste -sd, -)" ]] ||
    fail 'staged configuration or reader delivery changed'
  python3 "$SCRIPT_DIR/report-activation-admission.py" receipt "$receipt" "$before $delivery" ||
    fail 'staged evidence expired'
  commit_native_storage_activation report "$settings" "$candidate_dir" "$s3_ca" "$candidate_trust" "$web_uid" "$before $delivery"
}

# One guarded transition for both storage domains. Callers must validate their
# exact candidate receipt and human confirmation before entering this function.
commit_native_storage_activation() {
  local domain="$1" settings_file="$2" identity_dir="$3" ca_file="$4" trust="$5" owner="$6" evidence="$7"
  [[ "$domain" = report || "$domain" = archive ]] || fail 'unsupported storage activation scope'
  local action_prefix='' new_profile temporary_authority active_dir pending_activation previous file
  if [[ "$domain" = archive ]]; then action_prefix=archive-; fi
  active_dir="/etc/kaori/targets/$project/$domain-active"
  pending_activation="$KAORI_STATE_DIR/$domain-activation-pending"
  previous="$KAORI_STATE_DIR/$domain-local-profile.env"
  for file in "$active_dir" "$pending_activation" "$previous" "$KAORI_STATE_DIR/$domain-activation-committed"; do
    [[ ! -e "$file" && ! -L "$file" ]] || fail 'existing activation state; independent inspection required'
  done
  new_profile="$(mktemp "$(dirname "$KAORI_APP_ENV_FILE")/.$domain-app.XXXXXXXX")"
  temporary_authority="$(mktemp -d "$(dirname "$KAORI_APP_ENV_FILE")/.$domain-active.XXXXXXXX")"
  python3 "$SCRIPT_DIR/report-candidate-settings.py" "${action_prefix}active-build" "$KAORI_APP_ENV_FILE" "$settings_file" "$cluster" "$identity_dir" "$owner" > "$new_profile" ||
    fail 'active storage profile rejected'
  chmod 0755 "$temporary_authority"
  if [[ "$trust" != system ]]; then
    install -m 0644 "$ca_file" "$temporary_authority/s3-ca.crt"
  fi
  python3 "$SCRIPT_DIR/report-candidate-settings.py" "${action_prefix}active-authority" "$new_profile" "$identity_dir" \
    "$temporary_authority/s3-ca.crt" "$owner" > "$temporary_authority/intent.json" ||
    fail 'active authority generation failed'
  chmod 0644 "$temporary_authority/intent.json"
  python3 "$SCRIPT_DIR/report-candidate-settings.py" "${action_prefix}active-verify" "$new_profile" "$identity_dir" \
    "$temporary_authority/s3-ca.crt" "$owner" "$temporary_authority/intent.json" >/dev/null ||
    fail 'active authority verification failed'
  # Preserve the previous profile and record pending before runtime changes.
  (set -o noclobber; cat "$KAORI_APP_ENV_FILE" > "$previous") || fail 'previous profile custody failed'
  record "$pending_activation" "$evidence"
  trap 'rc=$?; if [[ $rc != 0 ]]; then echo "Storage activation incomplete; preserve pending state, original profile and artifacts. Never automatically replay or switch to Local." >&2; fi' EXIT
  local old_cluster="$cluster" old_ids
  old_ids="$(for service in "${infrastructure[@]}"; do "${compose[@]}" ps -a -q "$service"; done)"
  drain
  invalidate_latest_checkpoint
  mv -T -- "$temporary_authority" "$active_dir"
  mv -T -- "$new_profile" "$KAORI_APP_ENV_FILE"
  source "$SCRIPT_DIR/native-preflight.sh" "${identity[@]}"
  if [[ "$domain" = report ]]; then
    [[ "$report_active" = true ]] || fail 'active Report profile not selected'
  else
    [[ "$archive_active" = true ]] || fail 'active Archive profile not selected'
  fi
  profile="$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)"
  binding="$project $sha $image $profile"
  cluster="$old_cluster"
  "${compose[@]}" run --rm --no-deps --pull never -T validate
  "${compose[@]}" up -d --no-deps --pull never --force-recreate --wait web "${workers[@]}"
  verify_before_beat
  "${compose[@]}" up -d --no-deps --pull never --force-recreate beat
  verify_container_identity
  [[ "$(for service in "${infrastructure[@]}"; do "${compose[@]}" ps -a -q "$service"; done)" = "$old_ids" ]] ||
    fail 'infrastructure identity changed'
  verify_all
  local committed
  committed="$(mktemp "$KAORI_STATE_DIR/.native-qualified.XXXXXXXX")"
  printf '%s\n' "$binding $cluster" > "$committed"
  chmod 0600 "$committed"
  mv -T -- "$committed" "$qualified"
  record "$KAORI_STATE_DIR/$domain-activation-committed" "$binding $cluster"
  rm -- "$pending_activation"
  trap - EXIT
  printf 'NATIVE_%s_ACTIVATION=PASS; actual consumer probes complete; functional human UAT and independent recovery remain required\n' "${domain^^}"
}


# Database successor preparation only. The shared lifecycle lock is held;
# the original Local profile remains active until the shared checkpoint stop.
report_database_initial_proof() {
  local output
  output=$("$@" flask --app run:app report-credentials-store \
    --action verify-database-initial --revision "$report_database_revision" 2>/dev/null) ||
    fail 'Report database initial qualification failed'
  [[ "$output" =~ ^REPORT_DATABASE_INITIAL=PASS\ revision=$report_database_revision\ proof=([a-f0-9]{64})$ ]] ||
    fail 'unexpected initial qualification evidence'
  printf '%s\n' "${BASH_REMATCH[1]}"
}
report_database_stage_binding() {
  local file
  [[ -d "$report_database_stage" && ! -L "$report_database_stage" &&
     "$(readlink -f -- "$report_database_stage")" = "$report_database_stage" &&
     "$(stat -c %u:%a "$report_database_stage")" = 0:700 &&
     "$(find "$report_database_stage" -mindepth 1 -maxdepth 1 -printf '.\n' | wc -l)" = 2 ]] ||
    fail 'unqualified paired profile custody'
  for file in s3-write.env local-write-retain-s3.env; do
    private_checkpoint_file "$report_database_stage/$file"
  done
  sha256sum "$report_database_stage/s3-write.env" "$report_database_stage/local-write-retain-s3.env" |
    sha256sum | cut -d ' ' -f1
}
report_database_check_preparation_binding() {
  [[ "$profile" = "$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)" &&
     "$report_database_stage_hash" = "$(report_database_stage_binding)" ]] ||
    fail 'original profile or paired stage changed'
}
report_database_before_checkpoint_drain() {
  local service observed
  python3 "$SCRIPT_DIR/report-candidate-settings.py" database-stage \
    "$KAORI_APP_ENV_FILE" "$report_database_revision" "$report_database_stage" ||
    fail 'offline paired database profiles rejected'
  report_database_stage_hash="$(report_database_stage_binding)"
  for service in web reports-worker maintenance-worker; do
    observed="$(report_database_initial_proof "${compose[@]}" exec -T "$service")"
    if [[ -z "$report_database_proof" ]]; then report_database_proof="$observed"; fi
    [[ "$observed" = "$report_database_proof" ]] || fail 'initial consumer proof differs'
  done
  report_database_check_preparation_binding
  # Preserve previous payloads; stale eligibility must not survive a new drain.
  invalidate_latest_checkpoint
  echo 'REPORT_DATABASE_PRE_DRAIN=PASS 3/3'
}
report_database_after_checkpoint_drain() {
  local observed
  assert_no_writers
  assert_broker_empty
  report_database_check_preparation_binding
  # One-shot CLI uses current Local profile, without publishing service ports.
  observed="$(report_database_initial_proof "${compose[@]}" run --rm --no-deps --pull never -T web)"
  [[ "$observed" = "$report_database_proof" ]] || fail 'post-drain candidate proof differs'
  assert_no_writers
  assert_broker_empty
  report_database_check_preparation_binding
  echo 'REPORT_DATABASE_POST_DRAIN=PASS'
}
# This is an observation of the stopped candidate, not an independent
# writer fence. A host administrator must continue to exclude other writers.
report_database_stopped_binding() {
  local service cid row full_id status started finished restarts extra running actual expected='' rows=''
  running="$(docker ps -q --filter "label=com.docker.compose.project=$project")" ||
    fail 'cannot inspect running target services'
  [[ -z "$running" ]] || fail 'source must remain stopped'
  for service in "${infrastructure[@]}" "${app[@]}"; do
    cid=$("${compose[@]}" ps -a -q "$service") || fail 'cannot inspect target service'
    [[ "$cid" =~ ^[a-f0-9]{12,64}$ ]] || fail 'missing or duplicate stopped service'
    row="$(docker inspect --format '{{.Id}} {{.State.Status}} {{.State.StartedAt}} {{.State.FinishedAt}} {{.RestartCount}}' "$cid")" ||
      fail 'cannot inspect stopped service history'
    read -r full_id status started finished restarts extra <<< "$row"
    [[ "$full_id" =~ ^[a-f0-9]{64}$ && "$full_id" = "$cid"* && "$status" = exited &&
       "$started" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$ &&
       "$finished" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$ &&
       "$started" != 0001-* && "$finished" != 0001-* &&
       "$restarts" =~ ^[0-9]+$ && -z "$extra" &&
       "$row" = "$full_id $status $started $finished $restarts" ]] ||
      fail 'stopped service history unqualified'
    expected+="$full_id"$'\n'
    rows+="$service $row"$'\n'
  done
  actual="$(docker ps -aq --no-trunc --filter "label=com.docker.compose.project=$project" | LC_ALL=C sort)" ||
    fail 'cannot enumerate target containers'
  [[ "$actual" = "$(printf '%s' "$expected" | LC_ALL=C sort)" &&
     "$(printf '%s' "$expected" | LC_ALL=C sort -u | wc -l)" = "$(( ${#infrastructure[@]} + ${#app[@]} ))" ]] ||
    fail 'unexpected or duplicate target container'
  running="$(docker ps -q --filter "label=com.docker.compose.project=$project")" ||
    fail 'cannot recheck running target services'
  [[ -z "$running" ]] || fail 'source stopped state changed'
  printf '%s' "$rows" | sha256sum | cut -d ' ' -f1
}

report_database_checkpoint_binding() {
  local path="$1" file
  [[ "$path" = "$KAORI_BACKUP_DIR"/checkpoint.* && "${path%/*}" = "$KAORI_BACKUP_DIR" &&
     -d "$path" && ! -L "$path" && "$(readlink -f -- "$path")" = "$path" &&
     "$(stat -c %u:%a "$path")" = 0:700 ]] ||
    fail 'canonical private source checkpoint required'
  for file in "${checkpoint_manifest[@]}" SHA256SUMS; do
    private_checkpoint_file "$path/$file"
  done
  [[ "$(find "$path" -mindepth 1 -maxdepth 1 -printf '.\n' | wc -l)" = "$(( ${#checkpoint_manifest[@]} + 1 ))" ]] ||
    fail 'unexpected checkpoint files'
  (cd "$path"; sha256sum "${checkpoint_manifest[@]}" | cmp -s - SHA256SUMS) ||
    fail 'checkpoint manifest differs'
  version_refs
  [[ "$(cat "$path/checkpoint-format")" = native-server-v1 &&
     "$(cat "$path/source-project")" = "$project" &&
     "$(cat "$path/source-sha")" = "$sha" && "$(cat "$path/app-image")" = "$image" &&
     "$(cat "$path/provider-image")" = "$KAORI_SECRET_STORE_IMAGE" &&
     "$(cat "$path/postgres-image")" = "$KAORI_POSTGRES_IMAGE" &&
     "$(cat "$path/redis-image")" = "$KAORI_REDIS_IMAGE" &&
     "$(cat "$path/cluster-id")" = "$cluster" &&
     "$(cat "$path/app-config.sha256")" = "$(sha256sum "$KAORI_APP_ENV_FILE" | cut -d ' ' -f1)" &&
     "$(cat "$path/startup-versions")" = "$(printf '%s\n' "${refs[@]}")" ]] ||
    fail 'checkpoint source/profile identity differs'
  validate_instance_archive "$path/instance.tar" || fail 'checkpoint archive unqualified'
  sha256sum "$path/SHA256SUMS" | cut -d ' ' -f1
}

report_database_verify_stage() {
  python3 "$SCRIPT_DIR/report-candidate-settings.py" database-stage-verify \
    "$KAORI_APP_ENV_FILE" "$report_database_revision" "$report_database_stage" >/dev/null ||
    fail 'staged profile differs from exact original and revision'
}

prepare_report_database_checkpoint() {
  require_qualified
  [[ "$report_active" = false && "$archive_active" = false ]] ||
    fail 'independent Local Report and Archive profile required'
  local report_database_stage="$KAORI_STATE_DIR/report-database-stage"
  local report_database_receipt="$KAORI_STATE_DIR/report-database-prepared"
  local report_database_stage_hash='' report_database_proof='' file checkpoint_hash checkpoint_path_hash stopped_hash
  for file in "$report_database_stage" "$report_database_receipt"; do
    [[ ! -e "$file" && ! -L "$file" ]] ||
      fail 'existing database preparation; preserve for independent inspection'
  done
  # The shared checkpoint path confirms operator custody, then invokes the
  # two bounded hooks only for this action. It stops the entire source.
  trap 'rc=$?; if [[ $rc != 0 ]]; then echo "Report database preparation incomplete; preserve original profile, staged files and any checkpoint. Inspect writer state before explicit recovery; do not replay." >&2; fi' EXIT
  capture_native_checkpoint
  report_database_check_preparation_binding
  private_checkpoint_file "$KAORI_STATE_DIR/latest-native-checkpoint"
  [[ "$(cat "$KAORI_STATE_DIR/latest-native-checkpoint")" = "$checkpoint" ]] ||
    fail 'completed checkpoint is not eligible'
  report_database_verify_stage
  checkpoint_hash="$(report_database_checkpoint_binding "$checkpoint")" || fail 'completed checkpoint manifest differs'
  checkpoint_path_hash="$(printf '%s' "$checkpoint" | sha256sum | cut -d ' ' -f1)"
  verify_container_identity
  stopped_hash="$(report_database_stopped_binding)" || fail 'source must remain stopped'
  report_database_check_preparation_binding
  [[ "$(cat "$KAORI_STATE_DIR/latest-native-checkpoint")" = "$checkpoint" ]] ||
    fail 'checkpoint eligibility changed'
  record "$report_database_receipt" "report-database-prepared-v2 $binding $cluster $report_database_revision $report_database_proof $report_database_stage_hash $checkpoint_hash $checkpoint_path_hash $stopped_hash"
  trap - EXIT
  echo 'REPORT_DATABASE_PREPARATION=PASS; source stopped; original Local profile unchanged; activation not admitted'
}

check_report_database_prepared() {
  require_qualified
  [[ "$report_active" = false && "$archive_active" = false ]] ||
    fail 'independent Local Report and Archive profile required'
  local report_database_stage="$KAORI_STATE_DIR/report-database-stage"
  local receipt="$KAORI_STATE_DIR/report-database-prepared"
  local pointer="$KAORI_STATE_DIR/latest-native-checkpoint"
  local raw receipt_version rp rs ri rf rc revision proof report_database_stage_hash
  local recorded_checkpoint recorded_path recorded_stop extra path checkpoint_hash checkpoint_path_hash stopped_hash
  private_checkpoint_file "$receipt"
  [[ "$(stat -c %s "$receipt")" -le 4096 ]] || fail 'preparation receipt oversized'
  raw="$(cat "$receipt")" || fail 'cannot read preparation receipt'
  [[ "$(stat -c %s "$receipt")" = "$(( ${#raw} + 1 ))" ]] || fail 'receipt must be one exact line'
  read -r receipt_version rp rs ri rf rc revision proof report_database_stage_hash recorded_checkpoint recorded_path recorded_stop extra <<< "$raw"
  [[ "$receipt_version" = report-database-prepared-v2 &&
     "$rp $rs $ri $rf" = "$binding" && "$rc" = "$cluster" &&
     "$revision" = "$report_database_revision" &&
     "$proof" =~ ^[a-f0-9]{64}$ && "$report_database_stage_hash" =~ ^[a-f0-9]{64}$ &&
     "$recorded_checkpoint" =~ ^[a-f0-9]{64}$ && "$recorded_path" =~ ^[a-f0-9]{64}$ &&
     "$recorded_stop" =~ ^[a-f0-9]{64}$ && -z "$extra" &&
     "$raw" = "$receipt_version $binding $cluster $revision $proof $report_database_stage_hash $recorded_checkpoint $recorded_path $recorded_stop" ]] ||
    fail 'preparation receipt does not bind exact revision and target'
  private_checkpoint_file "$pointer"
  [[ "$(stat -c %s "$pointer")" -le 4096 ]] || fail 'checkpoint pointer oversized'
  path="$(cat "$pointer")" || fail 'cannot read checkpoint pointer'
  [[ "$path" != *$'\n'* && "$(stat -c %s "$pointer")" = "$(( ${#path} + 1 ))" ]] ||
    fail 'checkpoint pointer must be one exact line'
  checkpoint_path_hash="$(printf '%s' "$path" | sha256sum | cut -d ' ' -f1)"
  [[ "$checkpoint_path_hash" = "$recorded_path" ]] || fail 'checkpoint eligibility differs'
  report_database_verify_stage
  report_database_check_preparation_binding
  verify_container_identity
  stopped_hash="$(report_database_stopped_binding)" || fail 'source stopped history unavailable'
  [[ "$stopped_hash" = "$recorded_stop" ]] || fail 'source was restarted or recreated'
  checkpoint_hash="$(report_database_checkpoint_binding "$path")" || fail 'checkpoint revalidation failed'
  [[ "$checkpoint_hash" = "$recorded_checkpoint" ]] || fail 'checkpoint receipt digest differs'
  [[ "$(report_database_stopped_binding)" = "$recorded_stop" &&
     "$(cat "$pointer")" = "$path" && "$(cat "$receipt")" = "$raw" ]] ||
    fail 'prepared source changed during revalidation'
  report_database_verify_stage
  report_database_check_preparation_binding
  [[ "$(report_database_stopped_binding)" = "$recorded_stop" ]] ||
    fail 'source stopped history changed during revalidation'
  echo 'REPORT_DATABASE_PREPARED_REVALIDATION=PASS; source stopped; activation not admitted'
}

# Report database trial is restricted to a previously restored, isolated
# native candidate. Keep the predecessor lock for the whole transition.
require_report_database_recovery_lineage() {
  local restored="$KAORI_STATE_DIR/native-restore-data-ready"
  local attempted="$KAORI_STATE_DIR/native-restore-material-attempted"
  local rp rs ri rf rc predecessor restored_hash extra source_state running all
  private_checkpoint_file "$restored"
  private_checkpoint_file "$attempted"
  cmp -s -- "$restored" "$attempted" || fail 'native recovery material lineage differs'
  read -r rp rs ri rf rc predecessor restored_hash extra < "$restored"
  [[ "$rp $rs $ri $rc" = "$project $sha $image $cluster" &&
     "$rf" =~ ^[a-f0-9]{64}$ && "$restored_hash" =~ ^[a-f0-9]{64}$ &&
     "$predecessor" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ &&
     "$predecessor" != "$project" && -z "$extra" ]] ||
    fail 'independent native recovery lineage required'
  if [[ "$report_database_profile" = false ]]; then
    [[ "$rf" = "$profile" ]] || fail 'restored original profile changed'
  fi
  source_state="/var/lib/kaori/targets/$predecessor/deploy-state"
  [[ -d "$source_state" && ! -L "$source_state" &&
     "$(readlink -f -- "$source_state")" = "$source_state" &&
     "$(stat -c %u:%a "$source_state")" = 0:700 ]] ||
    fail 'independent source custody unqualified'
  private_checkpoint_file "$source_state/native-recovery-fence"
  [[ -f "$source_state/native-lifecycle.lock" && ! -L "$source_state/native-lifecycle.lock" &&
     "$(stat -c %u:%a:%h "$source_state/native-lifecycle.lock")" = 0:600:1 ]] ||
    fail 'independent source lock unqualified'
  exec 9<>"$source_state/native-lifecycle.lock"
  flock -n 9 || fail 'independent source lifecycle active'
  [[ "$(cat "$source_state/native-recovery-fence")" = "$project $cluster $restored_hash" ]] ||
    fail 'independent source recovery fence differs'
  running="$(docker ps -q --filter "label=com.docker.compose.project=$predecessor")" ||
    fail 'cannot inspect recovery predecessor'
  all="$(docker ps -aq --filter "label=com.docker.compose.project=$predecessor")" ||
    fail 'cannot inspect recovery predecessor inventory'
  [[ -z "$running" && -n "$all" ]] || fail 'recovery predecessor must remain stopped'
}

report_database_command_proof() {
  local cli_action="$1" marker="$2" expected="$3" output
  shift 3
  output=$("$@" flask --app run:app report-credentials-store \
    --action "$cli_action" --revision "$report_database_revision" 2>/dev/null) ||
    fail "Report database qualification failed: $cli_action"
  [[ "$output" = "REPORT_DATABASE_${marker}=PASS revision=$report_database_revision proof=$expected" ]] ||
    fail "Report database proof mismatch: $cli_action"
  printf '%s\n' "$output"
}

verify_database_report_consumers() {
  [[ "$report_database_profile" = true ]] || return 0
  local cli_action=verify-database-runtime marker=RUNTIME service
  local report_database_revision="$report_database_revision_active"
  [[ "$db_cluster" = "$cluster" ]] || fail 'candidate database cluster differs'
  if [[ "$report_database_mode" = local-write-retain-s3 ]]; then
    cli_action=verify-database-retained-reader
    marker=RETAINED_READER
  fi
  for service in web reports-worker maintenance-worker; do
    report_database_command_proof "$cli_action" "$marker" "$report_database_proof_active" \
      "${compose[@]}" exec -T "$service"
  done
  echo 'REPORT_DATABASE_CONSUMERS=PASS 3/3'
}

report_database_switch_profile() {
  local next="$1" selected="$report_database_stage/$1.env" tmp
  [[ "$next" = s3-write || "$next" = local-write-retain-s3 ]] || fail 'invalid selected profile'
  private_checkpoint_file "$selected"
  tmp="$(mktemp "$(dirname "$KAORI_APP_ENV_FILE")/.report-db-app.XXXXXXXX")"
  cat "$selected" > "$tmp"
  chmod 0600 "$tmp"
  cmp -s -- "$tmp" "$selected" || fail 'temporary profile differs'
  # File and parent are private host-owned paths; no symlink replacement or
  # partial in-place update. Pending state remains on every error.
  python3 - "$tmp" <<'PY'
import os, sys
with open(sys.argv[1], "rb") as stream:
    os.fsync(stream.fileno())
PY
  mv -T -- "$tmp" "$KAORI_APP_ENV_FILE"
  python3 - "$(dirname "$KAORI_APP_ENV_FILE")" <<'PY'
import os, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(fd)
finally:
    os.close(fd)
PY
}

transition_report_database_candidate() {
  local next="$1" old_cluster old_ids observed checkpoint_hash transaction_checkpoint
  local report_database_stage="$KAORI_STATE_DIR/report-database-stage"
  local original="$KAORI_STATE_DIR/report-database-transition-origin.env"
  local transaction="$KAORI_STATE_DIR/report-activation-pending"
  local committed="$KAORI_STATE_DIR/report-database-transition-committed"
  local forward_receipt="$KAORI_STATE_DIR/report-database-transition-forward"
  local proof stage_hash origin_hash context_hash selected_hash evidence qualified_tmp commit_tmp
  local -a other_workers=()
  local service
  require_qualified
  require_report_database_recovery_lineage
  old_cluster="$cluster"
  old_ids="$(for service in "${infrastructure[@]}"; do "${compose[@]}" ps -a -q "$service" || exit 1; done)" ||
    fail 'cannot inspect infrastructure identity'
  if [[ "$next" = s3-write ]]; then
    [[ "$report_database_profile" = false && "$report_active" = false && "$archive_active" = false &&
       ! -e "$original" && ! -L "$original" && ! -e "$committed" && ! -L "$committed" &&
       ! -e "$forward_receipt" && ! -L "$forward_receipt" ]] ||
      fail 'initial database activation requires original Local profile'
    check_report_database_prepared
    confirm 'Activate Report S3 on independently restored candidate only; external writers fenced and checkpoint custody confirmed'
    check_report_database_prepared
    read -r _ _ _ _ _ _ _ proof stage_hash checkpoint_hash _ _ < "$KAORI_STATE_DIR/report-database-prepared"
    [[ "$proof" =~ ^[a-f0-9]{64}$ && "$checkpoint_hash" =~ ^[a-f0-9]{64}$ ]] ||
      fail 'prepared proof unavailable'
    transaction_checkpoint="$(cat "$KAORI_STATE_DIR/latest-native-checkpoint")"
    (set -o noclobber; cat "$KAORI_APP_ENV_FILE" > "$original") ||
      fail 'original profile custody failed'
  else
    [[ "$report_database_profile" = true && "$report_database_mode" = s3-write &&
       "$report_database_revision_active" = "$report_database_revision" ]] ||
      fail 'retained-reader rollback requires exact active S3 candidate'
    proof="$report_database_proof_active"
    private_checkpoint_file "$original"
    private_checkpoint_file "$forward_receipt"
    cmp -s -- "$forward_receipt" "$committed" || fail 'original forward transition evidence differs'
    confirm 'Rollback Report writes to Local while preserving exact S3 reader; external writers fenced'
    report_database_command_proof verify-database-rollback-estate ROLLBACK_ESTATE "$proof" \
      "${compose[@]}" exec -T web
    # The existing checkpoint path drains and stops the entire candidate.
    # Capture current data, never restore the older pre-S3 database.
    capture_native_checkpoint
    transaction_checkpoint="$checkpoint"
    checkpoint_hash="$(report_database_checkpoint_binding "$checkpoint")" ||
      fail 'rollback checkpoint binding failed'
    stage_hash="$(report_database_stage_binding)" || fail 'staged profiles unavailable'
  fi
  private_checkpoint_file "$original"
  python3 "$SCRIPT_DIR/report-candidate-settings.py" database-stage-verify \
    "$original" "$report_database_revision" "$report_database_stage" >/dev/null ||
    fail 'protected paired profiles changed'
  [[ "$stage_hash" = "$(report_database_stage_binding)" ]] || fail 'paired stage hash differs'
  origin_hash="$(sha256sum "$original" | cut -d ' ' -f1)"
  context_hash="$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)"
  selected_hash="$(sha256sum "$report_database_stage/$next.env" | cut -d ' ' -f1)"
  evidence="report-database-profile-v1 $project $sha $image $cluster $report_database_revision $proof $context_hash $origin_hash $stage_hash $checkpoint_hash $next $selected_hash"
  record "$transaction" "$evidence"
  trap 'rc=$?; if [[ $rc != 0 ]]; then
    if ! "${compose[@]}" stop web beat "${workers[@]}" >/dev/null 2>&1; then
      echo "Cannot confirm failed-transition writer stop; maintain external fence." >&2
    fi
    echo "Report database transition incomplete; retain pending, checkpoint, original and both profiles. No automatic replay or ENV-only rollback." >&2
  fi' EXIT
  invalidate_latest_checkpoint
  "${compose[@]}" start postgres redis
  wait_infra
  "${compose[@]}" start secret-store
  unseal
  [[ "$observed_cluster" = "$old_cluster" ]] || fail 'provider identity changed'
  "${compose[@]}" run --rm --no-deps --pull never -T native-storage verify
  verify_registration
  version_refs
  compare_startup_material
  "${compose[@]}" run --rm --no-deps --pull never -T db-verify
  assert_no_writers
  assert_broker_empty
  if [[ "$next" = s3-write ]]; then
    observed="$(report_database_initial_proof "${compose[@]}" run --rm --no-deps --pull never -T web)" ||
      fail 'initial proof unavailable after infrastructure restart'
    [[ "$observed" = "$proof" ]] || fail 'initial candidate proof changed'
  else
    report_database_command_proof verify-database-rollback-estate ROLLBACK_ESTATE "$proof" \
      "${compose[@]}" run --rm --no-deps --pull never -T web
  fi
  assert_no_writers
  assert_broker_empty
  [[ "$context_hash" = "$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)" &&
     "$stage_hash" = "$(report_database_stage_binding)" &&
     "$(cat "$transaction")" = "$evidence" ]] || fail 'transaction binding changed'
  [[ "$origin_hash" = "$(sha256sum "$original" | cut -d ' ' -f1)" &&
     "$checkpoint_hash" = "$(report_database_checkpoint_binding "$transaction_checkpoint")" ]] ||
    fail 'original or captured checkpoint changed'
  if [[ "$next" = s3-write ]]; then
    cmp -s -- "$KAORI_APP_ENV_FILE" "$original" || fail 'original profile changed'
  else
    cmp -s -- "$KAORI_APP_ENV_FILE" "$report_database_stage/s3-write.env" || fail 'S3 profile changed'
  fi
  python3 "$SCRIPT_DIR/report-candidate-settings.py" database-stage-verify \
    "$original" "$report_database_revision" "$report_database_stage" >/dev/null ||
    fail 'protected paired profiles changed'
  report_database_switch_profile "$next"
  source "$SCRIPT_DIR/native-preflight.sh" "${identity[@]}"
  [[ "$report_database_profile" = true && "$report_database_mode" = "$next" &&
     "$report_database_revision_active" = "$report_database_revision" &&
     "$report_database_proof_active" = "$proof" && "$report_database_authority" = "$evidence" ]] ||
    fail 'exact database profile not selected'
  cluster="$old_cluster"
  profile="$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)"
  binding="$project $sha $image $profile"
  "${compose[@]}" run --rm --no-deps --pull never -T -e "KAORI_SERVER_NATIVE_TARGET=$project" validate \
    python -m scripts.validate_production_env --native-report-database-candidate
  report_database_command_proof verify-database-retained-estate RETAINED_ESTATE "$proof" \
    "${compose[@]}" run --rm --no-deps --pull never -T web
  report_database_command_proof invalidate-database-readiness READINESS_INVALIDATED "$proof" \
    "${compose[@]}" run --rm --no-deps --pull never -T web
  assert_no_writers
  assert_broker_empty
  "${compose[@]}" up -d --no-deps --pull never --force-recreate --wait maintenance-worker
  local registered=false attempt
  for attempt in {1..15}; do
    if "${compose[@]}" exec -T maintenance-worker python -c '
from celery_worker import flask_app
from app.platform_operations.jobs.dispatcher import ensure_task_registered_for_queue
from app.reports.storage.jobs import get_report_storage_verification_queue_name
from app.reports.storage.tasks import verify_report_storage_task
with flask_app.app_context():
    ensure_task_registered_for_queue(task=verify_report_storage_task, queue_name=get_report_storage_verification_queue_name())
' >/dev/null 2>&1; then registered=true; break; fi
    sleep 2
  done
  [[ "$registered" = true ]] || fail 'maintenance verification worker unavailable'
  report_database_command_proof verify-database-transition-write TRANSITION_WRITE "$proof" \
    "${compose[@]}" run --rm --no-deps --pull never -T web
  assert_broker_empty
  for service in "${workers[@]}"; do
    if [[ "$service" != maintenance-worker ]]; then other_workers+=("$service"); fi
  done
  "${compose[@]}" up -d --no-deps --pull never --force-recreate --wait web "${other_workers[@]}"
  verify_before_beat
  "${compose[@]}" up -d --no-deps --pull never --force-recreate beat
  verify_container_identity
  [[ "$(for service in "${infrastructure[@]}"; do "${compose[@]}" ps -a -q "$service" || exit 1; done)" = "$old_ids" ]] ||
    fail 'infrastructure containers changed'
  verify_all
  qualified_tmp="$(mktemp "$KAORI_STATE_DIR/.native-qualified.XXXXXXXX")"
  printf '%s\n' "$binding $cluster" > "$qualified_tmp"
  chmod 0600 "$qualified_tmp"
  mv -T -- "$qualified_tmp" "$qualified"
  if [[ "$next" = s3-write ]]; then
    record "$forward_receipt" "$evidence"
    record "$committed" "$evidence"
  else
    private_checkpoint_file "$committed"
    commit_tmp="$(mktemp "$KAORI_STATE_DIR/.report-database-committed.XXXXXXXX")"
    printf '%s\n' "$evidence" > "$commit_tmp"
    chmod 0600 "$commit_tmp"
    mv -T -- "$commit_tmp" "$committed"
  fi
  rm -- "$transaction"
  trap - EXIT
  printf 'REPORT_DATABASE_CANDIDATE_TRANSITION=PASS mode=%s; human UAT and full server recovery remain required\n' "$next"
}
