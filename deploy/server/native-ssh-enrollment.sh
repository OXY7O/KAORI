# Sourced after the exclusive native lifecycle lock is held.
run_native_ssh_credential_enrollment() (
  set +x
  set +a
  local operation="${1:-delegated}"
  [[ $# -le 1 && ( "$operation" = delegated || "$operation" = recovery ) && $EUID = 0 && "$project" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ ]] ||
    fail 'isolated native UAT installation required'
  [[ "$external_postgres" = false && -f "$ROOT_DIR/deployment-bundle.json" &&
     ! -L "$ROOT_DIR/deployment-bundle.json" ]] ||
    fail 'verified bundled qualification target required'
  local plan_text
  local -a pinned
  plan_text="$(python3 -I "$ROOT_DIR/scripts/setup/deployment_bundle.py" plan)" ||
    fail 'immutable bundle release plan unavailable'
  mapfile -t pinned <<< "$plan_text"
  [[ "${#pinned[@]}" = 6 && "${pinned[0]}" = "$sha" &&
     "${pinned[1]}" = "${identity[2]}" && "${pinned[2]}" = "$image" &&
     "${pinned[3]}" = "$KAORI_POSTGRES_IMAGE" && "${pinned[4]}" = "$KAORI_REDIS_IMAGE" &&
     "${pinned[5]}" = "$KAORI_SECRET_STORE_IMAGE" ]] ||
    fail 'installed native release differs from the qualification bundle'
  require_qualified
  verify_container_identity
  observe && [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] ||
    fail 'SSH enrollment provider identity mismatch'

  local intake="/run/kaori/$project/ssh-enrollment-intake"
  local pin="$KAORI_STATE_DIR/ssh-enrollment-reviewer.pub"
  local custody_pin="$KAORI_STATE_DIR/ssh-enrollment-custodian.pub"
  local marker="$KAORI_STATE_DIR/ssh-enrollment-pending"
  [[ ! -e "$marker" && ! -L "$marker" ]] ||
    fail 'SSH enrollment pending; reconcile provider audit before repeating'
  [[ -d "$intake" && ! -L "$intake" && "$(readlink -f -- "$intake")" = "$intake" &&
     "$(stat -c %u:%a "$intake")" = 0:700 && "$(stat -f -c %T "$intake")" = tmpfs ]] ||
    fail 'private installer intake required'
  private_checkpoint_file "$pin"
  private_checkpoint_file "$custody_pin"
  private_checkpoint_file "$intake/admission.json"
  if [[ "$operation" = delegated ]]; then private_checkpoint_file "$intake/issuer-token"; fi
  private_checkpoint_file "$intake/credential"
  export KAORI_SSH_INTAKE="$intake" KAORI_SSH_REVIEWER_PIN="$pin" KAORI_SSH_CUSTODIAN_PIN="$custody_pin"
  local -a operator=("${compose[@]}" -f "$SCRIPT_DIR/secret-store/compose.ssh-enrollment.yml"
                    --profile ssh-enrollment)
  "${operator[@]}" config --quiet || fail 'SSH operator Compose model denied'
  local admission record_id digest mode evidence result
  admission="$("${operator[@]}" run --rm --no-deps --pull never -T native-ssh-credential-enrollment \
    check "$project" "$sha" "$image" "$cluster")" || fail 'signed SSH installer approval denied'
  [[ "$admission" =~ ^([a-f0-9-]{36})\ ([a-f0-9]{64})\ (create|verify)$ ]] ||
    fail 'invalid signed SSH admission response'
  record_id="${BASH_REMATCH[1]}"
  digest="${BASH_REMATCH[2]}"
  mode="${BASH_REMATCH[3]}"
  evidence="$KAORI_STATE_DIR/ssh-enrollment-$record_id-$digest.verified"
  [[ ! -e "$evidence" && ! -L "$evidence" ]] || fail 'this exact SSH approval was already recorded'
  local readback=''
  if [[ "$operation" = recovery ]]; then
    [[ -t 0 && -t 1 && -t 2 ]] || fail 'private recovery terminal required'
    readback=$(mktemp "$intake/.ssh-readback.XXXXXXXX") || fail 'could not stage sanitized recovery readback'
    chmod 0600 "$readback"
    export KAORI_SSH_RECOVERY_READBACK="$readback"
    operator+=(-f "$SCRIPT_DIR/secret-store/compose.ssh-enrollment-recovery.yml")
    "${operator[@]}" config --quiet || fail 'recovery SSH Compose model denied'
    confirm 'Use the independently approved SSH enrollment for this UAT target only; no host access or Apply'
    record "$marker" "$binding $cluster $record_id $digest $mode"
    "${operator[@]}" run --rm --no-deps --pull never \
      -e "APP_BUILD_SHA=$sha" -e "KAORI_NATIVE_RECOVERY_IMAGE=$image" -e "KAORI_NATIVE_SSH_ADMISSION_DIGEST=$digest" \
      native-ssh-credential-enrollment recover-ssh-enrollment "$cluster" ||
      fail 'SSH recovery enrollment incomplete; preserve pending evidence and reconcile provider audit'
    private_checkpoint_file "$readback"
    [[ "$(stat -c %s "$readback")" -le 256 ]] || fail 'SSH recovery readback exceeds the approved bound'
    result=$(<"$readback")
  else
    operator+=(-f "$SCRIPT_DIR/secret-store/compose.ssh-enrollment-issuer.yml")
    "${operator[@]}" config --quiet || fail 'issuer SSH Compose model denied'
    confirm 'Use the independently approved SSH enrollment for this UAT target only; no host access or Apply'
    record "$marker" "$binding $cluster $record_id $digest $mode"
    result="$("${operator[@]}" run --rm --no-deps --pull never -T native-ssh-credential-enrollment \
      enroll "$project" "$sha" "$image" "$cluster" "$digest")" ||
      fail 'SSH enrollment incomplete; preserve pending evidence and reconcile provider audit'
  fi
  [[ "$result" =~ ^NATIVE_SSH_READBACK=PASS\ version=1\ tokens=retired\ issuer=retired\ execution=denied\ created_at=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z)$ ]] ||
    fail 'SSH readback or temporary token retirement uncertain; preserve pending evidence'
  record "$evidence" "$binding $cluster $record_id $digest $mode version=1 created_at=${BASH_REMATCH[1]}"
  if [[ -n "$readback" ]]; then rm -- "$readback"; fi
  rm -- "$marker"
  printf '%s\n' 'NATIVE_SSH_ENROLLMENT=PASS; metadata collection and access review remain separate.'
)
