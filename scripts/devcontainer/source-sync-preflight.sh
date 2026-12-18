#!/usr/bin/env bash
# Read-only preview. Never fetch, switch source, start Docker, or write receipts.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"

[[ $# -eq 2 ]] || abort 'usage: source-sync-preflight.sh INSTALLED_SHA INCOMING_SHA (full commit SHAs)'
installed="$1"
incoming="$2"
[[ "$installed" =~ ^[0-9a-f]{40}$ && "$incoming" =~ ^[0-9a-f]{40}$ ]] ||
  abort 'use full installed and incoming commit SHAs'
for sha in "$installed" "$incoming"; do
  [[ "$(git -C "$root" cat-file -t "$sha" 2>/dev/null)" = commit ]] ||
    abort 'source commit unavailable; fetch the intended ref without pulling'
done
git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
  abort 'tracked changes are present; preserve the current checkout'
head=$(git -C "$root" rev-parse HEAD)
git -C "$root" merge-base --is-ancestor "$head" "$incoming" ||
  abort 'incoming source is not a fast-forward from this checkout'
git -C "$root" merge-base --is-ancestor "$installed" "$incoming" ||
  abort 'incoming source does not descend from the installed source'
git -C "$root" diff --quiet "$head" "$incoming" -- scripts/devcontainer/fresh-common.sh ||
  abort 'source admission rules changed; review the incoming rules before switching'

if [[ "$installed" = "$incoming" ]]; then
  echo 'SOURCE_SYNC_PREFLIGHT=INSTALLED_SOURCE'
elif portable_editor_ordinary_diff "$installed" "$incoming"; then
  echo 'SOURCE_SYNC_PREFLIGHT=ORDINARY_REFRESH'
elif portable_editor_transition_anchor "$installed" "$incoming" >/dev/null; then
  echo 'SOURCE_SYNC_PREFLIGHT=REVIEWED_TRANSITION; native confirmation and rebuild still required'
else
  abort 'incoming runtime changes are not approved for this installed source; keep the current checkout'
fi
echo 'Source compatibility only; live runtime, database and editor health not verified.'

