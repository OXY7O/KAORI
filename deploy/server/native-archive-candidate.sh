# Independent Archive onboarding under the existing native lifecycle lock.
archive_candidate_context() {
  require_qualified
  verify_container_identity
  observe || fail 'provider status unavailable'
  [[ "$sealed" = false && "$observed_cluster" = "$cluster" ]] || fail 'provider identity mismatch'
  verify_registration
  grep -Fxq 'REGISTRATION_AUTH_METHOD=jwt' <<< "$registration_result" || fail 'native registration required'
  archive_dir="/etc/kaori/targets/$project/archive-candidate"
  archive_settings="$archive_dir/settings.env"
  archive_ca="$archive_dir/s3-ca.crt"
  [[ -d "$archive_dir" && ! -L "$archive_dir" &&
     "$(readlink -f -- "$archive_dir")" = "$archive_dir" &&
     "$(stat -c %u:%a "$archive_dir")" = 0:700 ]] || fail 'private Archive candidate custody required'
  private_checkpoint_file "$archive_settings"
  archive_uid=$("${compose[@]}" exec -T web id -u)
  [[ "$archive_uid" =~ ^[1-9][0-9]*$ &&
     "$archive_uid" = "$("${compose[@]}" exec -T maintenance-worker id -u)" ]] ||
    fail 'Archive consumer image UID mismatch'
  local file
  archive_files=("$archive_dir/secret-id" "$archive_dir/web.secret-id" "$archive_dir/maintenance-worker.secret-id" "$archive_dir/publisher.pem")
  for file in "${archive_files[@]}"; do
    [[ -f "$file" && ! -L "$file" && -s "$file" && "$(readlink -f -- "$file")" = "$file" &&
       "$(stat -c %u:%a:%h "$file")" = "$archive_uid:600:1" ]] || fail 'protected independent Archive identity missing'
  done
  # Reject reuse across both fresh storage domains, not just Archive readers.
  local -a report_files=()
  local report_dir="/etc/kaori/targets/$project/report-candidate"
  for file in secret-id web.secret-id maintenance-worker.secret-id reports-worker.secret-id publisher.pem; do
    if [[ -e "$report_dir/$file" || -L "$report_dir/$file" ]]; then report_files+=("$report_dir/$file"); fi
  done
  python3 "$SCRIPT_DIR/report-activation-admission.py" distinct-jwt "${archive_files[@]}" "${report_files[@]}" ||
    fail 'Archive and Report signing identities must be independent'
  archive_selectors=$(python3 "$SCRIPT_DIR/report-candidate-settings.py" archive-candidate "$archive_settings" "$archive_ca" "$KAORI_APP_ENV_FILE") ||
    fail 'Archive candidate settings rejected'
  read -r archive_provider archive_version archive_role archive_trust <<< "$archive_selectors"
  archive_binding="$binding $cluster $archive_selectors $(sha256sum "$archive_settings" | cut -d ' ' -f1) $(stat -c '%d:%i:%s:%y:%z' "${archive_files[@]}" | paste -sd, -)"
}
archive_candidate_compose() {
  export KAORI_ARCHIVE_CANDIDATE_ENV_FILE="$archive_settings"
  export KAORI_ARCHIVE_CANDIDATE_SECRET_ID_FILE="$archive_dir/secret-id"
  export KAORI_ARCHIVE_PUBLISHER_IDENTITY_FILE="$archive_dir/publisher.pem"
  candidate_compose=("${compose[@]}" -f "$SCRIPT_DIR/secret-store/compose.archive-candidate.yml")
  unset KAORI_ARCHIVE_CANDIDATE_CA_FILE
  if [[ "$archive_trust" != system ]]; then
    export KAORI_ARCHIVE_CANDIDATE_CA_FILE="$archive_ca"
    candidate_compose+=(-f "$SCRIPT_DIR/secret-store/compose.archive-candidate-ca.yml")
  fi
}
publish_native_archive_candidate() {
  archive_candidate_context
  confirm 'Publish virgin independent Archive material using native publisher only; active profile unchanged'
  archive_candidate_compose
  "${candidate_compose[@]}" config --quiet || fail 'Archive publisher Compose render rejected'
  "${candidate_compose[@]}" run --rm --no-deps --pull never native-archive-publisher "$cluster" --archive
  echo 'ARCHIVE_PUBLICATION_COMPLETE; run archive-verify; Local remains active'
}
verify_native_archive_candidate() {
  archive_candidate_context
  local original="$archive_binding" file
  local receipt="$KAORI_STATE_DIR/archive-candidate-verified"
  if [[ -e "$receipt" || -L "$receipt" ]]; then private_checkpoint_file "$receipt"; fi
  confirm 'Verify isolated Archive S3 candidate and independent web/maintenance reader identities'
  archive_candidate_compose
  for file in "${archive_files[@]:0:3}"; do
    export KAORI_ARCHIVE_CANDIDATE_SECRET_ID_FILE="$file"
    "${candidate_compose[@]}" config --quiet || fail 'Archive candidate render rejected'
    "${candidate_compose[@]}" run --rm --no-deps --pull never -T native-archive-candidate
  done
  archive_candidate_context
  [[ "$archive_binding" = "$original" ]] || fail 'Archive candidate settings or delivery changed'
  local refreshed
  refreshed="$(mktemp "$KAORI_STATE_DIR/.archive-verified.XXXXXXXX")"
  printf '%s %s\n' "$archive_binding" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$refreshed"
  chmod 0600 "$refreshed"
  mv -T -- "$refreshed" "$receipt"
  echo 'ARCHIVE_CANDIDATE_VERIFICATION=PASS; three independent probes; Local remains active'
}


activate_native_archive() {
  archive_candidate_context
  local receipt="$KAORI_STATE_DIR/archive-candidate-verified" original="$archive_binding"
  private_checkpoint_file "$receipt"
  python3 "$SCRIPT_DIR/report-activation-admission.py" receipt "$receipt" "$archive_binding" ||
    fail 'Archive candidate evidence stale or changed'
  confirm 'Activate isolated Archive S3; external writers fenced, historical Local artifacts retained, original reader and CA custody confirmed'
  archive_candidate_context
  [[ "$archive_binding" = "$original" ]] || fail 'Archive settings or delivery changed'
  python3 "$SCRIPT_DIR/report-activation-admission.py" receipt "$receipt" "$archive_binding" ||
    fail 'Archive candidate evidence expired'
  commit_native_storage_activation archive "$archive_settings" "$archive_dir" "$archive_ca" "$archive_trust" "$archive_uid" "$archive_binding"
}
