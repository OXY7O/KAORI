# Isolated LDAP operator flow, sharing canonical lifecycle lock and enrollment.
# IDs are explicitly planned, not inferred from a database sequence.
plan_native_ldap_identities() {
  local answer
  read -r -p 'Optional planned LDAP provider IDs (comma-separated, max 7; blank to skip): ' answer
  ldap_plan=$(python3 -c 'import re,sys
raw=sys.argv[1]
if not raw:
    print("")
else:
    values=raw.split(",")
    if len(values)>7 or len(set(values))!=len(values) or any(not re.fullmatch(r"[1-9][0-9]{0,9}",v) or int(v)>2147483647 for v in values):
        raise SystemExit("Invalid exact LDAP provider ID plan")
    print(" ".join(values))' "$answer") || fail 'invalid LDAP enrollment plan'
}
prepare_native_ldap_identities() {
  local id manifest
  local -a manifests=()
  for id in $ldap_plan; do
    manifest=$(prepare_native_storage_identities "ldap-$id") || return 1
    manifests+=("$manifest")
  done
  python3 -c 'import json,sys; print(json.dumps([v for raw in sys.argv[1:] for v in json.loads(raw)]))' "${manifests[@]}"
}
ldap_candidate_context() {
  require_qualified
  verify_container_identity
  observe || fail 'provider status unavailable'
  [[ "$sealed" = false && "$observed_cluster" = "$cluster" ]] || fail 'provider identity mismatch'
  verify_registration
  grep -Fxq 'REGISTRATION_AUTH_METHOD=jwt' <<< "$registration_result" || fail 'native registration required'
  [[ "$ldap_id" =~ ^[1-9][0-9]{0,9}$ ]] && (( ldap_id <= 2147483647 )) || fail 'exact provider ID required'
  ldap_dir="/etc/kaori/targets/$project/ldap-$ldap_id-candidate"
  [[ -d "$ldap_dir" && ! -L "$ldap_dir" && "$(readlink -f -- "$ldap_dir")" = "$ldap_dir" &&
     "$(stat -c %u:%a "$ldap_dir")" = 0:700 ]] || fail 'planned LDAP identity custody required'
  ldap_uid=$("${compose[@]}" exec -T web id -u)
  [[ "$ldap_uid" =~ ^[1-9][0-9]*$ ]] || fail 'measured web UID required'
  local file
  for file in secret-id web.secret-id publisher.pem; do
    [[ -f "$ldap_dir/$file" && ! -L "$ldap_dir/$file" && "$(readlink -f -- "$ldap_dir/$file")" = "$ldap_dir/$file" &&
       "$(stat -c %u:%a:%h "$ldap_dir/$file")" = "$ldap_uid:600:1" ]] || fail 'protected LDAP identity missing'
  done
  python3 "$SCRIPT_DIR/report-activation-admission.py" distinct-jwt "$ldap_dir/secret-id" "$ldap_dir/web.secret-id" "$ldap_dir/publisher.pem" ||
    fail 'LDAP reader and publisher identities must be independent'
  # No active LDAP configuration may be superseded by this candidate.
  if grep -Eq "^KAORI_IDP_${ldap_id}_CREDENTIAL_SOURCE=openbao$" "$KAORI_APP_ENV_FILE"; then
    fail 'existing active LDAP source requires separately governed migration'
  fi
  ldap_binding="$binding $cluster $ldap_id $(stat -c '%d:%i:%s:%y:%z' "$ldap_dir/secret-id" "$ldap_dir/web.secret-id" "$ldap_dir/publisher.pem" | paste -sd, -)"
}
run_native_ldap_candidate() {
  local action="$1" ldap_id file original result proof expected_proof="" receipt refreshed
  read -r -p 'Committed LDAP provider ID: ' ldap_id
  ldap_candidate_context
  original="$ldap_binding"
  confirm "Qualify committed LDAP instance $ldap_id using its independent native identities"
  ldap_candidate_context
  [[ "$ldap_binding" = "$original" ]] || fail 'LDAP custody changed'
  export KAORI_LDAP_CANDIDATE_ID="$ldap_id"
  export KAORI_LDAP_CANDIDATE_READER="$ldap_dir/secret-id"
  export KAORI_LDAP_CANDIDATE_PUBLISHER="$ldap_dir/publisher.pem"
  local -a candidate_compose=("${compose[@]}" -f "$SCRIPT_DIR/secret-store/compose.ldap-candidate.yml")
  "${candidate_compose[@]}" config --quiet || fail 'LDAP candidate Compose render rejected'
  if [[ "$action" = publish ]]; then
    "${candidate_compose[@]}" run --rm --no-deps --pull never native-ldap-publisher \
      flask --app run:app ldap-credentials-store --action publish --provider-id "$ldap_id" --cluster-id "$cluster"
  else
    for file in secret-id web.secret-id; do
      export KAORI_LDAP_CANDIDATE_READER="$ldap_dir/$file"
      result=$("${candidate_compose[@]}" run --rm --no-deps --pull never -T native-ldap-reader \
        flask --app run:app ldap-credentials-store --action verify-candidate --provider-id "$ldap_id" --cluster-id "$cluster") ||
        fail 'LDAP reader verification failed'
      proof=$(printf '%s\n' "$result" | grep -Ex "LDAP_NATIVE_VERIFY_CANDIDATE=PASS; provider=$ldap_id; revision=[1-9][0-9]*; store=[1-9][0-9]*; version=1; not activated") ||
        fail 'LDAP reader evidence missing'
      [[ "$proof" != * || fail 'duplicate LDAP proof'
      if [[ -z "$expected_proof" ]]; then expected_proof="$proof"; fi
      [[ "$proof" = "$expected_proof" ]] || fail 'LDAP committed scope changed between reader probes'
      printf '%s\n' "$proof"
    done
  fi
  ldap_candidate_context
  [[ "$ldap_binding" = "$original" ]] || fail 'LDAP candidate scope or delivery changed'
  if [[ "$action" = verify-candidate ]]; then
    receipt="$KAORI_STATE_DIR/ldap-$ldap_id-candidate-verified"
    if [[ -e "$receipt" || -L "$receipt" ]]; then private_checkpoint_file "$receipt"; fi
    refreshed="$(mktemp "$KAORI_STATE_DIR/.ldap-verified.XXXXXXXX")"
    printf '%s %s %s\n' "$ldap_binding" "$expected_proof" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$refreshed"
    chmod 0600 "$refreshed"
    mv -T -- "$refreshed" "$receipt"
  fi
  echo 'LDAP_NATIVE_CANDIDATE_ONLY; no active profile mutation'
}
\n'* ]] || fail 'duplicate LDAP proof'
      if [[ -z "$expected_proof" ]]; then expected_proof="$proof"; fi
      [[ "$proof" = "$expected_proof" ]] || fail 'LDAP committed scope changed between reader probes'
      printf '%s\n' "$proof"
    done
  fi
  ldap_candidate_context
  [[ "$ldap_binding" = "$original" ]] || fail 'LDAP candidate scope or delivery changed'
  if [[ "$action" = verify-candidate ]]; then
    receipt="$KAORI_STATE_DIR/ldap-$ldap_id-candidate-verified"
    if [[ -e "$receipt" || -L "$receipt" ]]; then private_checkpoint_file "$receipt"; fi
    refreshed="$(mktemp "$KAORI_STATE_DIR/.ldap-verified.XXXXXXXX")"
    printf '%s %s %s\n' "$ldap_binding" "$expected_proof" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$refreshed"
    chmod 0600 "$refreshed"
    mv -T -- "$refreshed" "$receipt"
  fi
  echo 'LDAP_NATIVE_CANDIDATE_ONLY; no active profile mutation'
}
