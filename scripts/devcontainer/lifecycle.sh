#!/usr/bin/env bash
# Consolidated local lifecycle entrypoint (#5577). Never target production.
set +x
set +a
unset bootstrap_root init_json parsed material
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"
[[ $# -ge 2 ]] || abort 'usage: lifecycle.sh fresh-native|fresh-native-managed-issuer|prepare-native-recovery|inspect|doctor|bootstrap|start|stop|resume|web|editor|native-checkpoint|upgrade|native-restore-data|native-recover-material|native-admit-recovery|native-stop-failed-upgrade|native-stop-failed-recovery|config-apply|config-rollback PROJECT [ARG]'
action="$1"
case "$action" in
  fresh|prepare-recovery|backup|restore) abort 'legacy ENV lifecycle retired; use the native product lifecycle' ;;
  rotate-registration|registration-workload-enroll|registration-workload-cycle|registration-workload-status|registration-workload-schedule)
    abort 'legacy registration command retired; native identity recovery requires qualification (#5968)' ;;
esac
fresh_context "$2"
shift 2
source_sha=$(git -C "$root" rev-parse HEAD)

validate_native_backup() {
  local requested="$1" recovery_port="$2" file prefix version
  local -a manifest=(kaori.dump openbao.dump instance.tar source-sha cluster-id source-project provider-image checkpoint-format startup-versions web-port)
  [[ "$requested" = /* && -d "$requested" && ! -L "$requested" ]] ||
    abort 'native checkpoint directory unavailable or not absolute'
  backup=$(cd -- "$requested" && pwd -P) || abort 'native checkpoint directory unavailable'
  [[ "$requested" = "$backup" &&
     "$(stat -c %u "$backup")" = "$(id -u)" && "$(stat -c %a "$backup")" = 700 ]] ||
    abort 'native checkpoint requires a canonical absolute owner-only directory'
  for file in "${manifest[@]}" SHA256SUMS; do
    [[ -f "$backup/$file" && ! -L "$backup/$file" && -s "$backup/$file" &&
       "$(stat -c %u "$backup/$file")" = "$(id -u)" && "$(stat -c %a "$backup/$file")" = 600 ]] ||
      abort 'native checkpoint is incomplete or not private'
  done
  [[ $(find "$backup" -mindepth 1 -maxdepth 1 -printf '.\n' | wc -l) = 11 ]] ||
    abort 'unexpected native checkpoint files'
  (cd "$backup"; sha256sum "${manifest[@]}" | cmp -s - SHA256SUMS) ||
    abort 'native checkpoint checksum mismatch'
  [[ "$(cat "$backup/checkpoint-format")" = native-v1 &&
     "$(cat "$backup/provider-image")" = "$image" &&
     "$(cat "$backup/source-sha")" = "$source_sha" ]] ||
    abort 'native restore requires exact format, source and pinned provider image'
  source_project=$(cat "$backup/source-project")
  cluster_id=$(cat "$backup/cluster-id")
  [[ "$source_project" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ && "$source_project" != "$project" &&
     "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    abort 'invalid or same-target native recovery identity'
  check_port "$(cat "$backup/web-port")"
  check_port "$recovery_port"
  [[ "$(cat "$backup/web-port")" != "$recovery_port" ]] ||
    abort 'native recovery requires a separate loopback port'
  native_versions=$(cat "$backup/startup-versions")
  [[ $(wc -l <<< "$native_versions") = 5 ]] || abort 'invalid native version references'
  for prefix in FLASK INTEGRATION RESOLVER DATABASE REDIS; do
    [[ $(grep -Ec "^${prefix}_OPENBAO_VERSION=[1-9][0-9]{0,9}$" <<< "$native_versions") = 1 ]] ||
      abort 'invalid native version references'
    version=$(sed -n "s/^${prefix}_OPENBAO_VERSION=//p" <<< "$native_versions")
    (( version <= 2147483647 )) || abort 'native version reference exceeds supported range'
  done
  local running
  running=$(docker_local ps -q --filter "label=com.docker.compose.project=$source_project")
  [[ -z "$running" ]] || abort 'stop all source target containers before native recovery'
}

case "$action" in
  fresh-native|fresh-native-managed-issuer|prepare-native-recovery)
    if [[ "$action" = prepare-native-recovery ]]; then
      [[ $# -eq 2 ]] || abort 'supply alternate loopback web port and absolute native checkpoint'
      git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
        abort 'native recovery preparation requires a clean exact source'
      validate_native_backup "$2" "$1"
    else
      [[ $# -eq 1 ]] || abort 'supply alternate loopback web port'
    fi
    options=()
    if [[ "$action" = fresh-native ]]; then options=(--native); fi
    if [[ "$action" = fresh-native-managed-issuer ]]; then options=(--native-managed-issuer); fi
    if [[ "$action" = prepare-native-recovery ]]; then options=(--prepare-native-recovery); fi
    exec bash "$root/scripts/devcontainer/fresh-install.sh" "$project" "$1" "${options[@]}"
    ;;
esac
require_native_target
command -v flock >/dev/null || abort 'flock required for exclusive lifecycle command'
# Serialize reviewed installed/recovery actions across this host's targets.
# Raw Docker and older checkout scripts are not covered by this local lock.
if [[ "$action" = native-transition-step || "$action" = native-selected-post-unseal-step ]]; then
  # Only the already-locked, verified native transition driver invokes this
  # internal action; never take a second lock or open a replacement lock file.
  [[ "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'existing verified transition lifecycle locks required'
else
  exec 8>"$HOME/.kaori-dev/fresh/lifecycle.lock"
  flock -n 8 || abort 'another local lifecycle action is active'
  exec 9>"$state/lifecycle.lock"
fi
if [[ "$action" = doctor ]]; then
  # Only the native diagnostic may coexist with foreground web. Global
  # exclusion serializes Proxy ownership and prevents concurrent lifecycle writes.
  flock -sn 9 || abort 'exclusive target lifecycle action is active'
else
  flock -n 9 || abort 'another lifecycle command is active'
fi
[[ "$action" = doctor || "$action" = native-selected-post-unseal-step ]] || require_no_fresh_credential_hold
compose=(bash "$root/scripts/devcontainer/fresh-compose.sh" "$project")
source "$root/scripts/devcontainer/local-recovery-bootstrap.sh"
workers=(inventory-worker registry-security-worker maintenance-worker runtime-worker validation-worker
  analytics-worker reports-worker forecasting-worker resolver-execution-worker resolver-maintenance-worker beat)
writers=(workspace "${workers[@]}" db-first-run db-bootstrap secret-store)

require_clean() {
  git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
    abort 'tracked source must be clean; commit/review changes before lifecycle operation'
}

require_installed() {
  if [[ -e "$state/publisher-editor-return.pending" || -L "$state/publisher-editor-return.pending" ]]; then
    [[ "$action" = inventory-publisher-workspace-return-editor ]] || abort 'incomplete editor return; reconcile through same action'
  fi
  if [[ -e "$state/publisher-web-switch.pending" || -L "$state/publisher-web-switch.pending" ]]; then
    [[ "$action" = inventory-publisher-workspace-reconcile ]] ||
      abort 'incomplete publisher workspace switch; use the guarded reconciliation action'
  fi
  if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
    case "$action" in
      doctor|worker-refresh|inventory-publisher-stage|inventory-publisher-recovery|inventory-publisher-workspace-review-decision|inventory-publisher-workspace-stage-decision|inventory-publisher-workspace-switch|inventory-publisher-workspace-reconcile|inventory-publisher-workspace-resume|inventory-publisher-workspace-return-editor|inventory-publisher-workspace-repair-review|inventory-publisher-activation-plan|inventory-publisher-activate|inventory-publisher-authentication-overlap-observe) ;;
      inventory-publisher-failed-launch-reconcile)
        [[ ( -f "$state/local-pending-publication-activation.pending" &&
             ! -L "$state/local-pending-publication-activation.pending" &&
             ! -e "$state/local-pending-publication-activation.verified" &&
             ! -L "$state/local-pending-publication-activation.verified" ) ||
           ( -f "$state/local-pending-publication-activation.verified" &&
             ! -L "$state/local-pending-publication-activation.verified" &&
             ! -e "$state/local-pending-publication-activation.pending" &&
             ! -L "$state/local-pending-publication-activation.pending" ) ]] || abort 'exact canonical recovery receipt required' ;;
      *) abort 'immutable publisher workspace is managed by its separate installer lifecycle' ;;
    esac
  fi
  [[ ! -e "$state/upgrade-pending" && ! -e "$state/native-restore-pending" ]] ||
    abort 'incomplete upgrade or recovery; inspect paired checkpoint before activation'
  if [[ "$action" != config-rollback ]]; then
    [[ ! -e "$state/config-pending" && ! -L "$state/config-pending" ]] ||
      abort 'pending configuration transaction; inspect or use guarded configuration rollback'
  fi
  [[ -f "$state/installed-source" && -f "$state/cluster-id" ]] ||
    abort 'complete first bootstrap/registration before existing-state operation'
  installed_sha=$(cat "$state/installed-source")
  cluster_id=$(cat "$state/cluster-id")
  [[ "$installed_sha" =~ ^[0-9a-f]{40}$ &&
     "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    abort 'invalid installed source or cluster receipt'
  if [[ -e "$state/portable-editor-rebuild-pending" || -L "$state/portable-editor-rebuild-pending" ]]; then
    case "$action" in
      resume|editor) require_portable_rebuild_pending ;;
      *) abort 'pending portable dependency rebuild; preserve target and inspect before reopening' ;;
    esac
  fi
}

require_same_source() {
  require_installed
  require_clean
  if [[ "$source_sha" != "$installed_sha" ]]; then
    case "$action" in
      start|stop|resume|editor)
        portable_editor_source_compatible "$installed_sha" "$source_sha" ||
          abort 'source changed; use explicit upgrade or exact recovery source' ;;
      *) abort 'source changed; use explicit upgrade or exact recovery source' ;;
    esac
  fi
}


# #5245: issuer preparation remains an independent, read-only statement
# operation. A completed, signed editor return can qualify the exact reviewed
# renewal successor; it cannot change installation or publisher authority.
issuer_receipt_source_compatible() {
  local returned="$1" policy from pin extra
  local reviewed_return=cf40c572df61541738beec5d6c08be467107d128
  local reviewed_renewal=a0698fe3b8cc2ef6b929fc5dac5f6ae133b5cce4
  [[ "$action" = issuer-receipt-prepare && "$returned" =~ ^[a-f0-9]{40}$ ]] || return 1
  portable_editor_source_compatible "$installed_sha" "$returned" || return 1
  git -C "$root" diff --quiet "$reviewed_return" "$returned" -- . &&
    git -C "$root" merge-base --is-ancestor "$returned" "$source_sha" &&
    git -C "$root" merge-base --is-ancestor "$reviewed_renewal" "$source_sha" || return 1
  # The exact Development holding successor has a separate content-addressed
  # qualification. Preserve the historical renewal route if it is unavailable.
  if issuer_holding_renewal_source_compatible; then return 0; fi
  # The policy points to the exact tested implementation candidate. The
  # candidate must extend the reviewed renewal only with this dedicated
  # gate and regression; only the pin file itself may follow that candidate.
  policy=$(git -C "$root" show "$source_sha:scripts/devcontainer/issuer-tooling-transition.tsv") || return 1
  [[ -n "$policy" && "$policy" != *$'\n'* ]] || return 1
  read -r from pin extra <<< "$policy"
  [[ "$from" = "$reviewed_return" && "$pin" =~ ^[a-f0-9]{40}$ && -z "$extra" ]] || return 1
  git -C "$root" merge-base --is-ancestor "$reviewed_renewal" "$pin" &&
    git -C "$root" merge-base --is-ancestor "$pin" "$source_sha" &&
    git -C "$root" diff --quiet "$reviewed_renewal" "$pin" -- . \
      ':(exclude)scripts/devcontainer/lifecycle.sh' \
      ':(exclude)tests/unit/test_devcontainer_issuer_source_qualification.py' &&
    git -C "$root" diff --quiet "$pin" "$source_sha" -- . \
      ':(exclude)scripts/devcontainer/issuer-tooling-transition.tsv'
}


# Only explicitly reviewed X300 holding baselines may have an issuer-only
# successor. The signed editor return remains mandatory, and the full-tree
# pin refuses any later or arbitrary source.
issuer_holding_renewal_source_compatible() {
  local reviewed_holding policy from pin extra calculated
  local -a extra_paths=()
  [[ "$action" = issuer-receipt-prepare && "$source_sha" =~ ^[a-f0-9]{40}$ ]] || return 1
  policy=$(git -C "$root" show "$source_sha:scripts/devcontainer/issuer-renewal-holding-transition.tsv" 2>/dev/null) || return 1
  [[ -n "$policy" && "$policy" != *$'\n'* ]] || return 1
  read -r from pin extra <<< "$policy"
  [[ "$pin" =~ ^[a-f0-9]{64}$ && -z "$extra" ]] || return 1
  case "$from" in
    25a17759e88577bc594f47d570575768d9da8322|9ad89067a8a02cca5a21adbd783a32a268000f38)
      reviewed_holding="$from" ;;
    f8aacf673f3e57ad70b0a98f31c2124542d1a4f1)
      reviewed_holding="$from"
      extra_paths=(':(exclude).devcontainer/compose.fresh-native.yml' ':(exclude)tests/unit/test_registration_workload_operator_contract.py') ;;
    *) return 1 ;;
  esac
  git -C "$root" merge-base --is-ancestor "$reviewed_holding" "$source_sha" || return 1
  git -C "$root" diff --quiet "$reviewed_holding" "$source_sha" -- . \
    ':(exclude)scripts/devcontainer/lifecycle.sh' \
    ':(exclude)scripts/devcontainer/issuer-renewal-holding-transition.tsv' \
    ':(exclude)tests/unit/test_devcontainer_issuer_source_qualification.py' "${extra_paths[@]}" || return 1
  # Pin the full committed tree listing (including file modes and blob IDs),
  # excluding only the self-referential policy record. Squash integration
  # preserves this identity; all later unrelated source drift is refused.
  calculated=$(git -C "$root" ls-tree -r --full-tree "$source_sha" |
    awk -F '\t' '$2 != "scripts/devcontainer/issuer-renewal-holding-transition.tsv"' |
    sha256sum) || return 1
  [[ "$calculated" = "$pin  -" ]]
}

require_issuer_receipt_source() {
  require_installed
  require_clean
  [[ "$action" = issuer-receipt-prepare ]] || abort 'issuer preparation source scope required'
  if [[ "$source_sha" = "$installed_sha" ]]; then
    require_same_source
    return 0
  fi
  [[ "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
     "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ &&
     -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
    abort 'exact portable issuer preparation source required'
  local observed
  observed=$(publisher_workspace_identity) || abort 'unique returned editor required'
  publisher_returned_predecessor "$observed" issuer >/dev/null ||
    abort 'reviewed issuer renewal source or signed editor return unavailable'
  publisher_original_workspace_intact "$observed" ||
    abort 'returned editor identity changed or HTTPS unavailable'
}

require_publisher_stage_source() {
  require_installed
  require_clean
  publisher_tooling_source_compatible "$installed_sha" "$source_sha" ||
    abort 'publisher staging requires the installed source or an exact tooling transition'
}

read_verified_publisher_runtime_source() {
  local receipt="$state/publisher-web-switch.verified" recorded changed path
  [[ -f "$receipt" && ! -L "$receipt" && "$(stat -c %u:%a:%h "$receipt")" = 1000:600:1 &&
     "$(stat -c %s "$receipt")" -le 512 ]] || return 1
  read -r _ recorded _ < "$receipt" || return 1
  [[ "$recorded" =~ ^[a-f0-9]{40}$ ]] &&
    git -C "$root" merge-base --is-ancestor "$recorded" "$source_sha" || return 1
  if [[ "$recorded" != "$source_sha" ]]; then
    # A host-only maintenance revision may operate the exact already-admitted
    # image. Application, Docker, startup and recovery module drift are denied.
    changed=$(git -C "$root" diff --name-only --no-renames "$recorded" "$source_sha") || return 1
    if [[ -n "$changed" ]]; then
      while IFS= read -r path; do
        case "$path" in
          scripts/devcontainer/lifecycle.sh|scripts/devcontainer/local-recovery-bootstrap.sh|\
          deploy/server/secret-store/INVENTORY_PUBLISHER.md|tests/unit/test_devcontainer_publisher_source_transition.py|\
          tests/unit/test_devcontainer_inventory_enrollment_intake.py|tests/unit/test_devcontainer_publisher_workspace_overlay.py|\
          .devcontainer/initialize-portable.py|.devcontainer/portable-operator.sh|scripts/devcontainer/portable_docker.py|\
          scripts/devcontainer/fresh-compose.sh|scripts/devcontainer/fresh-common.sh|scripts/devcontainer/inventory_publisher_activation.py|\
          tests/unit/test_devcontainer_publisher_activation.py|scripts/devcontainer/portable_worker_refresh.py|\
          tests/unit/test_portable_worker_refresh.py|scripts/devcontainer/inventory_publisher_handoff.py|\
          tests/unit/test_devcontainer_inventory_publisher_handoff.py|scripts/devcontainer/inventory_editor_overlap_observation.py|\
          tests/unit/test_publisher_web_overlap_observation.py) ;;
          .devcontainer/initialize-native.sh|scripts/devcontainer/publisher-tooling-transition.tsv)
            [[ "$action" = inventory-publisher-workspace-return-editor ]] || return 1
            ;;
          scripts/devcontainer/inventory_editor_material.py)
            # Retire only the signed predecessor after separately qualified
            # terminal recovery; never admit drift for enrollment or review.
            [[ "$action" = inventory-publisher-workspace-return-editor ]] &&
              portable_editor_source_compatible "$installed_sha" "$source_sha" || return 1
            ;;
          .devcontainer/compose.fresh-native.yml)
            # Admit only the one local review flag, not generic Compose changes.
            git -C "$root" show "$recorded:$path" |
              sed '/^      AUTOMATION_EXECUTION_ENABLED: "false"$/a\      KAORI_LOCAL_INVENTORY_PARSER_REVIEW: "1"' |
              cmp -s - "$root/$path" || return 1
            ;;
          *) return 1 ;;
        esac
      done <<< "$changed"
    fi
  fi
  read_verified_publisher_workspace_receipt "$recorded" && [[ -n "$publisher_workspace_approval" ]] || return 1
  docker_local publisher-workspace-image-check "$candidate" "$recorded" || return 1
  publisher_verified_runtime_source="$recorded"
}

require_publisher_enrollment_source() {
  local candidate fingerprint publisher_workspace_approval publisher_verified_runtime_source
  publisher_admitted_workspace_image=''
  require_installed
  require_clean
  [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
    abort 'publisher enrollment requires exact application and installer source'
  if [[ ! -e "$state/publisher-web-switch.verified" && ! -L "$state/publisher-web-switch.verified" ]]; then
    require_publisher_stage_source
    return
  fi
  if read_verified_publisher_workspace_receipt && [[ -z "$publisher_workspace_approval" ]]; then
    require_publisher_stage_source
  else
    read_verified_publisher_runtime_source ||
      abort 'publisher enrollment requires the exact signed and verified workspace'
  fi
  verify_ready_publisher_workspace "$candidate" "$fingerprint" ||
    abort 'verified publisher workspace image or HTTPS no longer matches'
  publisher_admitted_workspace_image="$candidate"
}

query() {
  "${compose[@]}" exec -T db psql -X -w -U postgres -d "$1" -At -v ON_ERROR_STOP=1 -c "$2"
}

verify_storage() {
  "${compose[@]}" exec -T db psql -X -w -v ON_ERROR_STOP=1 -U postgres \
    -d kaori_secret_store -f /opt/kaori-secret-store/verify-storage-schema.sql
  "${compose[@]}" exec -T db sh -ec '
    export PGPASSWORD="$KAORI_SECRET_STORE_PASSWORD" PGSSLMODE=verify-full
    export PGSSLROOTCERT="$PGDATA/kaori-secret-store-tls/ca.crt"
    psql -X -w -v ON_ERROR_STOP=1 -h db -U kaori_secret_store -d kaori_secret_store \
      -f /opt/kaori-secret-store/verify-storage-transport.sql
  '
}

verify_app() {
  # Reuse canonical migration-head/runtime admission check without its
  # unbounded wait loop. Never print a connection URL or raw exception.
  "${compose[@]}" exec -T -u vscode workspace python -c '
from scripts.wait_for_db import _current_migration_heads, _database_url, _expected_migration_heads, _runtime_database_admitted
try:
    url = _database_url()
    assert _current_migration_heads(url) == _expected_migration_heads()
    assert _runtime_database_admitted(url)
except Exception:
    raise SystemExit("ABORT: schema/head or runtime boundary not qualified") from None
print("PASS: current application schema and runtime ACL")
'
}

# For the reviewed first-checkpoint path only: the installed DB must still
# have the exact pre-migration schema, and its actual protected runtime role
# must pass the same ACL check. The newer editor is not admitted to run here.
verify_installed_transition_schema() {
  "${compose[@]}" exec -T -u vscode workspace python -c '
from scripts.wait_for_db import _current_migration_heads, _database_url, _runtime_database_admitted
try:
    url = _database_url()
    assert _current_migration_heads(url) == frozenset({"20261203_integration_origins"})
    assert _runtime_database_admitted(url)
except Exception:
    raise SystemExit("ABORT: installed checkpoint schema or runtime ACL not qualified") from None
print("PASS: installed checkpoint schema and runtime ACL")
'
}

verify_peer_inactive() {
  # Detect known same-UUID peers, in either recovery direction. This is
  # local Docker/receipt admission, not a distributed fencing guarantee.
  local receipt peer running
  for receipt in "$HOME"/.kaori-dev/fresh/kaori-dev-fresh-*/cluster-id; do
    [[ -f "$receipt" && ! -L "$receipt" ]] || continue
    [[ "$(cat "$receipt")" = "$cluster_id" ]] || continue
    peer=$(basename "$(dirname "$receipt")")
    [[ "$peer" != "$project" ]] || continue
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$peer") ||
      abort 'same-cluster peer state unavailable; cannot establish exclusion'
    [[ -z "$running" ]] ||
      abort "same-cluster peer target $peer is running; stop it before activating $project"
  done
}

publisher_workspace_identity() {
  local id observed
  id=$(docker_local ps --no-trunc -q --filter "label=com.docker.compose.project=$project" \
    --filter 'label=com.docker.compose.service=workspace') || return 1
  [[ "$id" =~ ^[a-f0-9]{64}$ ]] || return 1
  observed=$(docker_local inspect --format '{{.Id}} {{.Image}} {{.State.StartedAt}} {{.State.Running}}' "$id") || return 1
  [[ "$observed" =~ ^[a-f0-9]{64}[[:space:]]sha256:[a-f0-9]{64}[[:space:]][0-9T:.-]+Z[[:space:]]true$ ]] || return 1
  [[ "$observed" = "$id "* ]] || return 1
  printf '%s\n' "$observed"
}

verify_staged_publisher_workspace_decision() {
  local decision="$1" expected="$2" workspace original_image digest
  [[ -f "$decision" && ! -L "$decision" && "$(stat -c %u:%a:%h "$decision")" = 1000:444:1 &&
     -s "$decision" && "$(stat -c %s "$decision")" -le 4096 ]] || return 1
  [[ "$(publisher_workspace_identity)" = "$expected" ]] || return 1
  read -r workspace original_image _ <<< "$expected"
  digest=$(docker_local exec -i -u 1000 "$workspace" python -B -c \
    'from scripts.devcontainer.publisher_workspace_decision import verify_pinned_workspace_decision_cli; verify_pinned_workspace_decision_cli()' \
    --target "$project" --cluster "$cluster_id" --installed-source "$installed_sha" --candidate-source "$source_sha" \
    --original-image "$original_image" --candidate-image "$candidate" <"$decision" | sha256sum) || return 1
  digest="${digest%% *}"
  [[ "$digest" =~ ^[a-f0-9]{64}$ && "$(sha256sum <"$decision")" = "$digest  -" &&
     "$(publisher_workspace_identity)" = "$expected" && "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] || return 1
  require_clean
  printf '%s\n' "$digest"
}

# A later signed application image is a successor of the verified web image,
# not a new enrollment or update of the native installed-source receipt.
publisher_successor_original() {
  local observed="$1" new_candidate="$2" candidate fingerprint publisher_workspace_approval recorded original_image
  local verified="$state/publisher-web-switch.verified"
  [[ -f "$verified" && ! -L "$verified" && "$(stat -c %u:%a:%h "$verified")" = 1000:600:1 ]] || return 1
  read -r _ recorded _ < "$verified" || return 1
  [[ "$recorded" =~ ^[a-f0-9]{40}$ && "$recorded" != "$source_sha" ]] &&
    git -C "$root" merge-base --is-ancestor "$recorded" "$source_sha" || return 1
  read_verified_publisher_workspace_receipt "$recorded" && [[ -n "$publisher_workspace_approval" ]] || return 1
  read -r _ original_image _ <<< "$observed"
  [[ "$original_image" = "$candidate" && "$new_candidate" != "$candidate" ]] || return 1
  docker_local publisher-workspace-image-check "$candidate" "$recorded" &&
    verify_ready_publisher_workspace "$candidate" "$fingerprint" &&
    [[ "$(publisher_workspace_identity)" = "$observed" ]]
}

publisher_switch_decision_path() {
  if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
    printf '%s\n' "$state/publisher-workspace-switch-next.json"
  else
    printf '%s\n' "$state/publisher-workspace-switch-decision.json"
  fi
}

# Archive signed decisions by content before any subsequent approval can
# replace the staging filename. Historical packets are evidence, never a
# substitute for the fresh action-bound decision verified by the installer.
pin_publisher_workspace_decision() {
  local decision="$1" digest="$2" path temporary
  [[ "$digest" =~ ^[a-f0-9]{64}$ && -f "$decision" && ! -L "$decision" &&
     "$(stat -c %u:%a:%h "$decision")" = 1000:444:1 &&
     -s "$decision" && "$(stat -c %s "$decision")" -le 4096 &&
     "$(sha256sum <"$decision")" = "$digest  -" ]] || return 1
  path="$state/publisher-workspace-switch-decision.$digest.json"
  if [[ ! -e "$path" && ! -L "$path" ]]; then
    temporary=$(mktemp "$state/.publisher-pinned-decision.XXXXXXXX") || return 1
    cp -- "$decision" "$temporary" && chmod 0444 "$temporary" &&
      ln -T -- "$temporary" "$path" || { rm -f -- "$temporary"; return 1; }
    rm -f -- "$temporary"
  fi
  [[ -f "$path" && ! -L "$path" && "$(stat -c %u:%a:%h "$path")" = 1000:444:1 &&
     "$(sha256sum <"$path")" = "$digest  -" ]] && sync -f "$state"
}

# Preserve the predecessor and content-addressed new decision before writing
# the exclusive pending marker. Existing conflicting records fail closed.
publisher_successor_archive() {
  local digest="$1" decision="$2" verified="$state/publisher-web-switch.verified" path temporary
  pin_publisher_workspace_decision "$decision" "$digest" || return 1
  path="$state/publisher-web-switch.pre-$digest.verified"
  if [[ ! -e "$path" && ! -L "$path" ]]; then
    temporary=$(mktemp "$state/.publisher-successor-receipt.XXXXXXXX") || return 1
    cp -- "$verified" "$temporary" && chmod 0600 "$temporary" &&
      ln -T -- "$temporary" "$path" || { rm -f -- "$temporary"; return 1; }
    rm -f -- "$temporary"
  fi
  [[ -f "$path" && ! -L "$path" && "$(stat -c %u:%a:%h "$path")" = 1000:600:1 ]] &&
    cmp -s "$verified" "$path" && sync -f "$state"
}

publisher_successor_pending() {
  local pending="$1" verified="$2" authority digest archive original revision cluster image fingerprint extra previous_source previous_revision previous_cluster previous_image previous_fingerprint previous_authority pinned
  [[ -f "$verified" && ! -L "$verified" && "$(stat -c %u:%a:%h "$verified")" = 1000:600:1 ]] || return 1
  read -r original revision cluster image fingerprint authority extra < "$pending" || return 1
  [[ "$authority" =~ ^signed-v1:[a-f0-9]{64}$ && -z "$extra" ]] || return 1
  digest="${authority#signed-v1:}"
  pinned="$state/publisher-workspace-switch-decision.$digest.json"
  archive="$state/publisher-web-switch.pre-$digest.verified"
  [[ -f "$archive" && ! -L "$archive" && "$(stat -c %u:%a:%h "$archive")" = 1000:600:1 &&
     -f "$pinned" && ! -L "$pinned" && "$(stat -c %u:%a:%h "$pinned")" = 1000:444:1 &&
     "$(sha256sum <"$pinned")" = "$digest  -" ]] &&
    cmp -s "$verified" "$archive" || return 1
  read -r previous_source previous_revision previous_cluster previous_image previous_fingerprint previous_authority extra < "$archive" || return 1
  [[ "$previous_source" = "$original" && "$previous_cluster" = "$cluster" &&
     "$previous_fingerprint" = "$fingerprint" && "$previous_revision" != "$revision" &&
     "$previous_image" != "$image" && "$previous_authority" =~ ^signed-v1:[a-f0-9]{64}$ && -z "$extra" ]]
}

publisher_original_workspace_intact() {
  local before="$1" observed
  observed=$(publisher_workspace_identity) || return 1
  [[ "$observed" = "$before" ]] || return 1
  "${compose[@]}" exec -T -u vscode workspace python -B -c '
import ssl, urllib.error, urllib.request
from pathlib import Path
certificate = "/run/kaori/local-review/localhost.crt"
if not Path(certificate).is_file():
    certificate = "/home/vscode/.config/kaori/dev-tls/localhost.crt"
context = ssl.create_default_context(cafile=certificate)
# The interactive VS Code launcher listens on 5443, while an installer
# workspace can already be serving HTTPS at the native container port.
for port in (5443, 5000):
    try:
        with urllib.request.urlopen(f"https://localhost:{port}/auth/login", context=context, timeout=3) as reply:
            if reply.status == 200:
                break
    except urllib.error.URLError:
        continue
else:
    raise SystemExit("original HTTPS workspace is unavailable")
' >/dev/null 2>&1 || return 1
  observed=$(publisher_workspace_identity) || return 1
  [[ "$observed" = "$before" ]]
}

# Returned editor identity is not enrollment authority. Recover only the
# content-addressed, protected signed predecessor and its original TLS pin.
# Newly completed returns persist the exact editor binding; the existing
# pre-journal release has exactly one archived receipt and no other candidate.
publisher_returned_predecessor() {
  local observed="$1" mode="${2:-verify}" workspace editor_image archive digest recorded
  local pointer="$state/publisher-editor-return.verified" returned_source returned_candidate extra
  local candidate fingerprint publisher_workspace_approval return_editor_image decision
  local -a archives
  [[ "$mode" = verify || "$mode" = pin ||
     ( "$mode" = issuer && "$action" = issuer-receipt-prepare ) ]] || return 1
  [[ ! -e "$state/publisher-editor-return.pending" && ! -L "$state/publisher-editor-return.pending" &&
     ! -e "$state/publisher-web-switch.pending" && ! -L "$state/publisher-web-switch.pending" &&
     ! -e "$state/publisher-web-switch.verified" && ! -L "$state/publisher-web-switch.verified" ]] || return 1
  if [[ "$mode" != issuer ]]; then
    portable_editor_source_compatible "$installed_sha" "$source_sha" || return 1
  fi
  require_editor_return_inactive
  read -r workspace editor_image _ <<< "$observed"
  [[ "$editor_image" =~ ^sha256:[a-f0-9]{64}$ &&
     "$(docker_local image inspect --format '{{.Id}}' "$project-workspace:latest")" = "$editor_image" ]] || return 1
  return_editor_image="$editor_image"
  if [[ -e "$pointer" || -L "$pointer" ]]; then
    [[ -f "$pointer" && ! -L "$pointer" && "$(stat -c %u:%a:%h "$pointer")" = 1000:600:1 &&
       "$(stat -c %s "$pointer")" -le 512 ]] || return 1
    read -r digest returned_source returned_candidate return_editor_image extra < "$pointer" || return 1
    [[ "$digest" =~ ^[a-f0-9]{64}$ && "$returned_source" =~ ^[a-f0-9]{40}$ &&
       "$returned_candidate" =~ ^sha256:[a-f0-9]{64}$ && "$return_editor_image" = "$editor_image" &&
       -z "$extra" ]] && git -C "$root" merge-base --is-ancestor "$returned_source" "$source_sha" || return 1
    if [[ "$mode" = issuer ]]; then
      issuer_receipt_source_compatible "$returned_source" || return 1
    fi
    archive="$state/publisher-web-switch.returned-$digest.verified"
  else
    # Issuer preparation needs the actual committed editor return binding.
    [[ "$mode" != issuer ]] || return 1
    archives=("$state"/publisher-web-switch.returned-*.verified)
    [[ "${#archives[@]}" = 1 ]] || return 1
    archive="${archives[0]}"
    digest="${archive##*/publisher-web-switch.returned-}"
    digest="${digest%.verified}"
  fi
  [[ "$digest" =~ ^[a-f0-9]{64}$ && -f "$archive" && ! -L "$archive" &&
     "$(stat -c %u:%a:%h "$archive")" = 1000:600:1 && "$(stat -c %s "$archive")" -le 512 &&
     "$(sha256sum <"$archive")" = "$digest  -" ]] || return 1
  read -r _ recorded _ < "$archive" || return 1
  [[ "$recorded" =~ ^[a-f0-9]{40}$ ]] &&
    git -C "$root" merge-base --is-ancestor "$recorded" "$source_sha" || return 1
  read_publisher_workspace_receipt "$archive" "$recorded" || return 1
  [[ "$publisher_workspace_approval" =~ ^signed-v1:[a-f0-9]{64}$ && "$candidate" != "$editor_image" &&
     "$fingerprint" =~ ^[a-f0-9]{64}$ ]] || return 1
  if [[ -n "${returned_candidate:-}" ]]; then
    [[ "$returned_candidate" = "$candidate" ]] &&
      git -C "$root" merge-base --is-ancestor "$recorded" "$returned_source" || return 1
  fi
  docker_local publisher-workspace-image-check "$candidate" "$recorded" &&
    verify_returned_editor_identity && [[ "$(publisher_workspace_identity)" = "$observed" ]] || return 1
  if [[ "$mode" = pin ]]; then
    digest="${publisher_workspace_approval#signed-v1:}"
    decision="$state/publisher-workspace-switch-decision.$digest.json"
    [[ -e "$decision" || -L "$decision" ]] || decision="$state/publisher-workspace-switch-decision.json"
    pin_publisher_workspace_decision "$decision" "$digest" || return 1
  fi
  printf '%s\n' "$fingerprint"
}

# Qualify all source/target-specific review prerequisites before opening the
# expiring decision window. The switch repeats verification, not staging.
publisher_workspace_review_prerequisites() {
  local observed="$1" mode="$2" workspace original_image enrollment_image='-' previous fingerprint marker cert_path returned_fingerprint=''
  read -r workspace original_image _ <<< "$observed"
  cert_path=/home/vscode/.config/kaori/dev-tls/localhost.crt
  if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
    publisher_successor_original "$observed" "$candidate" || abort 'signed predecessor workspace differs'
    cert_path=/run/kaori/local-review/localhost.crt
  elif [[ -e "$state/publisher-editor-return.verified" || -L "$state/publisher-editor-return.verified" ]] ||
       compgen -G "$state/publisher-web-switch.returned-*.verified" >/dev/null; then
    returned_fingerprint=$(publisher_returned_predecessor "$observed") ||
      abort 'returned editor signed predecessor unavailable'
  fi
  publisher_original_workspace_intact "$observed" || abort 'original HTTPS workspace unavailable'
  for marker in "$state/local-inventory-enrollment-admission.json" "$state/local-inventory-enrollment-staged" \
    "$state/local-inventory-enrollment.pending"; do
    if [[ -e "$marker" || -L "$marker" ]]; then
      [[ ! -e "$state/local-inventory-enrollment.pending" && ! -L "$state/local-inventory-enrollment.pending" ]] ||
        abort 'preserve existing publisher enrollment state'
      enrollment_image=$(completed_publisher_enrollment_image) || abort 'completed original enrollment unavailable'
      [[ "$enrollment_image" = "$original_image" || "$cert_path" = /run/kaori/local-review/localhost.crt ||
         -n "$returned_fingerprint" ]] || abort 'existing enrollment image differs'
      break
    fi
  done
  if [[ -n "$returned_fingerprint" ]]; then
    # The editor's local HTTPS was checked independently above. Reuse the
    # immutable protected TLS bundle and require a new signed workspace decision.
    fingerprint="$returned_fingerprint"
    mode=verify
    [[ "$enrollment_image" != '-' ]] || abort 'returned editor requires original enrollment'
  else
    previous=$(docker_local exec -u 1000 "$workspace" openssl x509 -in \
      "$cert_path" -noout -fingerprint -sha256) ||
      abort 'existing HTTPS certificate unavailable'
    [[ "$previous" =~ ^sha256[[:space:]]Fingerprint=[A-F0-9:]{95}$ ]] ||
      abort 'cannot identify existing HTTPS certificate'
    fingerprint="${previous#*=}"
    fingerprint="${fingerprint//:/}"
    fingerprint="${fingerprint,,}"
  fi
  docker_local publisher-web-review-material "$candidate" "$enrollment_image" "$installed_sha" \
    "$source_sha" "$cluster_id" "$workspace" "$fingerprint" "$mode" >&2 ||
    abort 'protected HTTPS and OpenBao scope could not be verified'
  [[ "$(publisher_workspace_identity)" = "$observed" ]] || abort 'original workspace changed during review qualification'
  printf '%s\n' "$fingerprint"
}

get_pending_publisher_workspace() {
  local expected="$1" id info status mounts
  id=$(docker_local ps -a --no-trunc -q --filter "label=com.docker.compose.project=$project" \
    --filter 'label=com.docker.compose.service=workspace') || return 1
  [[ "$id" =~ ^[a-f0-9]{64}$ ]] || return 1
  info=$(docker_local inspect --format '{{.Image}} {{.HostConfig.ReadonlyRootfs}} {{.Config.User}} {{.State.Status}}' "$id") ||
    return 1
  status="${info##* }"
  [[ "$status" = running || "$status" = exited || "$status" = created ]] || return 1
  [[ "$info" = "$expected true 1000:1000 $status" ]] || return 1
  mounts=$(docker_local inspect --format '{{range .Mounts}}{{println .Destination .Type .Name .RW}}{{end}}' "$id") ||
    return 1
  ! grep -Eq '^/workspace/kaori[[:space:]]' <<< "$mounts" || return 1
  grep -Fxq '/run/kaori/local-review volume kaori-dev-native-portable-state-v1 false' <<< "$mounts" || return 1
  mounts=$(docker_local inspect --format \
    '{{range .HostConfig.Mounts}}{{if eq .Target "/run/kaori/local-review"}}{{println .Target .Type .Source .ReadOnly .VolumeOptions.Subpath}}{{end}}{{end}}' \
    "$id") || return 1
  [[ "$mounts" = "/run/kaori/local-review volume kaori-dev-native-portable-state-v1 true $project/publisher-web-review" ]] ||
    return 1
  printf '%s %s\n' "$id" "$status"
}

verify_ready_publisher_workspace() {
  local expected="$1" fingerprint="$2" observed id status attempt
  for attempt in {1..20}; do
    observed=$(get_pending_publisher_workspace "$expected") || return 1
    read -r id status <<< "$observed"
    [[ "$status" = running ]] || return 1
    if docker_local exec -u 1000 "$id" python -B -c '
import hashlib, http.client, ssl, sys
context = ssl.create_default_context(cafile="/run/kaori/local-review/localhost.crt")
connection = http.client.HTTPSConnection("localhost", 5000, context=context, timeout=2)
try:
    connection.connect()
    assert hashlib.sha256(connection.sock.getpeercert(binary_form=True)).hexdigest() == sys.argv[1]
    connection.request("GET", "/auth/login")
    assert connection.getresponse().status == 200
finally:
    connection.close()
' "$fingerprint" >/dev/null 2>&1 && [[ "$(get_pending_publisher_workspace "$expected")" = "$observed" ]]; then
      return 0
    fi
    sleep 1
  done
  return 1
}

finalize_publisher_workspace_receipt() {
  local pending="$state/publisher-web-switch.pending" verified="$state/publisher-web-switch.verified"
  if [[ -e "$verified" || -L "$verified" ]]; then
    if [[ -f "$verified" && ! -L "$verified" && "$pending" -ef "$verified" ]]; then
      :
    elif publisher_successor_pending "$pending" "$verified"; then
      mv -T -- "$pending" "$verified"
      return
    else
      return 1
    fi
  else
    ln -T -- "$pending" "$verified" || return 1
  fi
  rm -- "$pending"
}

publisher_resume_recorded_workspace() {
  local candidate="$1" fingerprint="$2" observed id status
  observed=$(get_pending_publisher_workspace "$candidate") || return 1
  read -r id status <<< "$observed"
  if [[ "$status" != running ]]; then
    confirm 'Start only the existing publisher web workspace from its recorded image'
    [[ "$(get_pending_publisher_workspace "$candidate")" = "$observed" ]] || return 1
    docker_local start "$id" >/dev/null || return 1
  fi
  verify_ready_publisher_workspace "$candidate" "$fingerprint"
}

publisher_reconcile_workspace() {
  publisher_resume_recorded_workspace "$1" "$2" || return 1
  finalize_publisher_workspace_receipt
}

read_verified_publisher_workspace_receipt() {
  local verified="$state/publisher-web-switch.verified"
  [[ ! -e "$state/publisher-web-switch.pending" && ! -L "$state/publisher-web-switch.pending" ]] || return 1
  [[ -f "$verified" && ! -L "$verified" && "$(stat -c %u:%a:%h "$verified")" = 1000:600:1 &&
     "$(stat -c %s "$verified")" -le 512 ]] || return 1
  read_publisher_workspace_receipt "$verified" "${1:-$source_sha}"
}

read_publisher_workspace_receipt() {
  local receipt="$1" expected_source="${2:-$source_sha}" original recorded_source recorded_cluster approval extra
  local decision="$state/publisher-workspace-switch-decision.json" suffix=''
  read -r original recorded_source recorded_cluster candidate fingerprint approval extra < "$receipt" || return 1
  [[ "$original" = "$installed_sha" && "$recorded_source" = "$expected_source" && "$recorded_cluster" = "$cluster_id" &&
     "$candidate" =~ ^sha256:[a-f0-9]{64}$ && "$fingerprint" =~ ^[a-f0-9]{64}$ && -z "$extra" ]] || return 1
  if [[ -n "$approval" ]]; then
    [[ "$approval" =~ ^signed-v1:[a-f0-9]{64}$ ]] || return 1
    local pinned="$state/publisher-workspace-switch-decision.${approval#signed-v1:}.json"
    if [[ -e "$pinned" || -L "$pinned" ]]; then decision="$pinned"; fi
    [[ -f "$decision" && ! -L "$decision" && "$(stat -c %u:%a:%h "$decision")" = 1000:444:1 &&
       -s "$decision" && "$(stat -c %s "$decision")" -le 4096 &&
       "$(sha256sum <"$decision")" = "${approval#signed-v1:}  -" ]] || return 1
    suffix=" $approval"
  fi
  printf '%s %s %s %s %s%s\n' "$installed_sha" "$expected_source" "$cluster_id" "$candidate" "$fingerprint" "$suffix" |
    cmp -s - "$receipt" || return 1
  publisher_workspace_approval="$approval"
}

completed_publisher_enrollment_image() {
  local staged="$state/local-inventory-enrollment-staged" original tooling cluster enrollment digest extra
  [[ -f "$staged" && ! -L "$staged" && "$(stat -c %u:%a:%h "$staged")" = 1000:444:1 &&
     "$(stat -c %s "$staged")" -le 512 ]] || return 1
  read -r original tooling cluster enrollment digest extra < "$staged" || return 1
  [[ "$original" = "$installed_sha" && "$cluster" = "$cluster_id" && -z "$extra" &&
     "$tooling" =~ ^[a-f0-9]{40}$ && "$enrollment" =~ ^sha256:[a-f0-9]{64}$ &&
     "$digest" =~ ^[a-f0-9]{64}$ ]] || return 1
  printf '%s\n' "$enrollment"
}

verify_native_ready() {
  local status rc
  status=$("${compose[@]}" exec -T secret-store env \
    BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt \
    bao status -format=json 2>/dev/null) && rc=0 || rc=$?
  if grep -Eq '"initialized"[[:space:]]*:[[:space:]]*false' <<< "$status"; then
    abort 'OpenBao is not initialized; never initialize a recovered target'
  fi
  if [[ "$rc" = 2 ]] && grep -Eq '"sealed"[[:space:]]*:[[:space:]]*true' <<< "$status"; then
    abort 'OpenBao is sealed; unseal using original shares, then retry'
  fi
  [[ "$rc" = 0 ]] &&
    grep -Eq '"initialized"[[:space:]]*:[[:space:]]*true' <<< "$status" &&
    grep -Eq '"sealed"[[:space:]]*:[[:space:]]*false' <<< "$status" ||
    abort 'OpenBao native TLS/status unavailable or unqualified'
  grep -Eq "\"cluster_id\"[[:space:]]*:[[:space:]]*\"$cluster_id\"" <<< "$status" ||
    abort 'OpenBao native cluster identity differs from expected receipt'
}

# Keep privileged operator-only Proxy services scoped to the current lifecycle.
native_proxy_service=''
cleanup_native_proxy() {
  local status=$?
  trap - EXIT
  if [[ -n "$native_proxy_service" ]] && ! "${compose[@]}" stop "$native_proxy_service"; then
    printf 'Native Proxy cleanup failed; inspect the isolated target before retrying.\n' >&2
    if (( status == 0 )); then status=1; fi
  fi
  exit "$status"
}
start_native_proxy() {
  [[ -z "$native_proxy_service" ]] || return 1
  case "$1" in native-registration-proxy|native-checkpoint-proxy) ;; *) return 1 ;; esac
  native_proxy_service="$1"
  trap cleanup_native_proxy EXIT
  "${compose[@]}" up -d --no-deps "$native_proxy_service"
}
stop_native_proxy() {
  [[ "$native_proxy_service" = "$1" ]] || return 1
  "${compose[@]}" stop "$native_proxy_service"
  native_proxy_service=''
  trap - EXIT
}

require_running_native_proxy() {
  local container
  [[ -n "$native_proxy_service" ]] || abort 'native Proxy ownership unavailable'
  container=$("${compose[@]}" ps --status running -q "$native_proxy_service") ||
    abort 'cannot inspect native Proxy status'
  [[ "$container" =~ ^[a-f0-9]{64}$ ]] ||
    abort "native Proxy $native_proxy_service is not running; inspect its logs before retrying"
}

wait_registration_proxy() {
  local attempt
  for attempt in {1..30}; do
    require_running_native_proxy
    if "${compose[@]}" run --rm --no-deps -T native-registration verify-secret-store --registration-proxy-cluster-id "$cluster_id" >/dev/null 2>&1; then
      return 0
    fi
    require_running_native_proxy
    sleep 2
  done
  abort 'native registration Proxy not qualified'
}

verify_registration() {
  local mode
  mode=$(cat "$state/install-mode")
  [[ "$mode" = native || ( "$mode" = native-recovery && "$action" = native-admit-recovery ) ]] ||
    abort 'native registration requires native installation or explicit native recovery admission'
  verify_peer_inactive
  verify_native_ready
  start_native_proxy native-registration-proxy
  wait_registration_proxy
  registration_result=$("${compose[@]}" run --rm --no-deps -T native-registration verify-internal-openbao-registration --cluster-id "$cluster_id") || abort 'registration verification failed'
  grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$registration_result" || abort 'native registration required'
  stop_native_proxy native-registration-proxy
  printf '%s\n' "$registration_result"
}

require_native_registration_admission() {
  grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "${registration_result:-}" ||
    abort 'native Proxy registration required for lifecycle admission'
  [[ ! -e "$state/runtime-registration-state" && ! -L "$state/runtime-registration-state" &&
     ! -e "$state/runtime-registration-keys" && ! -L "$state/runtime-registration-keys" ]] ||
    abort 'conflicting legacy registration receipts; review required'
  echo 'REGISTRATION_LIFETIME=NATIVE_PROXY'
}

confirm() {
  local answer
  read -r -p "$1 [type $project]: " answer
  [[ "$answer" = "$project" ]] || abort 'operator confirmation did not match target'
}

ensure_quiescent() {
  local running
  running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' \
    --filter "label=com.docker.compose.project=$project")
  while IFS= read -r service; do
    case "$service" in ''|db|redis) ;; *) abort 'unexpected running writer or one-shot service' ;; esac
  done <<< "$running"
  [[ "$(query postgres "SELECT count(*) FROM pg_stat_activity WHERE datname IN ('kaori','kaori_secret_store')")" = 0 ]] ||
    abort 'database sessions remain; exclusive checkpoint not established'
}

