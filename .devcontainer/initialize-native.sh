#!/usr/bin/env bash
# Dev Containers invokes this on the host. Custody stays in a private terminal.
set +x
set +a
set -Eeuo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/../scripts/devcontainer/fresh-common.sh"
source "$root/scripts/devcontainer/preinit-progress.sh"

[[ "$(uname -s)" = Linux && "$(id -u)" = 1000 && "$(id -g)" = 1000 ]] ||
  abort 'native DevContainer requires Linux/WSL and UID/GID 1000'
[[ "$root" =~ ^/[a-zA-Z0-9_./-]+$ && "$HOME" =~ ^/[a-zA-Z0-9_./-]+$ ]] ||
  abort 'native DevContainer requires canonical Linux paths without spaces or special characters'
if [[ -n "${KAORI_PORTABLE_PROJECT:-}" ]]; then
  [[ "$root" = /workspace/kaori && "$HOME" = /home/vscode &&
     "$KAORI_PORTABLE_PROJECT" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ &&
     -S /var/run/docker.sock && -n "${KAORI_PORTABLE_SOURCE:-}" ]] ||
    abort 'invalid portable operator context'
  project="$KAORI_PORTABLE_PROJECT"
else
  project="kaori-dev-fresh-vscode-$(printf '%s' "$root" | sha256sum | cut -c1-16)"
fi
fresh_context "$project"
port=5000
check_port "$port"
for selector in COMPOSE_PROJECT_NAME COMPOSE_FILE COMPOSE_PROFILES COMPOSE_ENV_FILES COMPOSE_DISABLE_ENV_FILE; do
  [[ ! -v "$selector" ]] || abort "unset inherited $selector before opening the DevContainer"
done
if [[ -f "$root/.env" ]] && grep -Eq '^[[:space:]]*(export[[:space:]]+)?COMPOSE_' "$root/.env"; then
  abort 'unexpected Compose selector in application ENV'
fi
for prerequisite in docker git python3 openssl flock; do
  command -v "$prerequisite" >/dev/null || abort "host prerequisite missing: $prerequisite"
