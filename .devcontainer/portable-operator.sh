#!/usr/bin/env bash
set +x
set +a
set -Eeuo pipefail
umask 077
abort() { printf 'ABORT: portable operator: %s\n' "$*" >&2; exit 1; }
[[ $# = 3 && "$1" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ && "$2" =~ ^[a-f0-9]{64}$ ]] ||
  abort 'invalid target identity'
project="$1"
identity="$2"
action="$3"
[[ "$project" = "kaori-dev-fresh-vscode-$(printf '%s' "$identity" | cut -c1-16)" ]] ||
  abort 'target binding mismatch'
case "$action" in observe|install|start) ;; *) abort 'unsupported operation' ;; esac
[[ -S /var/run/docker.sock ]] || abort 'local Linux daemon socket unavailable'
parent=/home/vscode/.kaori-dev/fresh
[[ -d "$parent" && ! -L "$parent" ]] || abort 'private state volume unavailable'
if [[ "$(stat -c %u:%g:%a "$parent")" != 1000:1000:700 ]]; then
  [[ "$(stat -c %u:%g "$parent")" = 0:0 && -z "$(find "$parent" -mindepth 1 -maxdepth 1 -print -quit)" ]] ||
    abort 'unexpected existing private state ownership'
  chown 1000:1000 "$parent"
  chmod 0700 "$parent"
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
    project="$1"; identity="$2"; action="$3"; name="$4"
    export KAORI_PORTABLE_PROJECT="$project"
    export KAORI_PORTABLE_SOURCE
    KAORI_PORTABLE_SOURCE=$(docker inspect --format "{{json .Mounts}}" "$name" | python3 -I -c "
import json, posixpath, sys
mounts = json.load(sys.stdin)
paths = [m[\"Source\"] for m in mounts if m.get(\"Destination\") == \"/workspace/kaori\" and m.get(\"Type\") == \"bind\"]
if len(paths) != 1 or not paths[0].startswith(\"/\") or posixpath.normpath(paths[0]) != paths[0]:
    raise SystemExit(\"ABORT: daemon checkout mount path unavailable\")
print(paths[0])
")
    cd /workspace/kaori
    [[ -w . && -d .git && -f kaori ]] || { echo "ABORT: writable trusted clone required" >&2; exit 1; }
    git config --global --add safe.directory /workspace/kaori
    binding_dir="$HOME/.kaori-dev/fresh/.portable-bindings"
    [[ ! -L "$binding_dir" ]] || exit 1
    mkdir -p -m 0700 "$binding_dir"
    [[ "$(stat -c %u:%a "$binding_dir")" = 1000:700 ]] || exit 1
    binding="$binding_dir/$project"
    if [[ ! -e "$binding" && ! -L "$binding" ]]; then
      # The temporary operator container name serializes this target.
      (set -o noclobber; printf "%s\n" "$identity" > "$binding")
    fi
    [[ -f "$binding" && ! -L "$binding" && "$(stat -c %u:%a:%h "$binding")" = 1000:600:1 &&
       "$(cat "$binding")" = "$identity" ]] || { echo "ABORT: portable target receipt mismatch" >&2; exit 1; }
    if [[ "$action" = observe ]]; then
      exec bash .devcontainer/initialize-native.sh
    fi
    [[ -t 0 && -t 1 && -t 2 ]] || { echo "ABORT: private terminal required" >&2; exit 1; }
    exec bash .devcontainer/initialize-native.sh --portable-action "$action"
  ' kaori-portable "$project" "$identity" "$action" "$name"