start_bundle_automation_worker() {
  local id
  "${compose[@]}" up -d --no-deps "$@" automation-worker
  id=$(bundle_automation_container) || abort 'cannot inspect bundled automation worker'
  [[ "$id" =~ ^[a-f0-9]{64}$ ]] || abort 'expected one running automation worker'
}

stop_optional_automation_worker() {
  # Some installed Development targets precede the bundled worker.
  local active
  active=$(docker_local ps -q --filter "label=com.docker.compose.project=$project" \
    --filter 'label=com.docker.compose.service=automation-worker') || abort 'cannot inspect automation worker'
  if [[ -n "$active" ]]; then
    [[ "$active" =~ ^[a-f0-9]{12,64}$ ]] || abort 'ambiguous automation worker state'
    "${compose[@]}" stop automation-worker
  fi
}

require_checkpoint_publisher_inactive() {
  local running
  running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project" \
    --filter 'label=com.docker.compose.service=native-inventory-publisher') ||
    abort 'cannot verify separately managed inventory publisher state'
  [[ -z "$running" ]] || abort 'drain and stop the separately admitted inventory publisher before this lifecycle action'
}

require_editor_return_inactive() {
  local marker service observed
  for marker in local-pending-publication-activation.pending local-pending-publication-activation.verified \
    local-pending-publication-dispatch.verified local-inventory-activation.pending local-inventory-activation.verified \
    local-inventory-enrollment.pending failed-launch-cleanup.pending; do
    [[ ! -e "$state/$marker" && ! -L "$state/$marker" ]] ||
      abort 'unresolved publication authority; reconcile before editor return'
  done
  for service in native-inventory-publisher editor-inventory-pending-reviewer \
    editor-inventory-pending-grant-receiver editor-inventory-pending-authentication; do
    observed=$(docker_local ps -a -q --filter "label=com.docker.compose.project=$project" \
      --filter "label=com.docker.compose.service=$service") || abort 'publisher isolation cannot be verified'
    [[ -z "$observed" ]] || abort 'publisher/checker container retained; reconcile before editor return'
  done
}

