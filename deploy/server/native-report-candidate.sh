# Fresh install only; caller holds the canonical lock and transient root.
# All private identities stay on the host outside the checkout, never stdin.
prepare_native_report_identities() {
  local directory="/etc/kaori/targets/$project/report-candidate" owner name
  [[ ! -e "$directory" && ! -L "$directory" ]] || fail 'Report candidate identity custody already exists'
  owner="$(stat -c '%u:%g' "$KAORI_NATIVE_STARTUP_DIR")"
  [[ "$owner" =~ ^[1-9][0-9]*:[1-9][0-9]*$ ]] || fail 'measured runtime UID/GID required'
  command -v openssl >/dev/null || fail 'OpenSSL required for independent signing identities'
  mkdir -m 0700 "$directory" || fail 'Report custody creation failed'
  for name in secret-id web.secret-id maintenance-worker.secret-id reports-worker.secret-id publisher.pem; do
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$directory/$name" 2>/dev/null ||
      fail 'Report identity generation failed'
    chmod 0600 "$directory/$name" && chown "$owner" "$directory/$name" ||
      fail 'Report identity custody failed'
  done
  python3 -c 'import json,subprocess,sys
from pathlib import Path
root=Path(sys.argv[1])
names=("secret-id","web.secret-id","maintenance-worker.secret-id","reports-worker.secret-id","publisher.pem")
items=[]
for name in names:
    public=subprocess.check_output(["openssl","pkey","-in",str(root/name),"-pubout"],stderr=subprocess.DEVNULL,text=True)
    items.append({"scope":"report-publisher" if name=="publisher.pem" else "report","public_key":public})
print(json.dumps(items))' "$directory"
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
