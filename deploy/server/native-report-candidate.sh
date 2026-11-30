# Sourced under canonical native lifecycle lock. No active-profile mutation.
verify_native_report_candidate() {
  require_qualified
  verify_container_identity
  observe || fail 'provider status unavailable'
  [[ "$sealed" = false && "$observed_cluster" = "$cluster" ]] || fail 'provider identity mismatch'
  # Explicit virgin Local profile; app defaults may otherwise couple Archive to Report.
  [[ "$(grep -c '^REPORT_STORAGE_BACKEND=local$' "$KAORI_APP_ENV_FILE")" = 1 &&
     "$(grep -c '^REPORT_STORAGE_BACKEND=' "$KAORI_APP_ENV_FILE")" = 1 ]] || fail 'active Local backend required'
  if grep -Eq '^(REPORT_S3_CREDENTIAL_SOURCE|REPORT_OPENBAO_|ARCHIVE_S3_BUCKET=.+|ARCHIVE_STORAGE_BACKEND=s3)' "$KAORI_APP_ENV_FILE"; then
    fail 'existing native selector or Archive dependency requires separate admission'
  fi
  local candidate_dir="/etc/kaori/targets/$project/report-candidate"
  local settings="$candidate_dir/settings.env" reader="$candidate_dir/secret-id"
  [[ -d "$candidate_dir" && ! -L "$candidate_dir" &&
     "$(readlink -f -- "$candidate_dir")" = "$candidate_dir" &&
     "$(stat -c %u:%a "$candidate_dir")" = 0:700 ]] || fail 'private candidate directory required'
  private_checkpoint_file "$settings"
  [[ -f "$reader" && ! -L "$reader" && -s "$reader" &&
     "$(readlink -f -- "$reader")" = "$reader" && "$(stat -c %a "$reader")" = 600 &&
     "$(stat -c %h "$reader")" = 1 ]] || fail 'private independent reader delivery required'
  local web_uid generation before after selectors candidate_hash
  web_uid=$("${compose[@]}" exec -T web id -u)
  [[ "$web_uid" =~ ^[1-9][0-9]*$ && "$(stat -c %u "$reader")" = "$web_uid" ]] || fail 'reader ownership differs from runtime'
  selectors="$(python3 "$SCRIPT_DIR/report-candidate-settings.py" "$settings")"
  candidate_hash="$(sha256sum "$settings" | cut -d ' ' -f1)"
  # Bind delivery generation by filesystem identity, not a digest of the secret.
  generation="$(stat -c '%d:%i:%s:%Y:%Z' "$reader")"
  before="$binding $cluster $selectors $candidate_hash $generation"
  [[ ! -e "$KAORI_STATE_DIR/report-candidate-verified" && ! -L "$KAORI_STATE_DIR/report-candidate-verified" ]] ||
    fail 'existing candidate evidence; inspect and dispose independently'
  confirm 'Verify isolated Report S3 candidate only; approved endpoint and independent reader custody confirmed'
  export KAORI_REPORT_CANDIDATE_ENV_FILE="$settings" KAORI_REPORT_CANDIDATE_SECRET_ID_FILE="$reader"
  local -a candidate_compose=("${compose[@]}" -f "$SCRIPT_DIR/secret-store/compose.report-candidate.yml")
  "${candidate_compose[@]}" config --quiet || fail 'candidate Compose render rejected'
  "${candidate_compose[@]}" run --rm --no-deps --pull never -T native-report-candidate
  observe || fail 'provider status unavailable after verification'
  [[ "$sealed" = false && "$observed_cluster" = "$cluster" ]] || fail 'provider identity changed'
  after="$binding $cluster $(python3 "$SCRIPT_DIR/report-candidate-settings.py" "$settings") $(sha256sum "$settings" | cut -d ' ' -f1) $(stat -c '%d:%i:%s:%Y:%Z' "$reader")"
  [[ "$before" = "$after" ]] || fail 'candidate settings or delivery changed during verification'
  require_qualified
  record "$KAORI_STATE_DIR/report-candidate-verified" "$before $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo 'REPORT_CANDIDATE_VERIFICATION=PASS; private evidence only; Local remains active'
}