verify_returned_editor_identity() {
  local selected workspace editor_image mount_info
  selected=$(publisher_workspace_identity) || return 1
  read -r workspace editor_image _ <<< "$selected"
  [[ "$editor_image" = "$return_editor_image" && "$editor_image" != "$candidate" &&
     "$(docker_local inspect --format '{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.Privileged}}' "$workspace")" = 'false false' ]] || return 1
  mount_info=$(docker_local inspect --format '{{range .Mounts}}{{println .Destination .Type .RW}}{{end}}' "$workspace") || return 1
  grep -Fxq '/workspace/kaori bind true' <<< "$mount_info" &&
    ! grep -Eq '^/run/kaori/(inventory-publication|inventory-authentication|editor-inventory|local-review)' <<< "$mount_info" &&
    [[ "$("${compose[@]}" exec -T -u vscode workspace git -C /workspace/kaori rev-parse HEAD)" = "$source_sha" ]] &&
    "${compose[@]}" exec -T -u vscode workspace python -B -c '
import os
assert os.getenv("KAORI_DEV_VSCODE_NATIVE") == "1"
assert os.getenv("KAORI_LOCAL_REVIEW_IMMUTABLE") != "1"
' >/dev/null
}

verify_returned_editor_workspace() {
  verify_returned_editor_identity &&
    "${compose[@]}" exec -T -u vscode workspace python -B -c '
import socket
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 5443))
' >/dev/null
}

verify_recovered_publication_boundary() {
  local receipt="$state/recovery-source-project" recovery_source running
  [[ -e "$receipt" || -L "$receipt" ]] || return 0
  [[ -f "$receipt" && ! -L "$receipt" ]] || abort 'invalid recovery source receipt'
  recovery_source=$(cat "$receipt") || abort 'cannot read recovery source receipt'
  [[ "$recovery_source" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ && "$recovery_source" != "$project" ]] ||
    abort 'invalid recovery source receipt'
  running=$(docker_local ps -q --filter "label=com.docker.compose.project=$recovery_source") ||
    abort 'cannot verify original recovery source is stopped'
  [[ -z "$running" ]] || abort 'original recovered provider target is active'
  # Base recovery never restores or starts a publisher. Only an editor-only
  # handoff may coexist with the independently admitted exact writer, after the
  # protected checker shutdown is verified; all other lifecycle actions retain
  # the original checkpoint guard.
  if [[ "${action:-}" = editor ]] && docker_local publisher-editor-dispatch-check >/dev/null 2>&1; then
    return 0
  fi
  require_checkpoint_publisher_inactive
}

stop_writers() {
  # The opt-in publisher overlay is not owned by the base lifecycle. Refuse
  # before touching the base services rather than half-stopping the stack.
  require_checkpoint_publisher_inactive
  stop_optional_automation_worker
  # Caller must drain pending jobs, disconnect editors and stop web first.
  # Stop Beat before workers; retain all data and do not remove containers.
  "${compose[@]}" stop beat
  "${compose[@]}" stop "${writers[@]}"
  ensure_quiescent
}

checkpoint() {
  [[ "$(cat "$state/install-mode")" = native ]] || abort 'native checkpoint requires a native installation'
  local backup_dir
  local -a manifest=(kaori.dump openbao.dump instance.tar source-sha cluster-id source-project provider-image)
  ensure_quiescent
  verify_storage >&2
  # Identity is an application reference only, verified against the native
  # provider at resume. Never select provider encrypted KV rows to the console.
  [[ "$(query kaori "SELECT cluster_id FROM openbao_instances WHERE internal_slot='bundled'")" = "$cluster_id" ]] ||
    abort 'recorded cluster differs from canonical application identity'
  mkdir -p "$state/backups"
  backup_dir=$(mktemp -d "$state/backups/checkpoint.XXXXXXXX")
  printf '%s\n' "$installed_sha" > "$backup_dir/source-sha"
  printf '%s\n' "$cluster_id" > "$backup_dir/cluster-id"
  printf '%s\n' "$project" > "$backup_dir/source-project"
  printf '%s\n' "$image" > "$backup_dir/provider-image"
  # Native provider storage is authoritative. Never archive arbitrary ENV,
  # startup envelopes, role passwords or independent recovery shares.
  # Local delivery versions are references, not native readback proof.
  printf '%s\n' 'native-v1' > "$backup_dir/checkpoint-format"
  printf '%s\n' "$native_versions" > "$backup_dir/startup-versions"
  local web_port
  web_port=$(cat "$state/web-port")
  check_port "$web_port"
  printf '%s\n' "$web_port" > "$backup_dir/web-port"
  manifest+=(checkpoint-format startup-versions web-port)
  "${compose[@]}" exec -T db pg_dump -U postgres -d kaori \
    --format=custom --no-owner --no-acl > "$backup_dir/kaori.dump"
  "${compose[@]}" exec -T db pg_dump -U postgres -d kaori_secret_store \
    --format=custom --data-only --table=public.openbao_kv_store --no-owner --no-acl \
    > "$backup_dir/openbao.dump"
  "${compose[@]}" exec -T db pg_restore --list < "$backup_dir/kaori.dump" >/dev/null
  "${compose[@]}" exec -T db pg_restore --list < "$backup_dir/openbao.dump" >/dev/null
  # Preserve local persistent artifacts, not transient worker/broker state.
  docker_local volume inspect "${project}_kaori_instance_data" >/dev/null
  docker_local run --rm --network none \
    --mount "type=volume,source=${project}_kaori_instance_data,target=/data,readonly" \
    python:3.12-alpine tar -C /data -cf - . > "$backup_dir/instance.tar"
  ensure_quiescent
  local file
  for file in "${manifest[@]}"; do
    [[ -f "$backup_dir/$file" && ! -L "$backup_dir/$file" && -s "$backup_dir/$file" &&
       "$(stat -c %u "$backup_dir/$file")" = "$(id -u)" && "$(stat -c %a "$backup_dir/$file")" = 600 ]] ||
      abort 'checkpoint file is incomplete or not private'
  done
  (cd "$backup_dir"; sha256sum "${manifest[@]}" > SHA256SUMS; sha256sum -c --status SHA256SUMS)
  local manifest_pin
  manifest_pin=$(sha256sum -- "$backup_dir/SHA256SUMS")
  python3 -I -B "$root/scripts/devcontainer/native_transition_evidence.py" --sync-capture \
    --checkpoint "$backup_dir" --manifest-sha256 "${manifest_pin%% *}" \
    --source-project "$project" --source-sha "$installed_sha" --cluster-id "$cluster_id" \
    --web-port "$web_port" --provider-image "$image" >&2
  # The backup directory name and temporary pointer must survive interruption
  # before publishing the new checkpoint pointer.
  sync -- "$state/backups"
  local pointer
  pointer=$(mktemp "$state/latest-checkpoint.XXXXXXXX")
  printf '%s\n' "$backup_dir" > "$pointer"
  sync -- "$pointer"
  mv -T -- "$pointer" "$state/latest-checkpoint"
  sync -- "$state"
  printf '%s\n' "$backup_dir"
}

# Internal transition primitive: caller holds both lifecycle locks, has spent
# the approval, drained writers, and qualified the live startup references.
# No ordinary lifecycle command can invoke this path.
checkpoint_and_fence_native_transition() {
  local operation="$1" approval_pin="$2" candidate="$3" authority_kind="${4:-signed}" previous='' captured manifest_pin web_port
  if [[ -e "$state/latest-checkpoint" || -L "$state/latest-checkpoint" ]]; then
    [[ -f "$state/latest-checkpoint" && ! -L "$state/latest-checkpoint" ]] || abort 'invalid prior checkpoint pointer'
    previous=$(cat -- "$state/latest-checkpoint")
  fi
  # No command substitution around checkpoint: preserve its errexit behavior.
  checkpoint >/dev/null
  captured=$(cat -- "$state/latest-checkpoint")
  [[ "$captured" = "$state/"backups/checkpoint.* && "$captured" != "$previous" ]] ||
    abort 'fresh transition checkpoint not published'
  manifest_pin=$(sha256sum -- "$captured/SHA256SUMS")
  web_port=$(cat -- "$state/web-port")
  ensure_quiescent
  python3 -I -B "$root/scripts/devcontainer/native_transition_evidence.py" \
    --fence-transition-state "$state" --prior-checkpoint "$previous" \
    --operation "$operation" --approval-sha256 "$approval_pin" --candidate-sha "$candidate" --authority-kind "$authority_kind" \
    --checkpoint "$captured" --manifest-sha256 "${manifest_pin%% *}" \
    --source-project "$project" --source-sha "$installed_sha" --cluster-id "$cluster_id" \
    --web-port "$web_port" --provider-image "$image"
  # Read back the exact durable fence before handing the operation to a migrator.
  python3 -I -B "$root/scripts/devcontainer/native_transition_evidence.py" \
    --verify-transition-state "$state" \
    --operation "$operation" --approval-sha256 "$approval_pin" --candidate-sha "$candidate" --authority-kind "$authority_kind" \
    --checkpoint "$captured" --manifest-sha256 "${manifest_pin%% *}" \
    --source-project "$project" --source-sha "$installed_sha" --cluster-id "$cluster_id" \
    --web-port "$web_port" --provider-image "$image"
}

