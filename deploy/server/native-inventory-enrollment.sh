# Sourced by the locked native lifecycle, never by install/start or web.
run_native_inventory_publisher_enrollment() {
  local mode="${1:-delegated}"
  [[ $# -le 1 && ( "$mode" = delegated || "$mode" = recovery ) ]] ||
    fail 'unsupported inventory enrollment mode'
  [[ $EUID = 0 && "$project" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ ]] ||
    fail 'isolated native UAT host operator required'
  [[ -f "$ROOT_DIR/deployment-bundle.json" && ! -L "$ROOT_DIR/deployment-bundle.json" ]] ||
    fail 'verified deployment bundle required for inventory enrollment'
  [[ "$external_postgres" = false ]] || fail 'bundled native target required for inventory enrollment'
  local bundle_plan pinned_worker
  local -a locked_release
  bundle_plan="$(python3 -I "$ROOT_DIR/scripts/setup/deployment_bundle.py" plan)" ||
    fail 'immutable bundle release plan unavailable'
  mapfile -t locked_release <<< "$bundle_plan"
  [[ "${#locked_release[@]}" = 6 && "${locked_release[0]}" = "$sha" &&
     "${locked_release[1]}" = "${identity[2]}" && "${locked_release[2]}" = "$image" &&
     "${locked_release[3]}" = "$KAORI_POSTGRES_IMAGE" && "${locked_release[4]}" = "$KAORI_REDIS_IMAGE" &&
     "${locked_release[5]}" = "$KAORI_SECRET_STORE_IMAGE" ]] ||
    fail 'installed image or infrastructure differs from the immutable bundle release plan'
  pinned_worker="$(python3 -I "$ROOT_DIR/scripts/setup/deployment_bundle.py" verify-worker-image)" ||
    fail 'bundle worker digest unavailable'
  [[ "$pinned_worker" =~ ^ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}$ ]] ||
    fail 'exact bundled automation worker required'
  require_qualified
  verify_container_identity
  observe && [[ "$initialized" = true && "$sealed" = false && "$observed_cluster" = "$cluster" ]] ||
    fail 'inventory enrollment provider identity mismatch'
  local admission="$KAORI_STATE_DIR/inventory-enrollment-admission.json"
  local marker="$KAORI_STATE_DIR/inventory-enrollment-pending"
  [[ ! -e "$marker" && ! -L "$marker" ]] || fail 'inventory enrollment pending; reconcile native audit before retry'
  private_checkpoint_file "$admission"
  [[ "$(stat -c %s "$admission")" -le 32768 ]] || fail 'inventory enrollment admission exceeds bound'
  local envelope fingerprint evidence operator_token output
  unset operator_token
  export -n operator_token
  envelope="$(python3 -I -c '
import json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result: raise ValueError()
        result[key] = value
    return result
try:
    value=json.loads(Path(sys.argv[1]).read_text("ascii"),object_pairs_hook=unique)
    if set(value)!={"schema","target","source_sha","image","cluster_id","expires_at","plan"}: raise ValueError()
    if value["schema"]!="kaori.inventory.publisher.native_admission.v1": raise ValueError()
    if [value[n] for n in ("target","source_sha","image","cluster_id")]!=sys.argv[2:]: raise ValueError()
    deadline=datetime.fromisoformat(value["expires_at"])
    now=datetime.now(timezone.utc)
    if deadline.utcoffset()!=timedelta(0) or not now < deadline <= now+timedelta(minutes=15): raise ValueError()
    print(json.dumps(value,separators=(",",":"),ensure_ascii=True))
except (OSError, ValueError, TypeError, KeyError):
    raise SystemExit("Invalid or expired native inventory enrollment admission") from None
' "$admission" "$project" "$sha" "$image" "$cluster")" || fail 'inventory enrollment admission denied'
  fingerprint="$(python3 -I -c 'import json,sys; print(json.load(sys.stdin)["plan"]["inventory_fingerprint"])' <<< "$envelope")"
  [[ "$fingerprint" =~ ^[a-f0-9]{64}$ ]] || fail 'admitted inventory fingerprint missing'
  evidence="$KAORI_STATE_DIR/inventory-enrollment-$fingerprint.verified"
  [[ ! -e "$evidence" && ! -L "$evidence" ]] || fail 'this exact enrollment already has a receipt'
  local -a operator_compose=("${compose[@]}" -f "$SCRIPT_DIR/secret-store/compose.inventory-enrollment.yml")
  if [[ "$mode" = recovery ]]; then
    [[ -t 0 && -t 1 && -t 2 ]] || fail 'private recovery terminal required'
    confirm 'Recover authority only to enroll the named inventory writer; no publish or Apply'
    local recovery_intake
    recovery_intake=$(mktemp "$KAORI_STATE_DIR/.inventory-recovery-intake.XXXXXXXX") ||
      fail 'could not stage the public recovery admission'
    printf '%s\n' "$envelope" > "$recovery_intake"
    chmod 0444 "$recovery_intake"
    operator_compose+=(-f "$SCRIPT_DIR/secret-store/compose.inventory-enrollment-recovery.yml" --profile inventory-enrollment)
    export KAORI_INVENTORY_RECOVERY_INTAKE="$recovery_intake"
    "${operator_compose[@]}" config --quiet || fail 'recovery operator Compose model denied'
    record "$marker" "$binding $cluster $fingerprint recovery"
    "${operator_compose[@]}" run --rm --no-deps --pull never \
      -e "APP_BUILD_SHA=$sha" -e "KAORI_NATIVE_RECOVERY_IMAGE=$image" \
      native-inventory-publisher-enrollment recover-inventory-publisher "$cluster" ||
      fail 'recovery enrollment incomplete; preserve marker and reconcile provider audit'
    record "$evidence" "$binding $cluster $fingerprint recovery"
    rm -- "$marker" "$recovery_intake"
    unset KAORI_INVENTORY_RECOVERY_INTAKE
    printf '%s\n' 'NATIVE_INVENTORY_PUBLISHER_ENROLLED=PASS; no inventory published or execution authorized.'
    return 0
  fi
  "${operator_compose[@]}" config --quiet || fail 'operator Compose model denied'
  confirm 'Enroll only the named inventory publisher; do not publish inventory, start workers or run Apply'
  read -r -s -p 'Short-lived scoped deployment operator authority: ' operator_token ||
    fail 'private operator input interrupted'
  printf '\n' >&2
  [[ -n "$operator_token" && "${#operator_token}" -le 4096 ]] || fail 'bounded operator authority required'
  record "$marker" "$binding $cluster $fingerprint"
  if ! output="$(printf '%s\n%s\n' "$envelope" "$operator_token" |
    "${operator_compose[@]}" run --rm --no-deps --pull never -T native-inventory-publisher-enrollment \
      "$project" "$sha" "$image" "$cluster")"; then
    unset operator_token
    fail 'inventory enrollment incomplete; preserve marker and reconcile provider audit'
  fi
  unset operator_token
  [[ "$output" =~ ^NATIVE_INVENTORY_ENROLLMENT_READBACK=PASS\ objects_created=[04]\ credential=retired$ ]] ||
    fail 'inventory enrollment readback or credential retirement uncertain; preserve marker'
  record "$evidence" "$binding $cluster $fingerprint"
  rm -- "$marker"
  printf '%s\n' 'NATIVE_INVENTORY_PUBLISHER_ENROLLED=PASS; no inventory published or execution authorized.'
}
