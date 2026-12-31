#!/usr/bin/env bash
set +x
set +a
set -Eeuo pipefail
umask 077
abort() { printf 'ABORT: portable operator: %s\n' "$*" >&2; exit 1; }
[[ ( $# = 3 || $# = 4 || $# = 5 ) && "$1" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ && "$2" =~ ^[a-f0-9]{64}$ ]] ||
  abort 'invalid target identity'
project="$1"
identity="$2"
action="$3"
[[ "$project" = "kaori-dev-fresh-vscode-$(printf '%s' "$identity" | cut -c1-16)" ]] ||
  abort 'target binding mismatch'
case "$action" in
  native-source-owner-setup|observe|install|start|prepare-transition-checkpoint|ssh-check|worker-refresh|worker-custody-prepare|runtime-authority-prepare|technical-witness-prepare|runtime-authority-observe|worker-attachment-stage|combined-source-stage|publisher-stage|publisher-recover|publisher-requalify-recovery|publisher-web-reconcile|publisher-web-resume|publisher-web-return-editor|publisher-web-repair-review|publisher-activate-plan) [[ $# = 3 ]] || abort 'unexpected operation argument' ;;
  publisher-activate) [[ $# = 3 || ( $# = 4 && "$4" =~ ^sha256:[a-f0-9]{64}$ ) ]] || abort 'invalid exclusive tooling image' ;;
  publisher-web-switch|publisher-web-stage-decision|publisher-web-review-decision|publisher-setup-stage|apply-native-transition|publisher-failed-launch-reconcile|managed-issuer-runtime) [[ $# = 4 && "$4" =~ ^sha256:[a-f0-9]{64}$ ]] || abort 'invalid publisher workspace image' ;;
  issuer-prepare|worker-principal-prepare|ssh-material-broker-prepare|ssh-material-broker-reconcile|ssh-material-broker-resume|worker-ledger-observe|worker-producer-qualify|worker-measurement-qualify|worker-measurement-deliver|worker-runtime-evidence-deliver|worker-remote-preflight) [[ $# = 4 && "$4" =~ ^[1-9][0-9]{0,8}$ ]] || abort 'invalid issuer connection' ;;
  worker-combined-partial-preflight) [[ $# = 5 && "$4" =~ ^[1-9][0-9]{0,8}$ && "$5" =~ ^[a-f0-9]{64}$ ]] || abort 'invalid combined request scope' ;;
  publisher-authentication-overlap-observe) [[ $# = 5 && "$4" =~ ^[a-f0-9]{64}$ && "$5" =~ ^[a-f0-9]{64}$ ]] || abort 'invalid request or TLS fingerprint' ;;
  *) abort 'unsupported operation' ;;
esac
connection="${4:-}"
observation_fingerprint="${5:-}"

[[ -S /var/run/docker.sock ]] || abort 'local Linux daemon socket unavailable'
# Normalize only empty, known-owner volume roots. Docker Desktop may
# already assign the intended UID/GID with a public initial mode.
admit_private_state() {
  local directory="$1" observed owner contents
  [[ -d "$directory" && ! -L "$directory" ]] || abort 'private state volume unavailable'
  observed=$(stat -c %u:%g:%a "$directory") || abort 'private state metadata unavailable'
  [[ "$observed" != 1000:1000:700 ]] || return 0
  owner="${observed%:*}"
  [[ "$owner" = 0:0 || "$owner" = 1000:1000 ]] ||
    abort 'unexpected existing private state ownership'
  contents=$(find "$directory" -mindepth 1 -maxdepth 1 -print -quit) ||
    abort 'private state contents unavailable'
  [[ -z "$contents" ]] || abort 'unexpected existing private state ownership'
  if [[ "$owner" = 0:0 ]]; then
    chown 1000:1000 "$directory" || abort 'private state ownership initialization failed'
  fi
  # The operator intentionally lacks CAP_FOWNER. Change the mode as the
  # actual owner, using the existing SETUID/SETGID capabilities.
  setpriv --reuid=1000 --regid=1000 --clear-groups --no-new-privs \
    chmod 0700 "$directory" || abort 'private state permission initialization failed'
  [[ "$(stat -c %u:%g:%a "$directory")" = 1000:1000:700 ]] ||
    abort 'private state ownership verification failed'
}
parent=/home/vscode/.kaori-dev/fresh
if [[ "$action" = native-source-owner-setup || "$action" = publisher-authentication-overlap-observe || "$action" = apply-native-transition || "$action" = prepare-transition-checkpoint || "$action" = ssh-check || "$action" = worker-refresh || "$action" = worker-runtime-evidence-deliver || "$action" = worker-remote-preflight || "$action" = worker-combined-partial-preflight || "$action" = worker-measurement-deliver || "$action" = worker-measurement-qualify || "$action" = worker-producer-qualify || "$action" = worker-ledger-observe || "$action" = worker-principal-prepare || "$action" = ssh-material-broker-prepare || "$action" = ssh-material-broker-reconcile || "$action" = ssh-material-broker-resume || "$action" = runtime-authority-observe || "$action" = technical-witness-prepare || "$action" = runtime-authority-prepare || "$action" = worker-custody-prepare || "$action" = worker-attachment-stage || "$action" = combined-source-stage || "$action" = issuer-prepare || "$action" = managed-issuer-runtime || "$action" = publisher-stage || "$action" = publisher-setup-stage || "$action" = publisher-recover || "$action" = publisher-requalify-recovery || "$action" = publisher-web-switch || "$action" = publisher-web-reconcile || "$action" = publisher-web-resume || "$action" = publisher-web-return-editor || "$action" = publisher-web-repair-review || "$action" = publisher-activate-plan || "$action" = publisher-activate || "$action" = publisher-failed-launch-reconcile || "$action" = publisher-web-stage-decision || "$action" = publisher-web-review-decision ]]; then
  [[ -d "$parent" && ! -L "$parent" && "$(stat -c %u:%g:%a "$parent")" = 1000:1000:700 ]] ||
    abort 'existing private portable state required'
else
  admit_private_state "$parent"
fi
# Inspect only mount metadata for the exact temporary operator, not ENV.
# Docker Desktop supplies the daemon-visible checkout source.
name="kaori-portable-operator-$(printf '%s' "$identity" | cut -c1-16)"
socket_gid=$(stat -c %g /var/run/docker.sock)
groups=1000
[[ "$socket_gid" = 1000 ]] || groups="1000,$socket_gid"
# Run all subsequent work, including Docker calls, as the canonical UID/GID.
exec setpriv --reuid=1000 --regid=1000 --groups "$groups" --no-new-privs \
  bash -ec '
    set +x
    set +a
    set -Eeuo pipefail
    umask 077
    project="$1"; identity="$2"; action="$3"; name="$4"; connection="$5"; observation_fingerprint="$6"
    export KAORI_PORTABLE_PROJECT="$project"
    export KAORI_PORTABLE_SOURCE
    KAORI_PORTABLE_SOURCE=$(python3 -I /workspace/kaori/scripts/devcontainer/portable_docker.py --resolve-checkout "$name")
    cd /workspace/kaori
    [[ -w . && -d .git && -f kaori ]] || { echo "ABORT: writable trusted clone required" >&2; exit 1; }
    git config --global --add safe.directory /workspace/kaori
    binding_dir="$HOME/.kaori-dev/fresh/.portable-bindings"
    [[ ! -L "$binding_dir" ]] || exit 1
    if [[ "$action" != native-source-owner-setup && "$action" != publisher-authentication-overlap-observe && "$action" != apply-native-transition && "$action" != prepare-transition-checkpoint && "$action" != ssh-check && "$action" != worker-refresh && "$action" != worker-runtime-evidence-deliver && "$action" != worker-remote-preflight && "$action" != worker-combined-partial-preflight && "$action" != worker-measurement-deliver && "$action" != worker-measurement-qualify && "$action" != worker-producer-qualify && "$action" != worker-ledger-observe && "$action" != worker-principal-prepare && "$action" != ssh-material-broker-prepare && "$action" != ssh-material-broker-reconcile && "$action" != ssh-material-broker-resume && "$action" != runtime-authority-observe && "$action" != technical-witness-prepare && "$action" != runtime-authority-prepare && "$action" != worker-custody-prepare && "$action" != worker-attachment-stage && "$action" != combined-source-stage && "$action" != issuer-prepare && "$action" != managed-issuer-runtime && "$action" != publisher-stage && "$action" != publisher-setup-stage && "$action" != publisher-recover && "$action" != publisher-requalify-recovery && "$action" != publisher-web-switch && "$action" != publisher-web-reconcile && "$action" != publisher-web-resume && "$action" != publisher-web-return-editor && "$action" != publisher-web-repair-review && "$action" != publisher-activate-plan && "$action" != publisher-activate && "$action" != publisher-failed-launch-reconcile && "$action" != publisher-web-stage-decision && "$action" != publisher-web-review-decision ]]; then mkdir -p -m 0700 "$binding_dir"; fi
    [[ "$(stat -c %u:%a "$binding_dir")" = 1000:700 ]] || exit 1
    binding="$binding_dir/$project"
    if [[ "$action" != native-source-owner-setup && "$action" != publisher-authentication-overlap-observe && "$action" != apply-native-transition && "$action" != prepare-transition-checkpoint && "$action" != ssh-check && "$action" != worker-refresh && "$action" != worker-runtime-evidence-deliver && "$action" != worker-remote-preflight && "$action" != worker-combined-partial-preflight && "$action" != worker-measurement-deliver && "$action" != worker-measurement-qualify && "$action" != worker-producer-qualify && "$action" != worker-ledger-observe && "$action" != worker-principal-prepare && "$action" != ssh-material-broker-prepare && "$action" != ssh-material-broker-reconcile && "$action" != ssh-material-broker-resume && "$action" != runtime-authority-observe && "$action" != technical-witness-prepare && "$action" != runtime-authority-prepare && "$action" != worker-custody-prepare && "$action" != worker-attachment-stage && "$action" != combined-source-stage && "$action" != issuer-prepare && "$action" != managed-issuer-runtime && "$action" != publisher-stage && "$action" != publisher-setup-stage && "$action" != publisher-recover && "$action" != publisher-requalify-recovery && "$action" != publisher-web-switch && "$action" != publisher-web-reconcile && "$action" != publisher-web-resume && "$action" != publisher-web-return-editor && "$action" != publisher-web-repair-review && "$action" != publisher-activate-plan && "$action" != publisher-activate && "$action" != publisher-failed-launch-reconcile && "$action" != publisher-web-stage-decision && "$action" != publisher-web-review-decision && ! -e "$binding" && ! -L "$binding" ]]; then
      # The temporary operator container name serializes this target.
      (set -o noclobber; printf "%s\n" "$identity" > "$binding")
    fi
    [[ -f "$binding" && ! -L "$binding" && "$(stat -c %u:%a:%h "$binding")" = 1000:600:1 &&
       "$(cat "$binding")" = "$identity" ]] || { echo "ABORT: portable target receipt mismatch" >&2; exit 1; }
    if [[ "$action" = observe ]]; then
      exec bash .devcontainer/initialize-native.sh
    fi
    if [[ "$action" = native-source-owner-setup ]]; then
      [[ ! -t 0 && ! -t 1 ]] || { echo "ABORT: protected owner service pipe required" >&2; exit 1; }
      exec python3 -B -m scripts.devcontainer.combined_native_setup_operator "$project"
    fi
    if [[ "$action" = publisher-authentication-overlap-observe ]]; then
      [[ ! -t 0 ]] || { echo "ABORT: protected installer input required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-authentication-overlap-observe "$project" "$connection" "$observation_fingerprint"
    fi
    if [[ "$action" = apply-native-transition ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec python3 -B -m scripts.devcontainer.native_transition_local "$project" "$connection"
    fi
    if [[ "$action" = prepare-transition-checkpoint ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh native-prepare-transition-checkpoint "$project"
    fi
    if [[ "$action" = combined-source-stage ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh combined-source-stage "$project"
    fi
    if [[ "$action" = worker-attachment-stage ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh worker-attachment-stage "$project"
    fi
    if [[ "$action" = worker-combined-partial-preflight ]]; then
      [[ ! -t 0 ]] || { echo "ABORT: protected combined request required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh "$action" "$project" "$connection" "$observation_fingerprint"
    fi
    if [[ "$action" = worker-producer-qualify || "$action" = worker-measurement-qualify || "$action" = worker-measurement-deliver || "$action" = worker-runtime-evidence-deliver || "$action" = worker-remote-preflight ]]; then
      [[ ! -t 0 ]] || { echo "ABORT: protected public bundle input required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh "$action" "$project" "$connection"
    fi
    if [[ "$action" = worker-ledger-observe ]]; then
      [[ ! -t 0 ]] || { echo "ABORT: protected noninteractive reader required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh worker-ledger-observe "$project" "$connection"
    fi
    if [[ "$action" = ssh-material-broker-prepare || "$action" = ssh-material-broker-reconcile || "$action" = ssh-material-broker-resume ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh "$action" "$project" "$connection"
    fi
    if [[ "$action" = worker-principal-prepare ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh worker-principal-prepare "$project" "$connection"
    fi
    if [[ "$action" = runtime-authority-observe ]]; then
      [[ ! -t 0 ]] || { echo "ABORT: protected noninteractive readback required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh "$action" "$project"
    fi
    if [[ "$action" = worker-custody-prepare || "$action" = runtime-authority-prepare || "$action" = technical-witness-prepare ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh "$action" "$project"
    fi
    if [[ "$action" = worker-refresh ]]; then
      exec bash scripts/devcontainer/lifecycle.sh worker-refresh "$project"
    fi
    if [[ "$action" = ssh-check ]]; then
      exec bash ./kaori ssh-credential-check-local --project "$project"
    fi
    if [[ "$action" = publisher-web-review-decision ]]; then
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-workspace-review-decision "$project" "$connection"
    fi
    if [[ "$action" = publisher-web-stage-decision ]]; then
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-workspace-stage-decision "$project" "$connection"
    fi
    if [[ "$action" = publisher-web-repair-review ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-workspace-repair-review "$project"
    fi
    if [[ "$action" = publisher-web-return-editor ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-workspace-return-editor "$project"
    fi
    if [[ "$action" = publisher-web-resume ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-workspace-resume "$project"
    fi
    if [[ "$action" = publisher-web-reconcile ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-workspace-reconcile "$project"
    fi
    if [[ "$action" = publisher-web-switch ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-workspace-switch "$project" "$connection"
    fi
    if [[ "$action" = publisher-activate-plan ]]; then
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-activation-plan "$project"
    fi
    if [[ "$action" = publisher-failed-launch-reconcile ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-failed-launch-reconcile "$project" "$connection"
    fi
    if [[ "$action" = publisher-activate ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-activate "$project" ${connection:+"$connection"}
    fi
    if [[ "$action" = publisher-requalify-recovery ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-requalify-recovery "$project"
    fi
    if [[ "$action" = publisher-recover ]]; then
      [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-recovery "$project"
    fi
    if [[ "$action" = publisher-setup-stage ]]; then
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-setup-stage "$project" "$connection"
    fi
    if [[ "$action" = publisher-stage ]]; then
      exec bash scripts/devcontainer/lifecycle.sh inventory-publisher-stage "$project"
    fi
    if [[ "$action" = managed-issuer-runtime ]]; then
      exec bash scripts/devcontainer/lifecycle.sh managed-issuer-runtime "$project" "$connection"
    fi
    if [[ "$action" = issuer-prepare ]]; then
      exec bash scripts/devcontainer/lifecycle.sh issuer-receipt-prepare "$project" "$connection"
    fi
    [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
    exec bash .devcontainer/initialize-native.sh --portable-action "$action"
  ' kaori-portable "$project" "$identity" "$action" "$name" "$connection" "$observation_fingerprint"