verify_native_transition_current_fence() {
  local operation="$1" approval_pin="$2" candidate="$3" authority_kind="${4:-signed}" captured manifest_pin
  [[ -f "$state/latest-checkpoint" && ! -L "$state/latest-checkpoint" ]] ||
    abort 'native transition checkpoint pointer unavailable'
  captured=$(cat "$state/latest-checkpoint")
  [[ "$captured" == "$state/backups/checkpoint."* && "${captured#"$state/backups/"}" != */* ]] ||
    abort 'native transition checkpoint differs from target'
  manifest_pin=$(sha256sum -- "$captured/SHA256SUMS")
  python3 -I -B "$root/scripts/devcontainer/native_transition_evidence.py" \
    --verify-transition-state "$state" --operation "$operation" --approval-sha256 "$approval_pin" \
    --candidate-sha "$candidate" --authority-kind "$authority_kind" --checkpoint "$captured" --manifest-sha256 "${manifest_pin%% *}" \
    --source-project "$project" --source-sha "$installed_sha" --cluster-id "$cluster_id" \
    --web-port "$(cat "$state/web-port")" --provider-image "$image"
}

verify_native_transition_candidate() {
  local candidate_image="$1" actual
  actual=$(docker_local inspect --type container --format '{{.Image}} {{.State.Status}}' "$project-workspace-1")
  [[ "$actual" = "$candidate_image running" ]] || abort 'native candidate workspace image differs'
  verify_native_ready
  verify_storage
  verify_app
  verify_registration
  require_native_registration_admission
  prepare_frontend
}

restore_payloads() {
    [[ "$action" = native-restore-data ]] || abort 'native data restore required'
    ensure_quiescent
    verify_storage
    [[ "$(query kaori "SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace")" = 0 &&
       "$(query kaori "SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace")" = 0 &&
       "$(query kaori "SELECT count(*) FROM pg_type WHERE typnamespace='public'::regnamespace")" = 0 &&
       "$(query kaori "SELECT count(*) FROM pg_namespace WHERE nspname NOT IN ('public','pg_catalog','information_schema') AND nspname NOT LIKE 'pg_%'")" = 0 &&
       "$(query kaori "SELECT count(*) FROM pg_extension WHERE extname <> 'plpgsql'")" = 0 &&
       "$(query kaori_secret_store "SELECT count(*) FROM public.openbao_kv_store")" = 0 ]] ||
      abort 'recovery databases are not empty; refuse overwrite'
    "${compose[@]}" exec -T db pg_restore --list < "$backup/kaori.dump" >/dev/null
    "${compose[@]}" exec -T db pg_restore --list < "$backup/openbao.dump" >/dev/null
    # Inspect the entire local archive before database mutation; reject
    # symlinks, hardlinks, devices and traversal rather than following them.
    docker_local run --rm -i --network none python:3.12-alpine python -c '
import pathlib, sys, tarfile
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|*") as archive:
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
            raise SystemExit("ABORT: unsupported instance archive member")
' < "$backup/instance.tar"
    # Prepare owns this explicitly created volume; refuse implicit creation.
    docker_local volume inspect "${project}_kaori_instance_data" >/dev/null
    docker_local run --rm --network none \
      --mount "type=volume,source=${project}_kaori_instance_data,target=/data" \
      python:3.12-alpine sh -ec 'test -z "$(ls -A /data)"'
    # Fence both directions before any database writes. A partial attempt
    # remains blocked and must never be retried against populated storage.
    : > "$state/native-restore-pending"
    printf '%s\n' "$cluster_id" > "$state/cluster-id"
    printf '%s\n' "$source_project" > "$state/recovery-source-project"
    printf '%s\n' "$native_versions" > "$state/recovery-startup-versions"
    "${compose[@]}" exec -T db pg_restore -U postgres -d kaori --role=kaori_migrator \
      --no-owner --no-acl --single-transaction --exit-on-error < "$backup/kaori.dump"
    "${compose[@]}" exec -T db pg_restore -U postgres -d kaori_secret_store --role=kaori_secret_store_owner \
      --data-only --no-owner --no-acl --single-transaction --exit-on-error < "$backup/openbao.dump"
    "${compose[@]}" exec -T db env PGAPPNAME=kaori-devcontainer-runtime-grants \
      psql -X -U postgres -d kaori -v ON_ERROR_STOP=1 -c 'SET ROLE kaori_migrator' -f - \
      < "$root/scripts/devcontainer/grant_postgres_runtime.sql"
    # Restore local persistent instance data only to an empty volume.
    docker_local run --rm -i --network none \
      --mount "type=volume,source=${project}_kaori_instance_data,target=/data" \
      python:3.12-alpine python -c '
import pathlib, sys, tarfile
root = pathlib.Path("/data")
if any(root.iterdir()):
    raise SystemExit("ABORT: recovery instance volume not empty")
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|*") as archive:
    for member in archive:
        if member.name.lstrip("./").split("/")[0] in ("celery-beat",):
            continue
        if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
            raise SystemExit("ABORT: unsupported instance archive member")
        archive.extract(member, path=root, filter="data")
' < "$backup/instance.tar"
    verify_storage
    [[ "$(query kaori "SELECT cluster_id FROM openbao_instances WHERE internal_slot='bundled'")" = "$cluster_id" ]] ||
      abort 'restored canonical identity does not match checkpoint'
}

unseal_existing_native() {
  local status rc attempt
    for ((attempt=0; attempt<15; attempt++)); do
      status=$("${compose[@]}" exec -T secret-store env \
        BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt \
        bao status -format=json 2>/dev/null) && rc=0 || rc=$?
      [[ "$rc" = 0 || "$rc" = 2 ]] && break
      sleep 2
    done
    for ((attempt=0; attempt<5; attempt++)); do
      [[ "$rc" = 0 || "$rc" = 2 ]] &&
        grep -Eq '"initialized"[[:space:]]*:[[:space:]]*true' <<< "$status" ||
        abort 'restored OpenBao must be initialized; never initialize recovery storage'
      if [[ "$rc" = 0 ]]; then break; fi
      grep -Eq '"sealed"[[:space:]]*:[[:space:]]*true' <<< "$status" ||
        abort 'unqualified recovery seal state'
      echo 'Use an original authorized recovery share in the hidden native prompt.'
      if ! "${compose[@]}" exec secret-store env \
        BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt bao operator unseal; then
        abort 'unseal failed; do not initialize or replay restore. Recovery may resume only at a verified boundary; pending upgrades require independent rollback.'
      fi
      status=$("${compose[@]}" exec -T secret-store env \
        BAO_ADDR=https://secret-store:8200 BAO_CACERT=/openbao/config/tls/ca.crt \
        bao status -format=json 2>/dev/null) && rc=0 || rc=$?
    done
    verify_native_ready
}

qualify_native_checkpoint_material() {
    # Bootstrap passes explicit native authority before canonical registration.
    # Existing targets must prove their registered native Proxy identity.
    if [[ "${1:-}" != native_proxy ]] && ! grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "${registration_result:-}"; then
      abort 'native Proxy registration required for checkpoint qualification'
    fi
    # Reject retired application inputs; arbitrary ENV is never archived.
    [[ -f "$root/.env" && ! -L "$root/.env" && -r "$root/.env" ]] ||
      abort 'native application configuration unavailable'
    if grep -Eq '^[[:space:]]*(export[[:space:]]+)?(SECRET_KEY|INTEGRATION_CREDENTIAL_KEY|INTEGRATION_CREDENTIAL_PREVIOUS_KEYS|RESOLVER_TOKEN_SIGNING_KEY|DATABASE_URL|ADMIN_PASSWORD|REPORT_S3_ACCESS_KEY_ID|REPORT_S3_SECRET_ACCESS_KEY|ARCHIVE_S3_ACCESS_KEY_ID|ARCHIVE_S3_SECRET_ACCESS_KEY|KAORI_LDAP_BIND_PASSWORD|KAORI_GOOGLE_CLIENT_SECRET|KAORI_GITHUB_CLIENT_SECRET)[[:space:]]*=' "$root/.env"; then
      abort 'retired application secret assignments present in native ENV'
    fi
    native_versions=$("${compose[@]}" exec -T -u vscode workspace python -c '
from run import app
from app.security.protected_startup_material import parse_version, read_protected_material
from app.security.flask_signing_key import qualify_signing_payload as flask_key
from app.security.integration_keyring_material import qualify_keyring_payload
from app.security.resolver_signing_key import qualify_signing_payload as resolver_key
from app.security.runtime_connection_material import qualify_database_payload, qualify_redis_payload
scopes = (
    ("FLASK", "FLASK_SIGNING_KEY_FILE", flask_key),
    ("INTEGRATION", "INTEGRATION_KEYRING_FILE", qualify_keyring_payload),
    ("RESOLVER", "RESOLVER_SIGNING_KEY_FILE", resolver_key),
    ("DATABASE", "DATABASE_MATERIAL_FILE", qualify_database_payload),
    ("REDIS", "REDIS_MATERIAL_FILE", qualify_redis_payload),
)
try:
    for prefix, path_key, qualify in scopes:
        version = parse_version(app.config[prefix + "_OPENBAO_VERSION"])
        qualify(read_protected_material(app.config[path_key], version=version))
        print(f"{prefix}_OPENBAO_VERSION={version}")
except Exception:
    raise SystemExit("ABORT: native startup delivery is unqualified") from None
')
    # Require exactly one reference for each scope, no extra output.
    [[ $(wc -l <<< "$native_versions") = 5 ]] || abort 'unexpected native version reference output'
    for prefix in FLASK INTEGRATION RESOLVER DATABASE REDIS; do
      [[ $(grep -Ec "^$prefix"_OPENBAO_VERSION'=[1-9][0-9]*$' <<< "$native_versions") = 1 ]] ||
        abort 'unexpected native version reference output'
    done
    mapfile -t version_refs <<< "$native_versions"
    start_native_proxy native-checkpoint-proxy
    local attempt
    for attempt in {1..30}; do
      require_running_native_proxy
      if "${compose[@]}" run --rm --no-deps -T native-startup-proxy-compare --proxy-compare "$cluster_id" "${version_refs[@]}"; then
        stop_native_proxy native-checkpoint-proxy
        return 0
      fi
      require_running_native_proxy
      sleep 2
    done
    abort 'native checkpoint Proxy comparison failed'
}

# Keep stock and selected continuations on the same native provisioning and
# registration commands. Selected callers independently bind their phase.
provision_native_startup_schema() {
  [[ "$(query kaori "SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f','S')")" = 0 ]] || abort 'partial schema without receipt; operator inspection required'
  [[ -f "$state/postgres-runtime.input" && -z "$(find "$state/startup" -mindepth 1 -maxdepth 1 -print -quit)" ]] ||
    abort 'partial native provisioning; operator inspection required'
  if [[ -e /run/kaori/fresh-lifecycle-exchange || -L /run/kaori/fresh-lifecycle-exchange ]]; then
    (cd "$root"; python3 -B -m scripts.devcontainer.fresh_lifecycle_stage_native "$project" "$cluster_id" virgin-schema) ||
      abort 'managed fresh schema review refused; preserve target'
    require_clean
    verify_peer_inactive
    verify_native_ready
    verify_storage
    [[ "$(query kaori "SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f','S')")" = 0 &&
       -f "$state/postgres-runtime.input" && -z "$(find "$state/startup" -mindepth 1 -maxdepth 1 -print -quit)" ]] ||
      abort 'fresh schema state changed during owner review'
  else
    confirm "Confirm native startup provisioning and virgin schema bootstrap"
  fi
  printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps -T native-startup-provision "$cluster_id" --proxy-installer-stdin
  rm -- "$state/postgres-runtime.input"
  "${compose[@]}" up -d --no-deps workspace
  prepare_frontend
  "${compose[@]}" run --rm --no-deps -e KAORI_NATIVE_FRESH_BOOTSTRAP=1 -e KAORI_NATIVE_SCHEMA_ONLY=1 db-first-run
  printf "%s %s\n" "$source_sha" "$cluster_id" > "$state/native-schema-ready.tmp"
  mv -- "$state/native-schema-ready.tmp" "$state/native-schema-ready"
}

retire_native_bootstrap_root() {
  qualify_native_checkpoint_material native_proxy
  start_native_proxy native-registration-proxy
  printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps -T native-registration bootstrap-secret-store --apply --cluster-id "$cluster_id" --installer-stdin --enroll-native-proxy
  wait_registration_proxy
  retirement_result=$(printf '%s\n' "$bootstrap_root" | "${compose[@]}" run --rm --no-deps -T native-registration bootstrap-secret-store --apply --cluster-id "$cluster_id" --installer-stdin --native-proxy)
  unset bootstrap_root
  grep -Fxq 'ROOT_TOKEN_RETIREMENT=PASS' <<< "$retirement_result" &&
    grep -Fxq 'REGISTRATION_AUTH_METHOD=native_proxy' <<< "$retirement_result" ||
    abort 'initial root retirement not confirmed; preserve installation and recovery custody'
  stop_native_proxy native-registration-proxy
  verify_registration
}


case "$action" in
  inspect)
    [[ $# -eq 0 ]] || abort 'inspect takes no additional arguments'
    "${compose[@]}" ps -a
    ;;
  doctor)
    [[ $# -eq 0 ]] || abort 'doctor takes no additional arguments'
    require_same_source
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'doctor requires a completed native target'
    for pending in upgrade-pending native-restore-pending config-pending worker-recreate-pending; do
      [[ ! -e "$state/$pending" && ! -L "$state/$pending" ]] ||
        abort 'pending lifecycle transaction; inspect before doctor'
    done
    port=$(cat "$state/web-port")
    check_port "$port"
    # Never take ownership of a Proxy or operator job that was already running.
    for service in native-registration-proxy native-registration native-checkpoint-proxy native-startup-proxy-compare native-registration-workload; do
      running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$service") || abort 'cannot inspect operator service ownership'
      [[ -z "$running" ]] || abort 'existing operator service; reconcile before doctor'
    done
    "${compose[@]}" ps -a
    verify_registration
    require_native_registration_admission
    cli_evidence 'Secret storage verified' 'SECRET_STORE_STATUS=PASS'
    cli_evidence 'Service identity verified; credential lifetime requires separate validation' 'REGISTRATION_AUTHENTICATION=PASS; lifetime admission remains separate'
    verify_local_redis
    verify_workers
    curl --noproxy "*" --fail --silent --show-error --max-time 10 --output /dev/null "http://127.0.0.1:$port/health/ready"
    cli_evidence 'Application HTTP readiness verified' 'HTTP_READINESS=PASS'
    printf 'CREDENTIAL_DURABILITY=NOT_ADMITTED; registration observation is not integrated lifetime admission\n'
    ;;
  native-selected-post-unseal-step)
    # No ordinary lifecycle caller can bypass a held selected session.
    # This narrow internal continuation inherits both lifecycle locks and
    # must prove the exact accepted encrypted root scope/ordered phase.
    [[ $# = 3 && "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       ( "$1" = startup-schema || "$1" = root-retirement ) &&
       "$2" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
       "$3" =~ ^[a-f0-9]+$ && ${#3} -le 16384 &&
       -p /dev/stdin && ! -t 0 ]] || abort 'bound selected native continuation pipe required'
    selected_phase="$1"
    cluster_id="$2"
    selected_scope="$3"
    [[ "$(cat "$state/install-mode")" = native &&
       ! -e "$state/installed-source" && ! -L "$state/installed-source" &&
       ! -e "$state/cluster-id" && ! -L "$state/cluster-id" &&
       -f "$state/native-preinit" && ! -L "$state/native-preinit" &&
       "$(cat "$state/prepared-source")" = "$source_sha" ]] ||
      abort 'selected fresh native source required'
    require_clean
    selected_phase_guard() {
      (cd "$root"; python3 -B -m scripts.devcontainer.fresh_selected_post_unseal_native guard "$project" "$selected_phase" "$cluster_id" "$selected_scope") ||
        abort 'selected encrypted root phase not qualified; preserve target'
    }
    selected_phase_guard
    verify_peer_inactive
    verify_native_ready
    verify_storage
    # Never fall back to a manual schema confirmation or root token prompt.
    if [[ "$selected_phase" = startup-schema ]]; then
      [[ ! -e "$state/native-schema-ready" && ! -L "$state/native-schema-ready" &&
         -d /run/kaori/fresh-lifecycle-exchange && ! -L /run/kaori/fresh-lifecycle-exchange ]] ||
        abort 'selected virgin schema UI review exchange required'
    else
      [[ -f "$state/native-schema-ready" && ! -L "$state/native-schema-ready" &&
         "$(cat "$state/native-schema-ready")" = "$source_sha $cluster_id" &&
         ! -e "$state/postgres-runtime.input" ]] || abort 'selected native schema receipt mismatch'
      # Managed technical custody is a separate prerequisite before root
      # retirement. Do not retire initial authority around a missing receipt.
      (cd "$root"; python3 -B -m scripts.devcontainer.fresh_native_custody_retirement verify-pending "$project" "$cluster_id") ||
        abort 'managed custody pending proof required before selected root retirement'
      verify_app
    fi
    unset bootstrap_root extra
    IFS= read -r bootstrap_root || abort 'protected selected root input unavailable'
    [[ "$bootstrap_root" =~ ^[!-~]{1,1024}$ ]] || abort 'invalid protected selected root input'
    if IFS= read -r extra || [[ -n "${extra:-}" ]]; then
      unset bootstrap_root extra
      abort 'unexpected additional root input'
    fi
    selected_phase_guard
    case "$selected_phase" in
      startup-schema) provision_native_startup_schema; unset bootstrap_root ;;
      root-retirement) retire_native_bootstrap_root ;;
    esac
    selected_phase_guard
    verify_native_ready
    printf '%s\n' 'SELECTED_NATIVE_POST_UNSEAL_STEP=PASS; independent completion qualification required'
    ;;

  bootstrap)
    if [[ "$(cat "$state/install-mode")" = native && ! -f "$state/installed-source" ]]; then
      [[ ( $# -eq 1 || ( $# -eq 2 && "$2" = --installer-stdin ) ) &&
         -f "$state/native-preinit" && "$(cat "$state/prepared-source")" = "$source_sha" ]] || abort 'native pre-init source/cluster argument missing'
      [[ ! -e "$state/native-schema-ready" ]] || abort 'partial native bootstrap; inspect rather than replay'
      if [[ "${2:-}" = --installer-stdin ]]; then
        IFS= read -r -u 7 bootstrap_root || abort 'fresh installer authority unavailable'
        exec 7<&-
      else
        [[ -t 0 && -t 1 ]] || abort 'private bootstrap terminal required'
        IFS= read -r -s -p 'Transient native bootstrap root token: ' bootstrap_root
        printf '\n'
      fi
      [[ -n "$bootstrap_root" ]] || abort 'fresh installer authority unavailable'
      require_clean
      cluster_id="$1"
      [[ "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || abort "invalid native cluster UUID"
      verify_peer_inactive
      verify_native_ready
      verify_storage
      if [[ ! -e "$state/native-schema-ready" ]]; then
        provision_native_startup_schema
      fi
      [[ ! -L "$state/native-schema-ready" && "$(cat "$state/native-schema-ready")" = "$source_sha $cluster_id" &&
         ! -e "$state/postgres-runtime.input" ]] || abort 'native schema receipt or custody mismatch'
      running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' --filter "label=com.docker.compose.project=$project")
      while IFS= read -r service; do
        case "$service" in ''|db|redis|secret-store|workspace) ;; *) abort 'unexpected running service during bootstrap resume' ;; esac
      done <<< "$running"
      admin_state=$("${compose[@]}" exec -T -u vscode workspace python -c '
from run import app
from app.models import User
from app.extensions.db import db
from scripts.wait_for_db import _database_url, _current_migration_heads, _expected_migration_heads, _runtime_database_admitted
from app.kubernetes.tenant.capsule_handoff_start_writer import _require_postgres_ledger_write_once_guards
try:
    with app.app_context():
        url = _database_url()
        if _current_migration_heads(url) != _expected_migration_heads() or not _runtime_database_admitted(url, require_admin=False):
            raise ValueError()
        _require_postgres_ledger_write_once_guards(db.session)
        total = User.query.count()
        if total == 0:
            print("missing")
        elif total == 1 and User.query.filter_by(is_super_admin=True, must_change_password=True, account_is_active=True, auth_source="database").count() == 1:
            print("ready")
        else:
            raise ValueError()
        db.session.rollback()
except Exception:
    raise SystemExit("ABORT: native schema or administrator boundary not qualified") from None
')
      case "$admin_state" in
        missing) "${compose[@]}" exec -u vscode workspace flask --app run:app bootstrap-admin --prompt-password ;;
        ready) echo 'Initial administrator already admitted; no password reset' ;;
        *) abort 'unexpected administrator state' ;;
      esac
      if [[ -e /run/kaori/fresh-owner-exchange || -L /run/kaori/fresh-owner-exchange ]]; then
        printf '%s\n' "$bootstrap_root" |
          (cd "$root"; python3 -B -m scripts.devcontainer.fresh_native_custody_exchange "$project" "$cluster_id") ||
          abort 'selected fresh owner exchange failed; preserve target and initial recovery custody'
      fi
      fresh_managed_custody=false
      fresh_custody_attempt_present() {
        local marker
        for marker in fresh-custody-preparation.json fresh-custody-native-pending.json fresh-custody-provision.json \
          fresh-custody-native-lease.json fresh-custody-publication.pending fresh-custody-publication.verified; do
          [[ ! -e "$state/$marker" && ! -L "$state/$marker" ]] || return 0
        done
        return 1
      }
      if fresh_custody_attempt_present; then
        fresh_managed_custody=true
        (cd "$root"; python3 -B -m scripts.devcontainer.fresh_native_custody_retirement verify-pending "$project" "$cluster_id") ||
          abort 'managed fresh custody pending result unqualified; preserve initial root custody for independent reconciliation'
      fi
      verify_app
      enroll_local_recovery_operator
      prove_local_install_recovery
      retire_native_bootstrap_root
      prove_local_install_recovery
      (set -C; printf '%s %s\n' "$source_sha" "$cluster_id" > "$state/native-local-recovery-verified") ||
        abort 'recovery proof receipt unavailable; preserve target'
      if [[ "$fresh_managed_custody" = true ]] || fresh_custody_attempt_present; then
        (cd "$root"; python3 -B -m scripts.devcontainer.fresh_native_custody_retirement finalize "$project" "$cluster_id") ||
          abort 'fresh custody independent retirement readback incomplete; preserve target'
      fi
      printf "%s\n" "$cluster_id" > "$state/cluster-id"
      printf "%s\n" "$source_sha" > "$state/installed-source"
      cli_evidence 'Database and administrator prepared; complete service startup and first login' 'FRESH_NATIVE_BOOTSTRAP=PASS; resume and complete first login/UAT.'
      exit 0
    fi
    [[ $# -eq 1 && "$(cat "$state/install-mode")" = native &&
       -f "$state/installed-source" && -f "$state/cluster-id" ]] ||
      abort 'completed native bootstrap requires an existing cluster receipt'
    require_clean
    [[ "$(cat "$state/installed-source")" = "$source_sha" ]] || abort 'source differs from installed target'
    cluster_id="$1"
    [[ "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
       "$(cat "$state/cluster-id")" = "$cluster_id" ]] || abort 'cluster identity changed'
    verify_registration
    ;;
  stop)
    [[ $# -eq 0 ]] || abort 'stop takes no additional arguments'
    require_same_source
    confirm 'Confirm web stopped, queues drained, and external writers disconnected'
    stop_writers
    "${compose[@]}" stop redis db
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    [[ -z "$running" ]] ||
      abort 'unexpected running target services; inspect before continuing'
    echo 'TARGET_STOPPED=PASS; containers, volumes and recovery custody preserved.'
    ;;
  start)
    [[ $# -eq 0 ]] || abort 'start takes no additional arguments'
    require_same_source
    verify_recovered_publication_boundary
    verify_peer_inactive
    # Start existing DB/provider/workspace only; never run init or migrations.
    "${compose[@]}" up -d --no-recreate --wait db redis
    verify_local_redis
    verify_storage
    if portable_editor_rebuild_required "$installed_sha" "$source_sha"; then
      [[ -t 0 && -t 1 && -t 2 ]] || abort 'portable dependency rebuild requires private terminal'
      printf 'Installed source: %s\nCandidate source: %s\n' "$installed_sha" "$source_sha"
      if ! portable_editor_ordinary_diff "$installed_sha" "$source_sha"; then
        portable_editor_transition_anchor "$installed_sha" "$source_sha" >/dev/null ||
          abort 'unapproved historical source transition'
        confirm 'Confirm debugger stopped, queues drained and reviewed historical same-schema transition'
      else
        confirm 'Confirm debugger stopped, queues drained and reviewed dependency rebuild'
      fi
      # Build application images first. No infrastructure image is rebuilt.
      "${compose[@]}" editor-build
      require_clean
      [[ "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] ||
        abort 'source changed during dependency image build'
      begin_portable_rebuild
      "${compose[@]}" stop beat
      stop_optional_automation_worker
      "${compose[@]}" stop workspace "${workers[@]:0:${#workers[@]}-1}"
      "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate workspace
      "${compose[@]}" up -d --no-deps --no-recreate secret-store
      "${compose[@]}" exec -T -u vscode workspace python -m pip check
      echo 'PORTABLE_EDITOR_IMAGE_REBUILD=PASS; worker and editor admission pending'
    else
      "${compose[@]}" up -d --no-deps --no-recreate workspace secret-store
    fi
    prepare_frontend
    echo 'EXISTING_STARTED: inspect native seal status; unseal if required, then resume.'
    ;;
  resume)
    [[ $# -eq 0 ]] || abort 'resume takes no additional arguments'
    require_same_source
    verify_recovered_publication_boundary
    verify_peer_inactive
    verify_native_ready
    verify_storage
    verify_local_redis
    verify_app
    verify_registration
    require_native_registration_admission
    prepare_frontend
    if [[ -e /run/kaori/fresh-lifecycle-exchange || -L /run/kaori/fresh-lifecycle-exchange ]]; then
      (cd "$root"; python3 -B -m scripts.devcontainer.fresh_lifecycle_stage_native "$project" "$cluster_id" internal-workers) ||
        abort 'managed fresh worker review refused; preserve target'
      require_same_source
      verify_recovered_publication_boundary
      verify_peer_inactive
      verify_native_ready
      verify_storage
      verify_local_redis
      verify_app
      verify_registration
      require_native_registration_admission
    else
      confirm 'Confirm external configuration, job state, source identity and intended worker activation'
    fi
    # Beat remains stopped until all ten worker replies have been verified.
    "${compose[@]}" stop beat
    queue_workers=("${workers[@]:0:${#workers[@]}-1}")
    if [[ -e "$state/portable-editor-rebuild-pending" || -L "$state/portable-editor-rebuild-pending" ]]; then
      require_portable_rebuild_pending
      if ! portable_editor_ordinary_diff "$installed_sha" "$source_sha"; then
        portable_editor_transition_anchor "$installed_sha" "$source_sha" >/dev/null ||
          abort 'unapproved historical source transition'
        qualify_native_checkpoint_material
        echo 'PORTABLE_HISTORICAL_MATERIAL=PASS; original provider and protected versions verified'
      fi
      start_bundle_automation_worker --no-build --pull never --force-recreate
      "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate "${queue_workers[@]}"
      verify_worker_replies
      "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate beat
    elif [[ -f "$state/worker-recreate-pending" ]]; then
      start_bundle_automation_worker --build --force-recreate
      "${compose[@]}" up -d --no-deps --build --force-recreate "${queue_workers[@]}"
      verify_worker_replies
      "${compose[@]}" up -d --no-deps --build --force-recreate beat
      rm -f -- "$state/worker-recreate-pending"
    elif portable_editor_refresh_required "$installed_sha" "$source_sha"; then
      # Bind-mounted application source changed; restart processes to load
      # it without rebuilding images, running migrations or restarting providers.
      start_bundle_automation_worker --no-build --pull never --force-recreate
      "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate "${queue_workers[@]}"
      verify_worker_replies
      "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate beat
    else
      start_bundle_automation_worker --no-recreate
      "${compose[@]}" up -d --no-deps --no-recreate "${queue_workers[@]}"
      verify_worker_replies
      "${compose[@]}" up -d --no-deps --no-recreate beat
    fi
    cli_evidence 'Workers and scheduler started; verify application access and scheduled execution' 'WORKERS_STARTED: actual UI, queue and provider UAT still required.'
    ;;
  web|editor)
    [[ $# -eq 0 ]] || abort 'web/editor takes no additional arguments'
    require_same_source
    verify_recovered_publication_boundary
    verify_registration
    require_native_registration_admission
    verify_storage
    verify_local_redis
    verify_app
    for worker in "${workers[@]}"; do
      [[ -n "$(docker_local ps -q --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$worker")" ]] ||
        abort "worker $worker is not running; complete resume first"
    done
    prepare_frontend
    verify_workers
    if [[ "$action" = editor ]]; then
      # The exact same admitted workspace is used by VS Code's existing F5
      # launch configuration. Never spawn a competing Flask process or expose
      # Docker authority inside the application container.
      "${compose[@]}" exec -T -u vscode workspace python -c '
import socket
with socket.socket() as listener:
    listener.bind(("0.0.0.0", 5000))
' || abort 'workspace web port is already in use; stop the existing debugger/server first'
      workspace_id=$("${compose[@]}" ps --status running -q workspace)
      [[ "$workspace_id" =~ ^[0-9a-f]{64}$ ]] || abort 'exact running workspace unavailable'
      workspace_name=$(docker_local inspect --format '{{.Name}}' "$workspace_id")
      [[ "$workspace_name" =~ ^/[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || abort 'workspace name unavailable'
      if [[ -n "${KAORI_PORTABLE_PROJECT:-}" ]]; then
        record_portable_editor_source "$installed_sha" "$source_sha"
        if [[ -e "$state/portable-editor-rebuild-pending" || -L "$state/portable-editor-rebuild-pending" ]]; then
          require_portable_rebuild_pending
          rm -- "$state/portable-editor-rebuild-pending"
          echo 'PORTABLE_EDITOR_DEPENDENCY_ADMISSION=PASS'
        fi
      fi
      echo "EDITOR_WORKSPACE=${workspace_name#/}"
      cli_evidence 'Development workspace ready; press F5 and verify application health' 'EDITOR_HANDOFF=PASS; no Flask process launched; F5 and doctor required'
      exit 0
    fi
    cli_evidence 'Starting the local Development server' 'WEB_ADMISSION=PASS; local development server only.'
    # Only doctor can acquire a shared target lock. Convert while still
    # holding the global lock; all other lifecycle actions remain exclusive.
    flock -s 9 || abort 'cannot establish shared web lifecycle lock'
    flock -u 8
    exec 8>&-
    "${compose[@]}" exec -u vscode workspace flask --app run:app run --host=0.0.0.0 --port=5000
    ;;

  config-apply|config-rollback)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 && "$(cat "$state/install-mode")" = native ]] ||
      abort 'configuration transaction requires a completed native target and private terminal'
    require_same_source
    [[ ! -e "$state/worker-recreate-pending" && ! -L "$state/worker-recreate-pending" ]] ||
      abort 'complete pending application upgrade before configuration'
    config=(bash "$root/scripts/devcontainer/configuration.sh")
    # This is the existing exact-profile validator; no arbitrary ENV sourcing.
    profile=$("${config[@]}" validate --project "$project")
    candidate=$(sed -n 's/^Candidate: //p' <<< "$profile")
    baseline=$(sed -n 's/^Enrolled baseline: //p' <<< "$profile")
    valid_config_value() {
      [[ "$1" =~ ^(0|[1-9][0-9]{0,2})$ ]] && (( $1 <= 300 ))
    }
    valid_config_value "$candidate" && valid_config_value "$baseline" ||
      abort 'validated configuration and enrolled baseline required'
    pending="$state/config-pending"
    running_id() {
      local id
      id=$(docker_local ps -q --no-trunc --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$1") || abort 'container discovery failed'
      [[ "$id" =~ ^[0-9a-f]{64}$ ]] || abort "expected one running service: $1"
      printf '%s' "$id"
    }
    infrastructure_ids() {
      local db_id redis_id store_id
      db_id=$(running_id db) || return 1
      redis_id=$(running_id redis) || return 1
      store_id=$(running_id secret-store) || return 1
      printf '%s %s %s' "$db_id" "$redis_id" "$store_id"
    }
    infra=$(infrastructure_ids)
    verify_peer_inactive
    verify_native_ready
    verify_storage
    app_services=(workspace "${workers[@]}")
    task_workers=("${workers[@]:0:10}")
    if [[ "$action" = config-apply ]]; then
      [[ "$candidate" != "$baseline" ]] || abort 'configuration unchanged'
      "${config[@]}" verify-baseline --project "$project"
      verify_app
      verify_registration
      old="$baseline"
      new="$candidate"
      confirm 'Confirm stopped web, approved configuration diff, drained broker and excluded external writers'
      # Write pending receipt before the first service mutation. No secrets.
      temporary=$(mktemp "$state/config-pending.XXXXXXXX")
      printf '%s %s %s %s %s\n' "$source_sha" "$cluster_id" "$old" "$new" "$infra" > "$temporary"
      ln -- "$temporary" "$pending" || abort 'configuration transaction already exists'
      rm -- "$temporary"
      desired="$new"
    else
      [[ -f "$pending" && ! -L "$pending" &&
         "$(stat -c %u "$pending")" = "$(id -u)" && "$(stat -c %a "$pending")" = 600 ]] ||
        abort 'private pending configuration receipt required'
      read -r saved_sha saved_cluster old new db_id redis_id store_id extra < "$pending"
      [[ "$saved_sha" = "$source_sha" && "$saved_cluster" = "$cluster_id" && -z "$extra" &&
         "$infra" = "$db_id $redis_id $store_id" &&
         ( "$baseline" = "$old" || "$baseline" = "$new" ) &&
         ( "$candidate" = "$old" || "$candidate" = "$new" ) ]] &&
        valid_config_value "$old" && valid_config_value "$new" && [[ "$old" != "$new" ]] &&
        cmp -s "$pending" <(printf '%s %s %s %s %s\n' "$source_sha" "$cluster_id" "$old" "$new" "$infra") ||
        abort 'configuration rollback receipt mismatch; preserve target for inspection'
      confirm 'Confirm stopped web, rollback to previous admitted value, drained broker and excluded external writers'
      desired="$old"
    fi
    printf 'CONFIG_TRANSACTION_PENDING: %s -> %s; preserve receipt on failure.\n' "$baseline" "$desired"
    # Reject unexpected services; no cross-project or infrastructure changes.
    running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' --filter "label=com.docker.compose.project=$project")
    while IFS= read -r service; do
      case "$service" in ''|db|redis|secret-store|workspace|beat|automation-worker) continue ;; esac
      [[ " ${task_workers[*]} " = *" $service "* ]] || abort 'unexpected active service during configuration'
    done <<< "$running"
    "${compose[@]}" stop beat
    count=0
    for service in "${task_workers[@]}"; do
      id=$(docker_local ps -q --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=$service")
      if [[ -n "$id" ]]; then
        [[ "$id" =~ ^[0-9a-f]{12,64}$ ]] || abort 'ambiguous worker state'
        count=$((count+1))
      fi
    done
    automation_id=$(bundle_automation_container) || abort 'cannot inspect automation worker'
    expected_workers=10
    if [[ -n "$automation_id" ]]; then
      [[ "$automation_id" =~ ^[a-f0-9]{64}$ ]] || abort 'ambiguous automation worker state'
      expected_workers=11
    fi
    if [[ "$count" = 10 ]]; then
      running_id workspace >/dev/null
      "${compose[@]}" exec -T -u vscode workspace python -c '
import sys
from celery_worker import celery_app
try:
    inspect = celery_app.control.inspect(timeout=5)
    replies = [inspect.active(), inspect.reserved(), inspect.scheduled()]
    assert all(isinstance(r, dict) and len(r) == int(sys.argv[1]) and all(v == [] for v in r.values()) for r in replies)
    assert all(set(r) == set(replies[0]) for r in replies)
except Exception:
    raise SystemExit("ABORT: worker drain not verified; preserve pending configuration") from None
print(f"CONFIG_WORKER_DRAIN=PASS {sys.argv[1]}/{sys.argv[1]}")
' "$expected_workers"
    elif [[ "$count" = 0 && "$expected_workers" = 10 && "$action" = config-rollback ]]; then
      echo 'CONFIG_WORKERS_STOPPED=PASS; operator must confirm broker and external writer exclusion'
    else
      abort 'partial worker availability; inspect before any further configuration recreation'
    fi
    # No automatic queue purge. Ready broker messages are not attested by
    # worker inspect; the explicit operator confirmation covers that boundary.
    stop_optional_automation_worker
    "${compose[@]}" stop "${app_services[@]}"
    if [[ "$action" = config-rollback && "$candidate" != "$desired" ]]; then
      # Candidate was validated against the default non-secret profile.
      # Change only the exact selected assignment; preserve all other lines.
      temporary=$(mktemp "$root/.env.config.XXXXXXXX")
      sed "s/^REPORT_STORAGE_STATUS_CACHE_SECONDS=.*/REPORT_STORAGE_STATUS_CACHE_SECONDS=$desired/" "$root/.env" > "$temporary"
      chmod 0600 "$temporary"
      mv -T -- "$temporary" "$root/.env"
    fi
    profile=$("${config[@]}" validate --project "$project")
    [[ "$(sed -n 's/^Candidate: //p' <<< "$profile")" = "$desired" ]] ||
      abort 'configuration changed during transaction'
    "${compose[@]}" config --quiet
    "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate workspace
    prepare_frontend
    verify_app
    verify_registration
    verify_storage
    start_bundle_automation_worker --no-recreate
    "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate "${task_workers[@]}"
    verify_worker_replies
    "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate beat
    "${config[@]}" verify-candidate --project "$project"
    [[ "$(infrastructure_ids)" = "$infra" ]] || abort 'infrastructure container identity changed'
    verify_registration
    # Commit the new selected value only after the runtime checks pass.
    temporary=$(mktemp "$state/config-baseline.XXXXXXXX")
    printf '%s %s %s\n' "$source_sha" "$cluster_id" "$desired" > "$temporary"
    mv -T -- "$temporary" "$state/config-baseline"
    # Retain the previous and resulting non-secret values for an explicitly
    # reviewed reversal after success. The pending receipt is cleared last.
    temporary=$(mktemp "$state/config-last-transition.XXXXXXXX")
    printf '%s %s %s %s %s\n' "$source_sha" "$cluster_id" "$old" "$new" "$desired" > "$temporary"
    mv -T -- "$temporary" "$state/config-last-transition"
    rm -- "$pending"
    if [[ "$action" = config-apply ]]; then
      echo 'CONFIG_APPLY=PASS; application consumers recreated; database, Redis and Secret Store preserved.'
    else
      echo 'CONFIG_ROLLBACK=PASS; previous selected value restored.'
    fi
    echo 'Foreground web remains stopped. Use start and doctor; verify browser and actual scheduled tasks.'
    ;;

  ssh-credential-recover-local)
    [[ $# -eq 0 ]] || abort 'local SSH recovery takes no additional arguments'
    check_local_ssh_enrollment recovery
    ;;
  ssh-credential-check-local)
    [[ $# -eq 0 ]] || abort 'SSH approval precheck takes no additional arguments'
    check_local_ssh_enrollment
    ;;
  inventory-publisher-workspace-review-decision)
    [[ $# = 1 && "$1" =~ ^sha256:[a-f0-9]{64}$ &&
       "$project" = "${KAORI_PORTABLE_PROJECT:-}" && "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'portable native installer and exact candidate image required'
    candidate="$1"
    require_installed
    require_clean
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" &&
       "$installed_sha" != "$source_sha" ]] || abort 'exact changed application and installer source required'
    git -C "$root" merge-base --is-ancestor "$installed_sha" "$source_sha" ||
      abort 'workspace decision candidate must descend from the installed source'
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native target required'
    recovery="$state/native-local-recovery-verified"
    [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
      printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
      abort 'independent recovery receipt required'
    require_checkpoint_publisher_inactive
    verify_native_ready >&2
    docker_local publisher-workspace-image-check "$candidate" "$source_sha" >&2 ||
      abort 'candidate image is not admitted for the publisher workspace'
    original=$(publisher_workspace_identity) || abort 'exact original workspace required'
    read -r _ original_image _ <<< "$original"
    [[ "$original_image" != "$candidate" ]] || abort 'candidate is already the active workspace image'
    publisher_workspace_review_prerequisites "$original" prepare >/dev/null
    "${compose[@]}" publisher-workspace-plan "$candidate" >/dev/null
    printf '%s %s %s %s %s %s\n' \
      "$project" "$cluster_id" "$installed_sha" "$source_sha" "$original_image" "$candidate"
    ;;

  inventory-publisher-workspace-stage-decision)
    [[ $# = 1 && "$1" =~ ^sha256:[a-f0-9]{64}$ &&
       "$project" = "${KAORI_PORTABLE_PROJECT:-}" && "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'portable native installer and exact candidate image required'
    exec 7<&0 </dev/null
    candidate="$1"
    require_installed
    require_clean
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" &&
       "$installed_sha" != "$source_sha" ]] || abort 'exact changed application and installer source required'
    git -C "$root" merge-base --is-ancestor "$installed_sha" "$source_sha" ||
      abort 'workspace decision candidate must descend from the installed source'
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native target required'
    recovery="$state/native-local-recovery-verified"
    [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
      printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
      abort 'independent recovery receipt required'
    require_checkpoint_publisher_inactive
    verify_native_ready >&2
    docker_local publisher-workspace-image-check "$candidate" "$source_sha" ||
      abort 'candidate image is not admitted for the publisher workspace'
    original=$(publisher_workspace_identity) || abort 'exact original workspace required'
    read -r workspace original_image _ <<< "$original"
    if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
      publisher_successor_original "$original" "$candidate" || abort 'signed predecessor workspace differs'
    fi
    publisher_workspace_review_prerequisites "$original" verify >/dev/null
    if [[ ! -e "$state/publisher-web-switch.verified" && ! -L "$state/publisher-web-switch.verified" ]] &&
       { [[ -e "$state/publisher-editor-return.verified" || -L "$state/publisher-editor-return.verified" ]] ||
         compgen -G "$state/publisher-web-switch.returned-*.verified" >/dev/null; }; then
      # Protect the legacy archived decision before replacing the staging file.
      publisher_returned_predecessor "$original" pin >/dev/null ||
        abort 'returned predecessor decision could not be preserved'
    fi
    decision=$(publisher_switch_decision_path)
    previous_decision=''
    if [[ -e "$decision" || -L "$decision" ]]; then
      [[ -f "$decision" && ! -L "$decision" && "$(stat -c %u:%a:%h "$decision")" = 1000:444:1 &&
         -s "$decision" && "$(stat -c %s "$decision")" -le 4096 ]] ||
        abort 'existing workspace decision is not a protected installer record'
      previous_decision=$(stat -c %d:%i "$decision")
    fi
    (
      temp=$(mktemp "$state/.publisher-workspace-decision.XXXXXXXX")
      trap 'rm -f -- "$temp"' EXIT
      docker_local exec -i -u 1000 "$workspace" python -B -c \
        'from scripts.devcontainer.publisher_workspace_decision import verify_pinned_workspace_decision_cli; verify_pinned_workspace_decision_cli()' \
        --target "$project" --cluster "$cluster_id" --installed-source "$installed_sha" --candidate-source "$source_sha" \
        --original-image "$original_image" --candidate-image "$candidate" <&7 7<&- >"$temp"
      [[ -s "$temp" && "$(stat -c %s "$temp")" -le 4096 &&
         "$(publisher_workspace_identity)" = "$original" && "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] ||
        abort 'workspace or source changed while staging the decision'
      require_clean
      chmod 0444 "$temp"
      if [[ -z "$previous_decision" ]]; then
        ln -T -- "$temp" "$decision" || abort 'workspace decision already exists'
      else
        [[ -f "$decision" && ! -L "$decision" && "$(stat -c %d:%i "$decision")" = "$previous_decision" &&
           "$(stat -c %u:%a:%h "$decision")" = 1000:444:1 ]] ||
          abort 'existing workspace decision changed during replacement'
        mv -T -- "$temp" "$decision"
      fi
    )
    printf '%s\n' 'SIGNED_PUBLISHER_WORKSPACE_DECISION_STAGED=PASS; no switch or enrollment performed.'
    ;;

  inventory-publisher-workspace-return-editor)
    [[ $# = 0 && -t 0 && -t 1 && -t 2 && "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] || abort 'exact portable private editor return required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native &&
       -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'exact native installer source required'
    portable_editor_source_compatible "$installed_sha" "$source_sha" || abort 'reviewed editor source pin required'
    require_editor_return_inactive
    require_checkpoint_publisher_inactive
    verify_native_ready >&2
    verify_storage
    verify_local_redis
    pending="$state/publisher-editor-return.pending"
    verified="$state/publisher-web-switch.verified"
    if [[ -e "$pending" || -L "$pending" ]]; then
      [[ -f "$pending" && ! -L "$pending" && "$(stat -c %u:%a:%h "$pending")" = 1000:600:1 ]] ||
        abort 'invalid editor return receipt'
      read -r digest recorded_return candidate return_editor_image extra < "$pending" || abort 'invalid editor return receipt'
      [[ "$digest" =~ ^[a-f0-9]{64}$ && "$recorded_return" = "$source_sha" &&
         "$candidate" =~ ^sha256:[a-f0-9]{64}$ && "$return_editor_image" =~ ^sha256:[a-f0-9]{64}$ &&
         "$return_editor_image" != "$candidate" && -z "$extra" ]] || abort 'editor return receipt differs'
    else
      read_verified_publisher_runtime_source || abort 'original signed workspace proof required'
      verify_ready_publisher_workspace "$candidate" "$fingerprint" || abort 'original signed workspace must be healthy'
      observed=$(publisher_workspace_identity) || abort 'unique original workspace required'
      "${compose[@]}" editor-build || abort 'reviewed editor image build failed'
      return_editor_image=$(docker_local image inspect --format '{{.Id}}' "$project-workspace:latest") || abort 'exact built editor image unavailable'
      [[ "$return_editor_image" =~ ^sha256:[a-f0-9]{64}$ && "$return_editor_image" != "$candidate" ]] || abort 'editor image identity differs'
      require_clean
      confirm 'Return only the verified Development web to ordinary VS Code editor; preserve signed evidence and volumes; no Publish or Apply'
      require_editor_return_inactive
      [[ "$(publisher_workspace_identity)" = "$observed" && "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] ||
        abort 'workspace or source changed'
      read_verified_publisher_runtime_source || abort 'signed predecessor changed'
      digest=$(sha256sum < "$verified"); digest="${digest%% *}"
      decision_digest="${publisher_workspace_approval#signed-v1:}"
      decision="$state/publisher-workspace-switch-decision.$decision_digest.json"
      [[ -e "$decision" || -L "$decision" ]] || decision="$state/publisher-workspace-switch-decision.json"
      pin_publisher_workspace_decision "$decision" "$decision_digest" || abort 'signed return decision could not be preserved'
      (umask 077; set -o noclobber; printf '%s %s %s %s\n' "$digest" "$source_sha" "$candidate" "$return_editor_image" > "$pending") ||
        abort 'cannot record editor return'
      sync -f "$state"
    fi
    archive="$state/publisher-web-switch.returned-$digest.verified"
    if [[ -e "$verified" || -L "$verified" ]]; then
      [[ -f "$verified" && ! -L "$verified" && "$(stat -c %u:%a:%h "$verified")" = 1000:600:1 &&
         "$(sha256sum < "$verified")" = "$digest  -" && ! -e "$archive" && ! -L "$archive" ]] ||
        abort 'signed predecessor evidence differs; preserve return receipt'
      original_candidate="$candidate"
      read_verified_publisher_runtime_source && [[ "$candidate" = "$original_candidate" ]] ||
        abort 'signed predecessor evidence changed'
      if ! verify_returned_editor_workspace; then
        observed=$(publisher_workspace_identity) || abort 'unknown workspace; preserve return receipt'
        read -r _ original_image _ <<< "$observed"
        [[ "$original_image" = "$candidate" ]] && verify_ready_publisher_workspace "$candidate" "$fingerprint" ||
          abort 'refuse to recreate unknown workspace'
        [[ "$(docker_local image inspect --format '{{.Id}}' "$project-workspace:latest")" = "$return_editor_image" ]] || abort 'built editor image changed'
        "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate workspace ||
          abort 'editor recreation incomplete; preserve pending receipt'
      fi
      verify_returned_editor_workspace || abort 'editor projection unqualified; preserve return receipt'
      verify_app
      require_editor_return_inactive
      [[ "$(sha256sum < "$verified")" = "$digest  -" ]] || abort 'signed receipt changed'
      mv -T -- "$verified" "$archive"
      sync -f "$state"
    else
      [[ -f "$archive" && ! -L "$archive" && "$(stat -c %u:%a:%h "$archive")" = 1000:600:1 &&
         "$(sha256sum < "$archive")" = "$digest  -" ]] || abort 'missing archived signed evidence'
      verify_returned_editor_workspace || abort 'archived return editor unqualified'
      verify_app
    fi
    require_editor_return_inactive
    returned="$state/publisher-editor-return.verified"
    if [[ -e "$returned" || -L "$returned" ]]; then
      [[ -f "$returned" && ! -L "$returned" && "$(stat -c %u:%a:%h "$returned")" = 1000:600:1 ]] ||
        abort 'existing editor return record is not protected'
    fi
    mv -T -- "$pending" "$returned"
    sync -f "$state"
    printf '%s\n' 'EDITOR_WORKSPACE_RETURNED=PASS; open normal VS Code DevContainer; no publication or Apply authorized.'
    ;;

  inventory-publisher-workspace-switch)
    [[ $# = 1 && "$1" =~ ^sha256:[a-f0-9]{64}$ && -t 0 && -t 1 && -t 2 &&
       "$project" = "${KAORI_PORTABLE_PROJECT:-}" && "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'portable native installer and private target confirmation required'
    candidate="$1"
    require_installed
    require_clean
    decision=$(publisher_switch_decision_path)
    if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
      [[ -f "$decision" && ! -L "$decision" ]] || abort 'fresh signed successor decision required'
    fi
    decision_digest=''
    if [[ -e "$decision" || -L "$decision" ]]; then
      [[ "$installed_sha" != "$source_sha" ]] &&
        git -C "$root" merge-base --is-ancestor "$installed_sha" "$source_sha" ||
        abort 'signed workspace switch requires a changed descendant of the installed source'
    else
      require_publisher_stage_source
    fi
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'publisher workspace requires exact application and installer source'
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native target required'
    recovery="$state/native-local-recovery-verified"
    [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
      printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
      abort 'independent recovery receipt required'
    require_checkpoint_publisher_inactive
    verify_native_ready >&2
    # A signed source transition may preserve one already-completed enrollment.
    # Never allow the unsigned legacy path or an incomplete enrollment to do so.
    if [[ -e "$state/local-inventory-enrollment-admission.json" || -L "$state/local-inventory-enrollment-admission.json" ||
          -e "$state/local-inventory-enrollment-staged" || -L "$state/local-inventory-enrollment-staged" ||
          -e "$state/local-inventory-enrollment.pending" || -L "$state/local-inventory-enrollment.pending" ]]; then
      [[ -f "$decision" && ! -L "$decision" && ! -e "$state/local-inventory-enrollment.pending" &&
         ! -L "$state/local-inventory-enrollment.pending" ]] || abort 'preserve existing publisher enrollment state'
    fi
    docker_local publisher-workspace-image-check "$candidate" "$source_sha" ||
      abort 'candidate image is not admitted for the publisher workspace'
    before=$(publisher_workspace_identity) || abort 'cannot verify the original running workspace'
    fingerprint=$(publisher_workspace_review_prerequisites "$before" verify)
    "${compose[@]}" publisher-workspace-plan "$candidate" >/dev/null
    if [[ -e "$decision" || -L "$decision" ]]; then
      decision_digest=$(verify_staged_publisher_workspace_decision "$decision" "$before") ||
        abort 'no usable signed decision for the current workspace; no switch attempted'
    fi
    confirm 'Switch only the local web workspace to the admitted image; preserve existing volumes'
    publisher_original_workspace_intact "$before" || abort 'original workspace changed or HTTPS is unavailable'
    [[ "$(publisher_workspace_review_prerequisites "$before" verify)" = "$fingerprint" ]] ||
      abort 'protected review material changed during confirmation'
    pending="$state/publisher-web-switch.pending"
    [[ "$fingerprint" =~ ^[a-f0-9]{64}$ ]] || abort 'cannot bind publisher HTTPS certificate'
    authority=''
    if [[ -n "$decision_digest" || -e "$decision" || -L "$decision" ]]; then
      fresh_decision_digest=$(verify_staged_publisher_workspace_decision "$decision" "$before") ||
        abort 'workspace authorization changed or expired during confirmation'
      [[ "$fresh_decision_digest" = "$decision_digest" ]] || abort 'workspace decision changed during confirmation'
      pin_publisher_workspace_decision "$decision" "$decision_digest" ||
        abort 'signed decision could not be preserved'
      authority=" signed-v1:$decision_digest"
      if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
        publisher_successor_original "$before" "$candidate" &&
          publisher_successor_archive "$decision_digest" "$decision" ||
          abort 'signed predecessor could not be preserved; no switch attempted'
      fi
    else
      require_publisher_stage_source
      [[ "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] || abort 'checkout changed during confirmation'
    fi
    (umask 077; set -o noclobber; printf '%s %s %s %s %s%s\n' \
      "$installed_sha" "$source_sha" "$cluster_id" "$candidate" "$fingerprint" "$authority" > "$pending") ||
      abort 'could not record exclusive workspace switch'
    if ! "${compose[@]}" publisher-workspace-switch "$candidate" "$source_sha"; then
      if publisher_original_workspace_intact "$before"; then
        rm -- "$pending"
        abort 'workspace switch stopped before recreation; original HTTPS verified and pending cleared'
      fi
      abort 'workspace switch incomplete; retain pending receipt and inspect'
    fi
    verify_ready_publisher_workspace "$candidate" "$fingerprint" ||
      abort 'HTTPS workspace failed verification; retain pending receipt and inspect'
    finalize_publisher_workspace_receipt ||
      abort 'workspace ready but verification receipt could not be recorded'
    printf '%s\n' 'Publisher workspace HTTPS verified; no enrollment or publication performed.'
    ;;

  inventory-publisher-workspace-reconcile)
    [[ $# = 0 && -t 0 && -t 1 && -t 2 && "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'portable native installer and private terminal required'
    require_installed
    require_clean
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'publisher workspace requires exact application and installer source'
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native target required'
    recovery="$state/native-local-recovery-verified"
    [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
      printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
      abort 'independent recovery receipt required'
    require_checkpoint_publisher_inactive
    verify_native_ready >&2
    pending="$state/publisher-web-switch.pending"
    verified="$state/publisher-web-switch.verified"
    [[ -f "$pending" && ! -L "$pending" && "$(stat -c %u:%a "$pending")" = 1000:600 &&
       "$(stat -c %s "$pending")" -le 512 ]] || abort 'protected workspace switch receipt required'
    links=$(stat -c %h "$pending")
    if [[ -e "$verified" || -L "$verified" ]]; then
      { [[ "$links" = 2 && -f "$verified" && ! -L "$verified" && "$pending" -ef "$verified" ]] ||
        { [[ "$links" = 1 ]] && publisher_successor_pending "$pending" "$verified"; }; } ||
        abort 'conflicting workspace switch receipts'
    else
      [[ "$links" = 1 ]] || abort 'unexpected workspace switch receipt links'
    fi
    read_publisher_workspace_receipt "$pending" ||
      abort 'workspace switch receipt does not match the admitted target'
    if [[ -z "$publisher_workspace_approval" ]]; then require_publisher_stage_source; fi
    docker_local publisher-workspace-image-check "$candidate" "$source_sha" ||
      abort 'candidate image is not admitted for the publisher workspace'
    publisher_reconcile_workspace "$candidate" "$fingerprint" ||
      abort 'publisher workspace not reconciled; retain pending receipt and preserve target'
    printf '%s\n' 'Publisher workspace HTTPS reconciled; no enrollment or publication performed.'
    ;;

  inventory-publisher-workspace-resume)
    [[ $# = 0 && -t 0 && -t 1 && -t 2 && "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'portable native installer and private terminal required'
    require_installed
    require_clean
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'publisher workspace requires exact application and installer source'
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native target required'
    candidate='' fingerprint=''
    if read_verified_publisher_workspace_receipt && [[ -z "$publisher_workspace_approval" ]]; then
      require_publisher_stage_source
      docker_local publisher-workspace-image-check "$candidate" "$source_sha" ||
        abort 'candidate image is not admitted for the publisher workspace'
    else
      read_verified_publisher_runtime_source ||
        abort 'verified publisher workspace receipt does not match this installation'
    fi
    verify_native_ready >&2
    publisher_resume_recorded_workspace "$candidate" "$fingerprint" ||
      abort 'verified workspace did not resume; preserve its existing container and receipts'
    printf '%s\n' 'Publisher workspace HTTPS ready; existing container retained, no enrollment or publication.'
    ;;

  inventory-publisher-workspace-repair-review)
    [[ $# = 0 && -t 0 && -t 1 && -t 2 && "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'portable native installer and private terminal required'
    require_installed
    require_clean
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" &&
       "$(cat "$state/install-mode")" = native ]] || abort 'exact native installer source required'
    read_verified_publisher_runtime_source || abort 'exact signed and verified workspace required'
    require_checkpoint_publisher_inactive
    verify_native_ready >&2
    enrollment_image=''
    if [[ -e "$state/local-inventory-enrollment-admission.json" || -L "$state/local-inventory-enrollment-admission.json" ||
          -e "$state/local-inventory-enrollment-staged" || -L "$state/local-inventory-enrollment-staged" ]]; then
      enrollment_image=$(completed_publisher_enrollment_image) || abort 'completed original enrollment required'
      [[ ! -e "$state/local-inventory-enrollment.pending" && ! -L "$state/local-inventory-enrollment.pending" ]] ||
        abort 'preserve existing publisher enrollment state'
    elif [[ -e "$state/local-inventory-enrollment.pending" || -L "$state/local-inventory-enrollment.pending" ]]; then
      abort 'preserve pending publisher enrollment'
    fi
    verify_ready_publisher_workspace "$candidate" "$fingerprint" ||
      abort 'existing verified web workspace is not healthy'
    observed=$(publisher_workspace_identity) || abort 'unique running web workspace required'
    read -r workspace _ <<< "$observed"
    profile=$(docker_local exec -u 1000 "$workspace" python -B -c \
      'import os; print("enabled" if os.getenv("KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW") == "1" else "disabled")') ||
      abort 'cannot read the local review setting from the recorded workspace'
    [[ "$profile" = enabled || "$profile" = disabled ]] || abort 'unexpected local review setting response'
    budget=not-required
    if [[ -n "$enrollment_image" ]]; then
      docker_local publisher-web-budget-prepare "$candidate" "$enrollment_image" "$installed_sha" \
        "$publisher_verified_runtime_source" "$cluster_id" "$fingerprint" || abort 'existing web budget projection unavailable'
      budget=$(docker_local exec -u 1000 "$workspace" python -B -c \
        'import os; print("enabled" if os.getenv("AUTH_LOGIN_BUDGET_MATERIAL_FILE") == "/run/kaori/startup/login-budget-overlap.json" else "missing")')
    fi
    if [[ "$profile" = enabled && "$budget" != missing ]]; then
      printf '%s\n' 'Local inventory review is already enabled; no recreation performed.'
      exit 0
    fi
    "${compose[@]}" publisher-workspace-plan "$candidate" >/dev/null
    confirm 'Restore existing local review and protected login budget by restarting only the signed web image; no worker or enrollment'
    [[ "$(publisher_workspace_identity)" = "$observed" ]] || abort 'web workspace changed during confirmation'
    [[ "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] || abort 'installer checkout changed during confirmation'
    require_clean
    read_verified_publisher_runtime_source || abort 'admitted workspace evidence changed'
    # Same image, immutable mounts, target and certificate as the verified switch.
    "${compose[@]}" publisher-workspace-switch "$candidate" "$publisher_verified_runtime_source" ||
      abort 'local review configuration not applied; preserve existing workspace receipt'
    verify_ready_publisher_workspace "$candidate" "$fingerprint" ||
      abort 'web HTTPS not yet verified; preserve existing workspace receipt'
    observed=$(publisher_workspace_identity) || abort 'unique running web workspace required'
    read -r workspace _ <<< "$observed"
    docker_local exec -u 1000 "$workspace" python -B -c '
import os
assert os.getenv("APP_ENV") == "development"
assert os.getenv("KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW") == "1"
assert os.getenv("KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW") == "0"
' || abort 'local review configuration did not match the fixed scope'
    if [[ -n "$enrollment_image" ]]; then
      docker_local exec -u 1000 "$workspace" python -B -c '
import os
from pathlib import Path
from app.security.protected_startup_material import read_protected_material, parse_version
path="/run/kaori/startup/login-budget-overlap.json"
assert os.getenv("AUTH_LOGIN_BUDGET_MATERIAL_FILE")==path
assert os.statvfs(path).f_flag & os.ST_RDONLY
value=read_protected_material(path,version=parse_version(os.environ["REDIS_OPENBAO_VERSION"]))
assert value["schema"]=="kaori.login_budget.overlap.v1"
assert len(bytes.fromhex(value["budget_key"]))==32
print("WEB_LOGIN_BUDGET_READBACK=PASS")
' || abort 'signed web login budget readback failed'
    fi
    printf '%s\n' 'Local inventory review enabled; original image retained, no enrollment or publication.'
    ;;

  combined-source-stage)
    [[ $# = 0 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && -t 0 && -t 1 && -t 2 ]] ||
      abort 'bound combined source private operator required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.portable_combined_source_setup "$project"
    ;;
  worker-attachment-stage)
    [[ $# = 0 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && -t 0 && -t 1 && -t 2 ]] ||
      abort 'bound worker attachment private operator required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.portable_worker_attachment_setup "$project"
    ;;
  worker-combined-partial-preflight)
    [[ $# = 2 && "$1" =~ ^[1-9][0-9]{0,8}$ && "$2" =~ ^[a-f0-9]{64}$ && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && ! -t 0 ]] ||
      abort 'bound combined partial request required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.worker_combined_technical_native_controller "$project" "$1" "$2"
    ;;
  worker-producer-qualify|worker-measurement-qualify|worker-measurement-deliver|worker-runtime-evidence-deliver|worker-remote-preflight)
    [[ $# = 1 && "$1" =~ ^[1-9][0-9]{0,8}$ && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && ! -t 0 ]] ||
      abort 'bound worker producer public bundle input required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    if [[ "$action" = worker-remote-preflight ]]; then
      python3 -m scripts.devcontainer.result_live_launcher "$project" "$1"
    elif [[ "$action" = worker-runtime-evidence-deliver ]]; then
      python3 -m scripts.devcontainer.worker_evidence_launcher "$project" "$1" decisions
    elif [[ "$action" = worker-measurement-deliver ]]; then
      python3 -m scripts.devcontainer.worker_evidence_launcher "$project" "$1" delivery
    elif [[ "$action" = worker-measurement-qualify ]]; then
      python3 -m scripts.devcontainer.worker_evidence_launcher "$project" "$1" measurement
    else
      python3 -m scripts.devcontainer.worker_evidence_launcher "$project" "$1"
    fi
    ;;
  worker-ledger-observe)
    [[ $# = 1 && "$1" =~ ^[1-9][0-9]{0,8}$ && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && ! -t 0 ]] ||
      abort 'bound worker ledger noninteractive operator required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.worker_authority_ledger_launcher "$project" "$1"
    ;;
  ssh-material-broker-prepare|ssh-material-broker-reconcile|ssh-material-broker-resume)
    [[ $# = 1 && "$1" =~ ^[1-9][0-9]{0,8}$ && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && -t 0 && -t 1 && -t 2 ]] ||
      abort 'bound material broker private operator required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    if [[ "$action" = ssh-material-broker-resume ]]; then
      python3 -B -m scripts.devcontainer.portable_ssh_material_broker "$project" "$1" --resume
    elif [[ "$action" = ssh-material-broker-reconcile ]]; then
      python3 -m scripts.devcontainer.portable_ssh_material_broker "$project" "$1" --reconcile
    else
      python3 -m scripts.devcontainer.portable_ssh_material_broker "$project" "$1"
    fi
    ;;
  worker-principal-prepare)
    [[ $# = 1 && "$1" =~ ^[1-9][0-9]{0,8}$ && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && -t 0 && -t 1 && -t 2 ]] ||
      abort 'bound worker principal private operator required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.portable_worker_principal_setup "$project" "$1"
    ;;
  worker-custody-prepare)
    [[ $# = 0 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && -t 0 && -t 1 && -t 2 ]] ||
      abort 'bound worker custody private operator required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.portable_worker_custody_setup "$project"
    ;;

  runtime-authority-observe)
    [[ $# = 0 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && ! -t 0 ]] || abort 'bound runtime authority readback required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.portable_runtime_authority_install "$project"
    ;;

  runtime-authority-prepare)
    [[ $# = 0 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && -t 0 && -t 1 && -t 2 ]] ||
      abort 'bound worker custody private operator required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.portable_worker_custody_setup "$project" runtime
    ;;
  technical-witness-prepare)
    [[ $# = 0 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && -t 0 && -t 1 && -t 2 ]] ||
      abort 'bound technical witness private deployment operator required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native Development installation required'
    python3 -m scripts.devcontainer.portable_worker_custody_setup "$project" technical
    ;;
  worker-refresh)
    [[ $# = 0 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" ]] || abort 'bound worker refresh required'
    require_installed
    require_clean
    if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
      read_verified_publisher_runtime_source || abort 'worker refresh requires the unchanged signed workspace'
    fi
    python3 -m scripts.devcontainer.portable_worker_refresh "$project"
    ;;
  inventory-publisher-authentication-overlap-observe)
    [[ "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] || abort 'exact portable publisher target required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native &&
       -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'Authentication observation requires exact native installer source'
    read_verified_publisher_runtime_source || abort 'signed immutable web workspace required'
    verify_native_ready >&2
    verify_peer_inactive
    [[ $# = 2 && ! -t 0 && "$1" =~ ^[a-f0-9]{64}$ && "$2" =~ ^[a-f0-9]{64}$ ]] ||
      abort 'supply request and Authentication TLS fingerprints with protected input on stdin'
    docker_local publisher-authentication-overlap-observe "$candidate" "$fingerprint" "$1" "$2" \
      "$installed_sha" "$cluster_id"
    ;;

  inventory-publisher-failed-launch-reconcile)
    [[ $# = 1 && "$1" =~ ^sha256:[a-f0-9]{64}$ && "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ && -t 0 && -t 1 && -t 2 ]] ||
      abort 'exact private failed launch reconciliation required'
    tool_image="$1"
    require_installed
    require_clean
    if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
      # Recovery only: preserve the already signed predecessor and use exact
      # descendant tooling for the read-only history probe, never to start web.
      [[ "$(cat "$state/install-mode")" = native &&
         ! -e "$state/local-pending-publication-dispatch.verified" &&
         ! -L "$state/local-pending-publication-dispatch.verified" ]] || abort 'exact failed canonical attempt required'
      read -r _ recorded _ < "$state/publisher-web-switch.verified" || abort 'signed predecessor unavailable'
      [[ "$recorded" =~ ^[a-f0-9]{40}$ ]] && git -C "$root" merge-base --is-ancestor "$recorded" "$source_sha" ||
        abort 'canonical recovery tooling must descend from signed predecessor'
      read_verified_publisher_workspace_receipt "$recorded" && [[ -n "$publisher_workspace_approval" ]] ||
        abort 'exact signed predecessor receipt required'
      docker_local publisher-workspace-image-check "$tool_image" "$source_sha" || abort 'exact recovery tooling required'
      verify_native_ready >&2
      verify_peer_inactive
      # The canonical recovery adapter must independently prove a completed
      # publication + parser before stopping the one exact running writer.
      # Expired or ambiguous history still requires stopped services.
      verify_ready_publisher_workspace "$candidate" "$fingerprint" || abort 'same signed predecessor must be healthy'
      enrollment_image=$(completed_publisher_enrollment_image) || abort 'completed original enrollment unavailable'
      docker_local publisher-canonical-enrollment-check "$candidate" "$enrollment_image" "$installed_sha" \
        "$recorded" "$cluster_id" || abort 'existing completed enrollment not qualified'
      observed=$(publisher_workspace_identity) || abort 'unique signed immutable workspace required'
      confirm 'Reconcile only expired or completed canonical inventory with exact descendant tooling; retain signed workspace, readback and attempt evidence; no Publish or Apply'
      [[ "$(publisher_workspace_identity)" = "$observed" && "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] ||
        abort 'workspace or source changed during confirmation'
      require_clean
      read_verified_publisher_workspace_receipt "$recorded" && [[ -n "$publisher_workspace_approval" ]] ||
        abort 'signed predecessor evidence changed during confirmation'
      "${compose[@]}" publisher-canonical-recovery "$enrollment_image" "$installed_sha" "$cluster_id" \
        "$candidate" "$recorded" "$fingerprint" "$tool_image" "$source_sha"
      exit $?
    fi
    require_publisher_stage_source
    [[ "$(cat "$state/install-mode")" = native && ! -e "$state/publisher-web-switch.verified" &&
       ! -L "$state/publisher-web-switch.verified" &&
       -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'failed launch recovery requires original Development editor'
    recovery="$state/native-local-recovery-verified"
    [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
      printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
      abort 'current independent native recovery proof required'
    verify_native_ready >&2
    verify_peer_inactive
    require_checkpoint_publisher_inactive
    observed=$(publisher_workspace_identity) || abort 'unique Development workspace required'
    read -r workspace candidate _ <<< "$observed"
    docker_local publisher-workspace-image-check "$candidate" "$installed_sha" ||
      abort 'exact installed image required'
    publisher_original_workspace_intact "$observed" || abort 'existing Development HTTPS workspace must be healthy'
    docker_local publisher-workspace-image-check "$tool_image" "$source_sha" ||
      abort 'exact reviewed reconciliation tooling required'
    phrase="ARCHIVE $project"
    read -r -p "Preserve expired failed checker evidence and remove only four exact stopped attempt containers; no volume or Publish. Type $phrase: " reply
    [[ "$reply" = "$phrase" ]] || abort 'failed launch reconciliation confirmation refused'
    require_clean
    docker_local publisher-failed-launch-reconcile "$tool_image" "$candidate" "$installed_sha" "$source_sha" "$cluster_id"
    ;;

  inventory-publisher-activation-plan|inventory-publisher-activate)
    [[ ( $# = 0 || ( $# = 1 && "$action" = inventory-publisher-activate && "$1" =~ ^sha256:[a-f0-9]{64}$ ) ) && "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] || abort 'exact portable publisher target required'
    mode=plan
    exclusive_tool_image="${1:-}"
    if [[ "$action" = inventory-publisher-activate ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || abort 'private publisher activation terminal required'
      mode=apply
    fi
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native &&
       -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'publisher activation requires exact native installer source'
    if [[ ! -e "$state/publisher-web-switch.verified" && ! -L "$state/publisher-web-switch.verified" ]]; then
      # The protected DEV services are separate from the mutable web. They
      # require real pending material and independently measured Auth evidence;
      # no editor-supplied proof or implicit immutable workspace switch.
      require_publisher_stage_source
      recovery="$state/native-local-recovery-verified"
      [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
        printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
        abort 'current independent native recovery proof required'
      verify_native_ready >&2
      verify_peer_inactive
      require_checkpoint_publisher_inactive
      observed=$(publisher_workspace_identity) || abort 'unique Development workspace required'
      read -r workspace candidate _ <<< "$observed"
      docker_local publisher-workspace-image-check "$candidate" "$installed_sha" ||
        abort 'exact installed image required for pending publisher'
      publisher_original_workspace_intact "$observed" || abort 'existing Development HTTPS workspace must be healthy'
      if [[ -n "$exclusive_tool_image" ]]; then
        docker_local publisher-workspace-image-check "$exclusive_tool_image" "$source_sha" ||
          abort 'exact reviewed exclusive tooling image required'
        confirm 'Pause the same Development editor for one bounded independent checker window; resume after checker shutdown; no Publish or Apply'
        [[ "$(publisher_workspace_identity)" = "$observed" &&
           "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] || abort 'workspace or source changed during confirmation'
        require_clean
        "${compose[@]}" publisher-exclusive-review "$candidate" "$installed_sha" "$cluster_id" "$exclusive_tool_image" "$source_sha"
        exit $?
      fi
      projected=$("${compose[@]}" publisher-pending-activation plan "$candidate" "$installed_sha" "$cluster_id") ||
        abort 'protected pending publisher projection failed'
      [[ "$projected" = 'PENDING_DEV_PUBLICATION_PROJECTION_VERIFIED=PASS' ]] ||
        abort 'pending projection did not verify'
      if [[ "$mode" = apply ]]; then
        confirm 'Start only independently qualified pending publication services; no workspace switch, Publish or Apply'
        [[ "$(publisher_workspace_identity)" = "$observed" &&
           "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] || abort 'workspace or source changed during confirmation'
        require_clean
        "${compose[@]}" publisher-pending-activation apply "$candidate" "$installed_sha" "$cluster_id"
      else
        printf '%s\n' 'PENDING_DEV_PUBLICATION_PROJECTION_VERIFIED=PASS'
      fi
      exit 0
    fi
    read_verified_publisher_runtime_source || abort 'publisher activation requires a signed and verified web workspace'
    verify_native_ready >&2
    if [[ -n "$exclusive_tool_image" ]]; then
      [[ "$mode" = apply && "$exclusive_tool_image" = "$candidate" ]] || abort 'exact signed canonical candidate required'
      verify_peer_inactive
      require_checkpoint_publisher_inactive
      verify_ready_publisher_workspace "$candidate" "$fingerprint" || abort 'signed immutable web is unavailable'
      enrollment_image=$(completed_publisher_enrollment_image) || abort 'completed original enrollment unavailable'
      docker_local publisher-canonical-enrollment-check "$candidate" "$enrollment_image" "$installed_sha" \
        "$publisher_verified_runtime_source" "$cluster_id" || abort 'existing completed enrollment not qualified'
      observed=$(publisher_workspace_identity) || abort 'unique signed immutable workspace required'
      if [[ -e "$state/local-pending-publication-activation.pending" || -L "$state/local-pending-publication-activation.pending" ]]; then
        confirm 'Recover only the expired undecided canonical review, preserving its receipt and restoring the same signed workspace; no Publish or Apply'
      else
        confirm 'Open one bounded independent review in the signed KAORI workspace; restore normal KAORI after checker shutdown; no Publish or Apply'
      fi
      [[ "$(publisher_workspace_identity)" = "$observed" && "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] ||
        abort 'workspace or source changed during confirmation'
      require_clean
      read_verified_publisher_runtime_source || abort 'signed workspace evidence changed during confirmation'
      "${compose[@]}" publisher-canonical-review "$enrollment_image" "$installed_sha" "$cluster_id" \
        "$candidate" "$publisher_verified_runtime_source" "$fingerprint"
      exit $?
    fi
    activation_receipt="$state/local-inventory-activation.verified"
    if [[ ! -e "$activation_receipt" && ! -L "$activation_receipt" ]]; then
      require_checkpoint_publisher_inactive
    fi
    verify_ready_publisher_workspace "$candidate" "$fingerprint" ||
      abort 'existing verified workspace image and HTTPS must be healthy'
    observed=$(publisher_workspace_identity) || abort 'unique running web workspace required'
    projected=$("${compose[@]}" publisher-activation plan "$candidate" "$publisher_verified_runtime_source" \
      "$installed_sha" "$cluster_id" "$fingerprint") || abort 'publisher activation projection failed'
    [[ "$projected" = 'PUBLISHER_ACTIVATION_PROJECTION_VERIFIED=PASS' ]] ||
      abort 'publisher activation transport did not verify the full projection'
    if [[ "$mode" = plan ]]; then
      printf '%s\n' 'LOCAL_INVENTORY_ACTIVATION_PLAN=PASS; no writer or workspace changes.'
      exit 0
    fi
    if [[ -e "$activation_receipt" || -L "$activation_receipt" ]]; then
      confirm 'Refresh only the existing web for offline parser review; preserve publisher, no Publish or Apply'
    else
      confirm 'Start the enrolled local inventory publisher and restart only web to attach its socket; no Publish or Apply'
    fi
    [[ "$(publisher_workspace_identity)" = "$observed" &&
       "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] || abort 'workspace or source changed during confirmation'
    require_clean
    read_verified_publisher_runtime_source || abort 'verified workspace changed during confirmation'
    "${compose[@]}" publisher-activation apply "$candidate" "$publisher_verified_runtime_source" \
      "$installed_sha" "$cluster_id" "$fingerprint"
    ;;

  inventory-publisher-setup-stage)
    [[ $# = 1 && "$1" =~ ^sha256:[a-f0-9]{64}$ && "$project" = "${KAORI_PORTABLE_PROJECT:-}" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] || abort 'exact protected setup installer required'
    exec 7<&0 </dev/null
    setup_image="$1"
    require_publisher_stage_source
    [[ "$(cat "$state/install-mode")" = native && -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'exact native installer source required'
    recovery="$state/native-local-recovery-verified"
    [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
      printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
      abort 'current independent native recovery proof required'
    admission="$state/local-inventory-enrollment-admission.json"
    for marker in "$admission" "$state/local-inventory-enrollment-staged" "$state/local-inventory-enrollment.pending" "$state/local-inventory-setup-intake.verified"; do
      [[ ! -e "$marker" && ! -L "$marker" ]] || abort 'preserve existing publisher intake or pending operation'
    done
    verify_native_ready >&2
    verify_peer_inactive
    require_checkpoint_publisher_inactive
    observed=$(publisher_workspace_identity) || abort 'unique existing workspace required'
    read -r workspace image_id _ <<< "$observed"
    docker_local publisher-workspace-image-check "$image_id" "$installed_sha" ||
      abort 'exact installed workspace image required'
    docker_local publisher-workspace-image-check "$setup_image" "$source_sha" ||
      abort 'exact reviewed setup tooling image required'
    (
      temp=$(mktemp "$state/.publisher-setup-intake.XXXXXXXX")
      stamp=$(mktemp "$state/.publisher-setup-stamp.XXXXXXXX")
      setup_stamp=$(mktemp "$state/.publisher-setup-authority.XXXXXXXX")
      trap 'rm -f -- "$temp" "$stamp" "$setup_stamp"' EXIT
      docker_local publisher-setup-intake "$setup_image" "$image_id" "$installed_sha" "$source_sha" "$cluster_id" <&7 7<&- > "$temp"
      [[ -s "$temp" && "$(stat -c %s "$temp")" -le 32768 &&
         "$(publisher_workspace_identity)" = "$observed" && "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] ||
        abort 'pending setup intake or target identity changed'
      require_clean
      binding=$(sha256sum -- "$temp")
      printf '%s %s %s %s %s\n' "$installed_sha" "$source_sha" "$cluster_id" "$image_id" "${binding%% *}" > "$stamp"
      cp -- "$stamp" "$setup_stamp"
      chmod 0444 "$temp" "$stamp" "$setup_stamp"
      # Record the independent setup provenance first. A partial transaction
      # must not fall through to the legacy mutable-workspace recovery path.
      ln -T -- "$setup_stamp" "$state/local-inventory-setup-intake.verified" || abort 'setup provenance already exists'
      sync -f "$state"
      ln -T -- "$temp" "$admission" || abort 'publisher setup intake already exists'
      ln -T -- "$stamp" "$state/local-inventory-enrollment-staged" || abort 'preserve incomplete setup intake'
    )
    printf '%s\n' 'LOCAL_INVENTORY_PUBLISHER_SETUP_INTAKE_STAGED=PASS; no checker decision, enrollment, or publication.'
    ;;

  inventory-publisher-stage)
    [[ $# -eq 0 && "$project" = "${KAORI_PORTABLE_PROJECT:-}" && "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'portable native installer required for publisher staging'
    exec 7<&0 </dev/null
    require_publisher_enrollment_source
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'publisher staging requires exact application and installer source'
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'native publisher staging requires a native target'
    recovery="$state/native-local-recovery-verified"
    [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
      printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
      abort 'independent recovery receipt required'
    admission="$state/local-inventory-enrollment-admission.json"
    for marker in "$admission" "$state/local-inventory-enrollment-staged" "$state/local-inventory-enrollment.pending" "$state/local-inventory-setup-intake.verified"; do
      [[ ! -e "$marker" && ! -L "$marker" ]] || abort 'preserve existing publisher intake or pending operation'
    done
    verify_native_ready >&2
    workspace=$(docker_local ps --no-trunc -q --filter "label=com.docker.compose.project=$project" \
      --filter 'label=com.docker.compose.service=workspace')
    [[ "$workspace" =~ ^[a-f0-9]{64}$ ]] || abort 'unique running workspace required'
    workspace_image=$(docker_local inspect --type container --format '{{.Image}}' "$workspace")
    [[ "$workspace_image" =~ ^sha256:[a-f0-9]{64}$ &&
       ( -z "$publisher_admitted_workspace_image" || "$workspace_image" = "$publisher_admitted_workspace_image" ) ]] ||
      abort 'exact admitted workspace image required'
    (
      temp=$(mktemp "$state/.publisher-intake.XXXXXXXX")
      stamp=$(mktemp "$state/.publisher-stage-receipt.XXXXXXXX")
      trap 'rm -f -- "$temp" "$stamp"' EXIT
      "${compose[@]}" exec -T -u vscode -e APP_ENV=development -e FLASK_SKIP_DOTENV=1 workspace \
        python -m scripts.devcontainer.inventory_enrollment_intake --target "$project" \
        --source "$installed_sha" --image "$workspace_image" --cluster "$cluster_id" <&7 7<&- > "$temp"
      [[ -s "$temp" && "$(stat -c %s "$temp")" -le 32768 ]] || abort 'verified publisher intake unavailable'
      binding=$(sha256sum -- "$temp")
      printf '%s %s %s %s %s
' "$installed_sha" "$source_sha" "$cluster_id" "$workspace_image" "${binding%% *}" > "$stamp"
      chmod 0444 "$temp" "$stamp"
      ln -T -- "$temp" "$admission" || abort 'publisher intake already exists'
      ln -T -- "$stamp" "$state/local-inventory-enrollment-staged" ||
        abort 'publisher staging receipt not recorded; preserve intake'
    )
    printf '%s\n' 'LOCAL_INVENTORY_PUBLISHER_INTAKE_STAGED=PASS; no enrollment or publication performed.'
    ;;
  inventory-publisher-requalify-recovery)
    [[ $# = 0 && "$project" = "${KAORI_PORTABLE_PROJECT:-}" && "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'exact portable native installer required'
    verify_recovery_terminal() {
      [[ -t 0 && -t 1 && -t 2 && "$(id -u)" = 1000 ]] || abort 'private custodian terminal required'
    }
    requalify_local_install_recovery
    ;;

  inventory-publisher-recovery)
    [[ $# -eq 0 ]] || abort 'inventory publisher recovery takes no additional arguments'
    enroll_local_inventory_writer_with_recovery
    ;;
  managed-issuer-runtime)
    [[ $# = 1 && "$1" =~ ^sha256:[a-f0-9]{64}$ && "${KAORI_PORTABLE_PROJECT:-}" = "$project" ]] ||
      abort 'exact managed issuer source image required'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native && -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'exact native installer source required'
    git -C "$root" merge-base --is-ancestor "$installed_sha" "$source_sha" ||
      abort 'reviewed issuer installer must descend from installed source'
    [[ "$(docker_local image inspect --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}' "$1")" = "$1 $source_sha" ]] ||
      abort 'exact reviewed managed issuer source image required'
    verify_native_ready
    [[ -f "$state/managed-issuer-upgrade-verified.json" && ! -L "$state/managed-issuer-upgrade-verified.json" ]] ||
      abort 'independent managed issuer identity readback is missing'
    python3 -I -B "$root/scripts/devcontainer/managed_issuer_upgrade_receipt.py" verify "$state" "$project" "$source_sha" "$cluster_id"
    "${compose[@]}" managed-issuer-runtime "$1" config
    "${compose[@]}" managed-issuer-runtime "$1" start
    echo 'MANAGED_ISSUER_ROLE_PROXIES=STARTED; managed UI remains disabled until controller health and activation.'
    ;;
  issuer-receipt-prepare)
    [[ $# -eq 1 && "$1" =~ ^[1-9][0-9]{0,8}$ && "$(cat "$state/install-mode")" = native ]] ||
      abort 'issuer receipt preparation requires an exact native target and connection ID'
    require_issuer_receipt_source
    verify_registration >&2
    start_native_proxy native-checkpoint-proxy >&2
    result=''
    for attempt in {1..8}; do
      require_running_native_proxy
      if result=$("${compose[@]}" run --rm --no-deps -T native-issuer-receipt-prepare --prepare-approved "$1"); then
        break
      fi
      result=''
      sleep 1
    done
    [[ -n "$result" ]] || abort 'qualified current approved issuer evidence unavailable'
    stop_native_proxy native-checkpoint-proxy >&2
    printf '%s' "$result"
    ;;
  native-transition-step)
    [[ $# = 8 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
       "$2" =~ ^[0-9a-f]{40}$ && "$3" =~ ^[0-9a-f]{40}$ &&
       "$4" =~ ^sha256:[0-9a-f]{64}$ && "$5" =~ ^[0-9a-f-]{36}$ &&
       "$6" =~ ^[0-9a-f]{64}$ && "$7" =~ ^[0-9a-f]{64}$ && ( "$8" = signed || "$8" = local-dev ) ]] ||
      abort 'exact verified internal transition arguments required'
    phase="$1"; installed_sha="$2"; candidate="$3"; candidate_image="$4"
    operation="$5"; approval_pin="$6"; prior_pin="$7"; authority_kind="$8"
    marker_format=native-transition-v1
    if [[ "$authority_kind" = local-dev ]]; then
      [[ "$project" =~ ^kaori-dev-fresh-vscode-[0-9a-f]{16}$ ]] || abort "local authority is limited to portable Development"
      marker_format=native-transition-local-dev-v1
    fi
    [[ "$(cat "$state/install-mode")" = native && "$(cat "$state/installed-source")" = "$installed_sha" &&
       "$source_sha" = "$candidate" ]] || abort 'native transition source or installation drift'
    require_clean
    cluster_id=$(cat "$state/cluster-id")
    [[ "$cluster_id" =~ ^[0-9a-f-]{36}$ ]] || abort 'invalid native transition cluster'
    spent="$state/native-transition-$operation.spent"
    [[ -f "$spent" && ! -L "$spent" && "$(stat -c %u:%a:%h "$spent")" = "$(id -u):600:1" &&
       "$(cat "$spent")" = "$marker_format $approval_pin" ]] ||
      abort 'native transition approval consumption differs'
    case "$phase" in
      drain|checkpoint)
        require_installed
        require_checkpoint_publisher_inactive
        ensure_quiescent
        old_checkpoint=$(cat "$state/latest-checkpoint")
        [[ "$old_checkpoint" == "$state/backups/checkpoint."* && "${old_checkpoint#"$state/backups/"}" != */* ]] ||
          abort 'reviewed checkpoint does not belong to target'
        python3 -I -B "$root/scripts/devcontainer/native_transition_evidence.py" \
          --checkpoint "$old_checkpoint" --manifest-sha256 "$prior_pin" --source-project "$project" \
          --source-sha "$installed_sha" --cluster-id "$cluster_id" --web-port "$(cat "$state/web-port")" \
          --provider-image "$image"
        [[ "$(query kaori 'SELECT version_num FROM alembic_version')" = 20261203_integration_origins ]] ||
          abort 'prepared database migration head changed'
        if [[ "$phase" = checkpoint ]]; then
          native_versions=$(cat "$old_checkpoint/startup-versions")
          checkpoint_and_fence_native_transition "$operation" "$approval_pin" "$candidate" "$authority_kind"
        fi
        ;;
      verify-fence)
        verify_native_transition_current_fence "$operation" "$approval_pin" "$candidate" "$authority_kind"
        ;;
      apply)
        verify_native_transition_current_fence "$operation" "$approval_pin" "$candidate" "$authority_kind"
        ensure_quiescent
        [[ -t 0 && -t 1 && -t 2 ]] || abort 'private transition terminal required for original provider'
        "${compose[@]}" up -d --no-deps --no-recreate secret-store
        unseal_existing_native
        "${compose[@]}" native-transition-image migrate "$candidate_image" "$candidate" "$operation" "$approval_pin" "$authority_kind"
        "${compose[@]}" native-transition-image workspace "$candidate_image" "$candidate" "$operation" "$approval_pin" "$authority_kind"
        ;;
      verify-candidate)
        verify_native_transition_current_fence "$operation" "$approval_pin" "$candidate" "$authority_kind"
        verify_native_transition_candidate "$candidate_image"
        ;;
      commit)
        verify_native_transition_current_fence "$operation" "$approval_pin" "$candidate" "$authority_kind"
        verify_native_transition_candidate "$candidate_image"
        # The editor baseline is derived source-refresh evidence. Qualify
        # any existing receipt against the old installed authority before
        # rebinding it to the candidate workspace verified above.
        portable_editor_baseline "$installed_sha" "$installed_sha" >/dev/null ||
          abort 'original portable editor baseline unavailable'
        # Preserve the fence until every admission write is durable. The
        # normal resume action recreates/qualifies workers before Beat.
        (set -C; : > "$state/worker-recreate-pending") || abort 'worker admission marker already exists'
        temporary=$(mktemp "$state/.portable-editor-source.XXXXXXXX")
        printf '%s %s\n' "$candidate" "$candidate" > "$temporary"
        chmod 0600 "$temporary"
        sync -- "$temporary"
        mv -T -- "$temporary" "$state/portable-editor-source"
        temporary=$(mktemp "$state/native-upgrade-admitted.XXXXXXXX")
        printf '%s %s\n' "$candidate" "$cluster_id" > "$temporary"
        sync -- "$temporary"
        mv -T -- "$temporary" "$state/native-upgrade-admitted"
        temporary=$(mktemp "$state/installed-source.XXXXXXXX")
        printf '%s\n' "$candidate" > "$temporary"
        sync -- "$temporary"
        mv -T -- "$temporary" "$state/installed-source"
        sync -- "$state"
        rm -- "$state/upgrade-pending"
        sync -- "$state"
        echo 'NATIVE_PORTABLE_MIGRATION_COMMITTED=PASS; resume workers then verify HTTPS/UAT.'
        ;;
      stop-candidate)
        verify_native_transition_current_fence "$operation" "$approval_pin" "$candidate" "$authority_kind"
        "${compose[@]}" stop workspace
        ;;
      *) abort 'unreviewed internal native transition phase' ;;
    esac
    ;;
  native-prepare-transition-checkpoint)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       "${KAORI_PORTABLE_PROJECT:-}" = "$project" ]] ||
      abort 'first transition checkpoint requires bound portable private terminal'
    require_installed
    require_clean
    [[ "$(cat "$state/install-mode")" = native &&
       ! -e "$state/latest-checkpoint" && ! -L "$state/latest-checkpoint" &&
       ! -e "$state/worker-recreate-pending" && ! -L "$state/worker-recreate-pending" ]] ||
      abort 'first transition checkpoint requires existing native installation without a prior checkpoint'
    bash "$root/scripts/devcontainer/native-transition-check.sh" --source-contract "$installed_sha" "$source_sha"
    require_checkpoint_publisher_inactive
    verify_installed_transition_schema
    verify_storage
    verify_registration
    confirm 'Confirm job drain, stopped web, private paired checkpoint custody; no upgrade or schema mutation'
    qualify_native_checkpoint_material
    stop_writers
    checkpoint
    echo 'FIRST_TRANSITION_CHECKPOINT_CAPTURED=PASS; transition authorization and migration remain separate.'
    ;;
  native-checkpoint)
    [[ $# -eq 0 && "$(cat "$state/install-mode")" = native ]] ||
      abort 'native-checkpoint requires a completed native target'
    require_same_source
    verify_registration
    verify_storage
    verify_app
    confirm 'Confirm web stopped, job drain, external writer exclusion and private checkpoint custody'
    qualify_native_checkpoint_material
    stop_writers
    checkpoint
    echo 'NATIVE_CHECKPOINT_CAPTURED=PASS; independent native restore qualification remains pending.'
    ;;
  upgrade)
    [[ $# -eq 1 && "$1" =~ ^[0-9a-f]{40}$ ]] || abort 'upgrade requires exact reviewed target SHA'
    require_same_source
    [[ "$(cat "$state/install-mode")" = native ]] || abort 'legacy ENV upgrade retired; native installation required'
    target_sha="$1"
    [[ "$target_sha" != "$installed_sha" ]] || abort 'same source; use existing-state path'
    if git -C "$root" symbolic-ref -q HEAD >/dev/null; then
      abort 'upgrade requires the isolated detached worktree; no branch checkout mutation'
    fi
    git -C "$root" cat-file -e "$target_sha^{commit}" ||
      abort 'target source is unavailable; fetch reviewed source first'
    git -C "$root" merge-base --is-ancestor "$installed_sha" "$target_sha" ||
      abort 'upgrade source must descend from recorded installation'
    native_upgrade=false
    if [[ "$(cat "$state/install-mode")" = native ]]; then
      native_upgrade=true
      [[ -t 0 && -t 1 && -t 2 ]] || abort 'native upgrade requires private terminal'
      # Bounded application/schema upgrade, not a deployment/provider transition.
      git -C "$root" diff --quiet "$installed_sha" "$target_sha" -- \
        .devcontainer deploy scripts/devcontainer scripts/init_db.sh scripts/wait_for_db.py \
        Dockerfile docker compose.yml .env.example .env.production.example requirements kaori \
        app/security app/config app/integrations/secrets_management/secrets_pki/providers/openbao ||
        abort 'native upgrade changes deployment or startup authority; separate admission required'
      git -C "$root" diff --quiet --diff-filter=DMRTUXB "$installed_sha" "$target_sha" -- migrations ||
        abort 'existing migration history changed; separate admission required'
    fi
    verify_storage
    verify_app
    verify_registration
    confirm 'Confirm job drain, reviewed app upgrade and retained paired checkpoint'
    if [[ "$native_upgrade" = true ]]; then qualify_native_checkpoint_material; fi
    stop_writers
    # Do not use a command substitution: failures inside checkpoint must
    # propagate under errexit before any migration or source transition.
    checkpoint
    backup=$(cat "$state/latest-checkpoint")
    printf 'Pre-upgrade paired checkpoint: %s\n' "$backup"
    if [[ "$native_upgrade" = true ]]; then
      printf '%s\n' "$installed_sha" > "$state/upgrade-source-before"
      printf '%s\n' "$backup" > "$state/upgrade-checkpoint"
    fi
    printf '%s\n' "$target_sha" > "$state/upgrade-pending"
    git -C "$root" switch --detach "$target_sha"
    "${compose[@]}" config --quiet
    if [[ "$native_upgrade" = true ]]; then
      # Git ancestry alone does not establish Alembic ancestry. Inspect the
      # candidate graph and recorded database heads before running any DDL.
      "${compose[@]}" run --rm --no-deps --build --entrypoint python db-bootstrap -c '
from alembic.config import Config
from alembic.script import ScriptDirectory
from scripts.wait_for_db import MIGRATIONS_DIR, _current_migration_heads, _database_url
try:
    config = Config(str(MIGRATIONS_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    graph = ScriptDirectory.from_config(config)
    current = _current_migration_heads(_database_url())
    heads = graph.get_heads()
    ancestry = {revision.revision for revision in graph.walk_revisions()}
    assert current and len(heads) == 1 and current <= ancestry
except Exception:
    raise SystemExit("ABORT: native upgrade migration graph is unqualified") from None
print("NATIVE_MIGRATION_GRAPH=PASS")
'
      # Keep the original provider available for the reviewed migration.
      "${compose[@]}" up -d --no-deps --no-recreate secret-store
      unseal_existing_native
    fi
    "${compose[@]}" run --rm --no-deps --build db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only
    "${compose[@]}" up -d --no-deps --build --force-recreate workspace
    prepare_frontend
    verify_app
    if [[ "$native_upgrade" = true ]]; then
      # Re-verify original identity after migration before publishing source.
      verify_native_ready
      verify_registration
      verify_storage
      verify_app
      printf '%s %s\n' "$target_sha" "$cluster_id" > "$state/native-upgrade-admitted"
    fi
    printf '%s\n' "$target_sha" > "$state/installed-source.tmp"
    mv -- "$state/installed-source.tmp" "$state/installed-source"
    : > "$state/worker-recreate-pending"
    rm -f -- "$state/upgrade-pending"
    echo 'APP_UPGRADE=PASS; OpenBao version unchanged. Run start, then verify actual worker and web UAT.'
    ;;
  native-stop-failed-recovery)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       -f "$state/recovery-prepared" && ! -L "$state/recovery-prepared" &&
       "$(cat "$state/prepared-source")" = "$source_sha" &&
       ( "$(cat "$state/install-mode")" = native-recovery ||
         ( "$(cat "$state/install-mode")" = native && -f "$state/native-restore-pending" ) ) ]] ||
      abort 'partial native recovery shutdown requires exact prepared source and recovery receipt'
    require_clean
    confirm 'Confirm partial recovery shutdown; retain data and all receipts for inspection'
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    if [[ -n "$running" ]]; then
      mapfile -t ids <<< "$running"
      docker_local stop "${ids[@]}"
    fi
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    [[ -z "$running" ]] || abort 'partial recovery target still active'
    echo 'PARTIAL_RECOVERY_STOPPED=PASS; no retry or deletion authorized.'
    ;;
  native-stop-failed-upgrade)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       "$(cat "$state/install-mode")" = native &&
       -f "$state/upgrade-pending" && -f "$state/upgrade-source-before" &&
       -f "$state/upgrade-checkpoint" ]] ||
      abort 'failed native upgrade shutdown requires retained upgrade receipts'
    before=$(cat "$state/upgrade-source-before")
    pending=$(cat "$state/upgrade-pending")
    [[ "$before" =~ ^[0-9a-f]{40}$ && "$pending" =~ ^[0-9a-f]{40}$ &&
       ( "$source_sha" = "$before" || "$source_sha" = "$pending" ) ]] ||
      abort 'failed upgrade source identity mismatch'
    require_clean
    confirm 'Confirm failed upgrade shutdown for independent rollback; retain all data and receipts'
    # Use reviewed project labels rather than the potentially changed
    # application model. Stop only containers carrying the exact target.
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    if [[ -n "$running" ]]; then
      mapfile -t ids <<< "$running"
      docker_local stop "${ids[@]}"
    fi
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$project")
    [[ -z "$running" ]] || abort 'failed upgrade target still active'
    printf 'Rollback checkpoint: %s\n' "$(cat "$state/upgrade-checkpoint")"
    echo 'FAILED_UPGRADE_STOPPED=PASS; restore into a new target at checkpoint source; no in-place downgrade.'
    ;;
  native-admit-recovery)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       "$(cat "$state/install-mode")" = native-recovery &&
       -f "$state/native-restore-pending" && -f "$state/native-material-ready" &&
       ! -e "$state/native-admission-attempted" && ! -e "$state/installed-source" ]] ||
      abort 'native admission requires completed material recovery and private terminal'
    require_clean
    cluster_id=$(cat "$state/cluster-id")
    recovery_source=$(cat "$state/recovery-source-project")
    [[ "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
       "$recovery_source" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ &&
       "$recovery_source" != "$project" &&
       "$(cat "$state/native-material-ready")" = "$source_sha $cluster_id" &&
       "$(cat "$state/native-restore-data-ready")" = "$source_sha $cluster_id" ]] ||
      abort 'native recovery admission receipt mismatch'
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$recovery_source")
    [[ -z "$running" ]] || abort 'original recovery source must remain stopped'
    verify_peer_inactive
    verify_native_ready
    verify_storage
    running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' \
      --filter "label=com.docker.compose.project=$project")
    while IFS= read -r service; do
      case "$service" in ''|db|redis|secret-store) ;; *) abort 'unexpected active recovery service' ;; esac
    done <<< "$running"
    [[ -f "$root/.env" && ! -L "$root/.env" && "$(stat -c %u "$root/.env")" = "$(id -u)" &&
       "$(stat -c %a "$root/.env")" = 600 &&
       -f "$state/recovery-startup-versions" && ! -L "$state/recovery-startup-versions" ]] ||
      abort 'private native selectors unavailable'
    mapfile -t versions < "$state/recovery-startup-versions"
    [[ "${#versions[@]}" = 5 ]] || abort 'native recovery version count mismatch'
    for prefix in FLASK INTEGRATION RESOLVER DATABASE REDIS; do
      [[ $(grep -Ec "^${prefix}_OPENBAO_VERSION=[1-9][0-9]*$" "$state/recovery-startup-versions") = 1 &&
         $(grep -Ec "^${prefix}_OPENBAO_VERSION=[1-9][0-9]*$" "$root/.env") = 1 ]] ||
        abort 'invalid native version selectors'
    done
    db_version=$(sed -n 's/^DATABASE_OPENBAO_VERSION=//p' "$state/recovery-startup-versions")
    confirm 'Confirm recovered runtime role reconciliation and independent configuration review'
    : > "$state/native-admission-attempted"
    "${compose[@]}" run --rm --no-deps native-runtime-reconcile --reconcile-runtime "$db_version"
    # Only numeric selectors are replaced; no credential is copied to ENV.
    selector_tmp=$(mktemp "$root/.env.recovery.XXXXXXXX")
    cp -- "$root/.env" "$selector_tmp"
    for reference in "${versions[@]}"; do
      sed -i "s/^${reference%%=*}=.*/$reference/" "$selector_tmp"
    done
    chmod 0600 "$selector_tmp"
    mv -T -- "$selector_tmp" "$root/.env"
    "${compose[@]}" config --quiet
    verify_local_redis
    "${compose[@]}" up -d --no-deps workspace
    prepare_frontend
    verify_app
    verify_registration
    verify_peer_inactive
    # Finish the ordinary native lifecycle only after actual schema/ACL and
    # registration gates pass. A pending receipt blocks partial publication.
    printf '%s %s\n' "$source_sha" "$cluster_id" > "$state/native-recovery-admitted"
    printf '%s\n' native > "$state/install-mode.tmp"
    mv -- "$state/install-mode.tmp" "$state/install-mode"
    printf '%s\n' "$source_sha" > "$state/installed-source.tmp"
    mv -- "$state/installed-source.tmp" "$state/installed-source"
    rm -- "$state/native-restore-pending"
    echo 'NATIVE_RECOVERY_ADMISSION=PASS; workers remain stopped until resume and human UAT.'
    ;;
  native-recover-material)
    [[ $# -eq 0 && -t 0 && -t 1 && -t 2 &&
       "$(cat "$state/install-mode")" = native-recovery &&
       -f "$state/native-restore-pending" && -f "$state/native-restore-data-ready" &&
       ! -e "$state/installed-source" && ! -e "$state/native-material-attempted" &&
       ! -e "$state/native-material-ready" ]] ||
      abort 'native recovery material requires a verified data restore and private terminal'
    require_clean
    cluster_id=$(cat "$state/cluster-id")
    recovery_source=$(cat "$state/recovery-source-project")
    [[ "$cluster_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
       "$recovery_source" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ &&
       "$recovery_source" != "$project" &&
       "$(cat "$state/native-restore-data-ready")" = "$source_sha $cluster_id" ]] ||
      abort 'native data restore receipt mismatch'
    running=$(docker_local ps -q --filter "label=com.docker.compose.project=$recovery_source")
    [[ -z "$running" ]] || abort 'original recovery source must remain stopped'
    verify_peer_inactive
    running=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' \
      --filter "label=com.docker.compose.project=$project")
    while IFS= read -r service; do
      case "$service" in ''|db|redis|secret-store) ;; *) abort 'unexpected active recovery service' ;; esac
    done <<< "$running"
    [[ -d "$state/startup" && ! -L "$state/startup" &&
       -z "$(find "$state/startup" -mindepth 1 -maxdepth 1 -print -quit)" ]] ||
      abort 'native recovery startup directory is not empty'
    [[ -f "$state/recovery-startup-versions" && ! -L "$state/recovery-startup-versions" ]] ||
      abort 'native recovery version receipt unavailable'
    mapfile -t versions < "$state/recovery-startup-versions"
    [[ "${#versions[@]}" = 5 ]] || abort 'native recovery version count mismatch'
    for prefix in FLASK INTEGRATION RESOLVER DATABASE REDIS; do
      [[ $(grep -Ec "^${prefix}_OPENBAO_VERSION=[1-9][0-9]*$" "$state/recovery-startup-versions") = 1 ]] ||
        abort 'invalid native recovery version reference'
    done
    confirm 'Confirm original unseal shares, recovery root custody and continued source exclusion'
    verify_storage
    "${compose[@]}" up -d --no-deps --no-recreate secret-store
    unseal_existing_native
    verify_peer_inactive
    : > "$state/native-material-attempted"
    "${compose[@]}" run --rm --no-deps native-startup-recover --recover "$cluster_id" "${versions[@]}"
    redis_containers=$(docker_local ps -aq --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=redis") ||
      abort 'cannot verify recovery Redis isolation'
    [[ -z "$redis_containers" ]] || abort 'recovery Redis container must not exist before native material delivery'
    redis_version=$(sed -n 's/^REDIS_OPENBAO_VERSION=//p' "$state/recovery-startup-versions")
    prepare_local_redis "$redis_version"
    "${compose[@]}" up -d --wait redis
    verify_local_redis
    printf '%s %s\n' "$source_sha" "$cluster_id" > "$state/native-material-ready.tmp"
    mv -- "$state/native-material-ready.tmp" "$state/native-material-ready"
    echo 'NATIVE_RECOVERY_MATERIAL=PASS; role reconciliation and application admission still pending.'
    ;;
  native-restore-data)
    [[ $# -eq 1 && "$(cat "$state/install-mode")" = native-recovery &&
       -f "$state/recovery-prepared" && ! -e "$state/native-restore-pending" &&
       ! -e "$state/installed-source" && ! -e "$state/cluster-id" ]] ||
      abort 'native restore requires a separately prepared virgin native recovery target'
    require_clean
    [[ "$(cat "$state/prepared-source")" = "$source_sha" ]] || abort 'prepared source changed'
    validate_native_backup "$1" "$(cat "$state/web-port")"
    verify_peer_inactive
    confirm 'Confirm isolated native data restore, original recovery custody and stopped source'
    restore_payloads
    printf '%s %s\n' "$source_sha" "$cluster_id" > "$state/native-restore-data-ready.tmp"
    mv -- "$state/native-restore-data-ready.tmp" "$state/native-restore-data-ready"
    echo 'NATIVE_RESTORE_DATA=PASS; provider and application remain stopped.'
    echo 'Native unseal, startup material re-delivery and role reconciliation are not admitted yet.'
    ;;
  *) abort 'unsupported lifecycle operation' ;;
esac