done
endpoint="${DOCKER_HOST:-$(docker_local context inspect --format '{{.Endpoints.docker.Host}}')}"
[[ "$endpoint" = unix://* ]] || abort 'local Unix Docker endpoint required'
docker_local compose version >/dev/null
docker_local info --format '{{.ServerVersion}}' >/dev/null
parent="$HOME/.kaori-dev/fresh"
for directory in "$HOME/.kaori-dev" "$parent"; do
  [[ ! -L "$directory" ]] || abort 'unsafe host state directory'
  mkdir -p -m 0700 "$directory"
  [[ "$(stat -c %u:%a "$directory")" = "$(id -u):700" ]] || abort 'host state directory must be private'
done

if [[ "${1:-}" = --portable-action ]]; then
  [[ -n "${KAORI_PORTABLE_PROJECT:-}" && $# = 2 && -t 0 && -t 1 && -t 2 &&
     ( "$2" = install || "$2" = start ) ]] || abort 'portable private terminal required'
  if [[ "$2" = install ]]; then
    exec bash "$root/kaori" install --project "$project" --port "$port" --editor
  else
    exec bash "$root/kaori" start --project "$project" --editor
  fi
fi

if [[ "${1:-}" = --private-terminal ]]; then
  [[ $# = 3 && -t 0 && -t 1 && -t 2 && ( "$2" = install || "$2" = start ) ]] ||
    abort 'private native lifecycle terminal required'
  result_dir="$3"
  [[ "$result_dir" = "$parent"/.vscode-handoff.* && -d "$result_dir" && ! -L "$result_dir" &&
     "$(stat -c %u:%a "$result_dir")" = "$(id -u):700" ]] || abort 'invalid handoff directory'
  [[ ! -e "$result_dir/result" && ! -L "$result_dir/result" ]] || abort 'handoff already completed'
  # No secrets cross this boundary. Preserve failed state for inspection.
  trap 'rc=$?; printf "%s\n" "$rc" > "$result_dir/result.tmp"; mv -T -- "$result_dir/result.tmp" "$result_dir/result"; if (( rc != 0 )); then printf "\nKAORI initialization failed; preserve target. Press Enter to close.\n"; read -r _ || true; fi' EXIT
  cd "$root"
  if [[ "$2" = install ]]; then
    bash "$root/kaori" install --project "$project" --port "$port" --editor
  else
    bash "$root/kaori" start --project "$project" --editor
  fi
  exit 0
fi
[[ $# = 0 ]] || abort 'initialize-native.sh is invoked by Dev Containers'
lock="$parent/$project.vscode.lock"
[[ ! -L "$lock" ]] || abort 'unsafe DevContainer initialization lock'
exec 9>"$lock"
flock -n 9 || abort 'another DevContainer initialization is active'

launch_private() {
  local action="$1" result_dir launcher_pid result
  if [[ -n "${KAORI_PORTABLE_PROJECT:-}" ]]; then
    # Only a status code leaves the non-interactive operator.
    if [[ "$action" = install ]]; then exit 42; else exit 43; fi
  fi
  result_dir=$(mktemp -d "$parent/.vscode-handoff.XXXXXXXX")
  if [[ -n "${WSL_DISTRO_NAME:-}" ]] && command -v wt.exe >/dev/null; then
    [[ "$WSL_DISTRO_NAME" =~ ^[a-zA-Z0-9_.-]+$ ]] || abort 'unsupported WSL distribution name'
    wt.exe -w new new-tab --title "KAORI native setup" wsl.exe -d "$WSL_DISTRO_NAME" --user "$(id -un)" --cd "$root" \
      --exec bash "$root/.devcontainer/initialize-native.sh" --private-terminal "$action" "$result_dir" \
      </dev/null >/dev/null 2>&1 9>&- &
  elif command -v x-terminal-emulator >/dev/null && [[ -n "${DISPLAY:-}" ]]; then
    x-terminal-emulator -e bash "$root/.devcontainer/initialize-native.sh" --private-terminal "$action" "$result_dir" \
      </dev/null >/dev/null 2>&1 9>&- &
  else
    abort 'private terminal unavailable; enable Windows Terminal in WSL or a Linux desktop terminal'
  fi
  launcher_pid=$!
  printf 'KAORI: complete the automatically opened private setup terminal. Only status is returned here.\n'
  # A closed terminal or failed launcher cannot authorize startup. Never replay.
  for ((attempt=0; attempt<1800; attempt++)); do
    if [[ -f "$result_dir/result" && ! -L "$result_dir/result" ]]; then
      [[ "$(stat -c %u:%a:%h "$result_dir/result")" = "$(id -u):600:1" ]] || abort 'unsafe handoff receipt'
      result=$(cat "$result_dir/result")
      if [[ "$result" != 0 ]]; then
        preinit_report
        abort 'private native lifecycle failed; preserve target and inspect that terminal'
      fi
      return 0
    fi
    # Windows Terminal can return successfully before the tab exits.
    if ! kill -0 "$launcher_pid" 2>/dev/null; then
      wait "$launcher_pid" || abort 'private terminal launcher failed'
    fi
    sleep 2
  done
  abort 'private setup terminal did not report completion; preserve state, do not retry partial writes'
}

check_installed() {
  require_native_target
  [[ ! -e "$state/publisher-editor-return.pending" && ! -L "$state/publisher-editor-return.pending" ]] || abort 'editor return pending; reconcile through same private installer action'
  if [[ -e "$state/publisher-web-switch.pending" || -L "$state/publisher-web-switch.pending" ]]; then
    abort 'publisher web transition pending; use the private --reconcile-inventory-publisher-workspace action'
  fi
  if [[ -e "$state/publisher-web-switch.verified" || -L "$state/publisher-web-switch.verified" ]]; then
    abort 'immutable publisher web workspace; use the private --resume-inventory-publisher-workspace action'
  fi
  require_native_db_credentials
  for receipt in installed-source cluster-id; do
    [[ -f "$state/$receipt" && ! -L "$state/$receipt" &&
       "$(stat -c %u:%a:%h "$state/$receipt")" = "$(id -u):600:1" ]] || {
      preinit_report
      abort 'incomplete native installation; preserve partial state'
    }
  done
  [[ "$(cat "$state/web-port")" = 5000 && "$(cat "$state/install-mode")" = native ]] ||
    abort 'DevContainer target identity differs'
  [[ "$(cat "$state/installed-source")" =~ ^[0-9a-f]{40}$ &&
     "$(cat "$state/cluster-id")" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    abort 'invalid installed source or cluster receipt'
  for pending in upgrade-pending native-restore-pending config-pending worker-recreate-pending portable-editor-rebuild-pending; do
    [[ ! -e "$state/$pending" && ! -L "$state/$pending" ]] || abort 'pending native transaction; inspect before reopening'
  done
}

if [[ ! -e "$state" && ! -L "$state" ]]; then
  [[ ! -e "$root/.env" && ! -L "$root/.env" && ! -e "$root/secrets" && ! -L "$root/secrets" ]] ||
    abort 'checkout is not virgin; preserve its configuration and use its original profile'
  git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
    abort 'first native bootstrap requires a clean tracked checkout'
  python3 -I - <<'PY' || abort 'localhost:5000 is unavailable'
import socket
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 5000))
PY
  launch_private install
else
  check_installed
  # Read-only reopen when infrastructure and workers already run. A rebuild
  # may have removed only workspace; VS Code owns its subsequent creation.
  compose=(bash "$root/scripts/devcontainer/fresh-compose.sh" "$project")
  running=$("${compose[@]}" ps --status running --services)
  ready=true
  automation_id=$(bundle_automation_container) || abort 'cannot inspect bundled automation worker'
  [[ "$automation_id" =~ ^[a-f0-9]{64}$ ]] || ready=false
  for service in db redis secret-store inventory-worker registry-security-worker maintenance-worker \
    validation-worker runtime-worker analytics-worker reports-worker forecasting-worker \
    resolver-execution-worker resolver-maintenance-worker beat; do
    grep -Fxq "$service" <<< "$running" || ready=false
  done
  if [[ "$ready" = true ]]; then
    for service in db redis; do
      cid=$("${compose[@]}" ps --status running -q "$service")
      [[ "$cid" =~ ^[a-f0-9]{64}$ && "$(docker_local inspect --format '{{.State.Health.Status}}' "$cid")" = healthy ]] || ready=false
    done
    if ! "${compose[@]}" exec -T secret-store env BAO_ADDR=https://secret-store:8200 \
      BAO_CACERT=/openbao/config/tls/ca.crt bao status -format=json 2>/dev/null |
      python3 -I -c 'import json,sys; s=json.load(sys.stdin); sys.exit(not (s.get("initialized") is True and s.get("sealed") is False and s.get("cluster_id") == sys.argv[1]))' "$(cat "$state/cluster-id")"; then
      ready=false
    fi
  fi
  installed_sha=$(cat "$state/installed-source")
  current_sha=$(git -C "$root" rev-parse HEAD)
  if [[ "$ready" != true ]]; then
    if [[ "$installed_sha" != "$current_sha" ]]; then
      portable_editor_source_compatible "$installed_sha" "$current_sha" ||
        abort 'runtime-affecting source changed; explicit native transition required; no implicit migration or reset'
      printf 'KAORI_PORTABLE_SOURCE_COMPATIBILITY=PASS; bounded source changes; installed receipt retained.\n'
    fi
    launch_private start
  elif portable_editor_refresh_required "$installed_sha" "$current_sha"; then
    printf 'KAORI_PORTABLE_SOURCE_REFRESH=REQUIRED; existing target, no migration or provider initialization.\n'
    launch_private start
  elif [[ "$installed_sha" != "$current_sha" ]] &&
       ! portable_editor_source_compatible "$installed_sha" "$current_sha"; then
    printf 'KAORI_PORTABLE_SOURCE_COMPATIBILITY=UNVERIFIED; running target only, no source transition admitted.\n'
  fi
fi
check_installed
if [[ -n "${KAORI_PORTABLE_PROJECT:-}" ]]; then
  bash "$root/scripts/devcontainer/fresh-compose.sh" "$project" editor-config
  printf 'KAORI_NATIVE_HOST_READY=PASS; VS Code will open the bound native workspace.\n'
  exit 0
fi
python3 -I "$root/.devcontainer/render-native-compose.py" "$root" "$state" "$project" "$image"
docker_local compose --project-directory "$root" --env-file "$root/.env" --project-name "$project" \
  -f "$root/compose.yml" -f "$root/.devcontainer/compose.devcontainer.yml" \
  -f "$root/secrets/devcontainer/compose.host-overrides.yml" \
  -f "$root/secrets/devcontainer/compose.vscode-secret-store.yml" \
  -f "$root/secrets/devcontainer/compose.vscode-infrastructure.yml" \
  -f "$root/secrets/devcontainer/compose.vscode-native.yml" config --quiet
printf 'KAORI_NATIVE_HOST_READY=PASS; VS Code will open the bound native workspace.\n'
