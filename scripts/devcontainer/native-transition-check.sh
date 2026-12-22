#!/usr/bin/env bash
# Local readback only. No lifecycle locks, writes, service starts or admission.
set +x
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"

usage() {
  echo 'Usage: kaori native-transition-check PROJECT INSTALLED_SHA CANDIDATE_SHA INSTALLED_IMAGE_ID CANDIDATE_IMAGE_ID WORKER_DIGEST CHECKPOINT_MANIFEST_SHA256'
  echo '       kaori native-transition-check --prepared PROJECT INSTALLED_SHA CANDIDATE_SHA INSTALLED_IMAGE_ID CANDIDATE_IMAGE_ID WORKER_IMAGE_ID PROVIDER_IMAGE_ID CHECKPOINT_MANIFEST_SHA256'
  echo '       kaori native-transition-check --source-contract INSTALLED_SHA CANDIDATE_SHA'
  echo 'Read-only local evidence. This does not authorize or perform a transition.'
}
if [[ $# = 1 && "$1" = --help ]]; then usage; exit 0; fi
# #6307: a code-review scope decision is not an activation packet.
# This offline preflight does not read private material or touch Docker.
if [[ "${1:-}" = --source-contract ]]; then
  [[ $# = 3 ]] || { usage >&2; exit 2; }
  old="$2" new="$3"
  reviewed=79dd969dbe47edd71a699e1f6392c940ad4c5f30
  # Exact independently approved Authentication source (#6525). Its merge
  # into the native recovery lineage must not invalidate the gate or create
  # a blanket allowlist for future application/security changes.
  auth_reviewed=3dd3c2aa050ed4dc9f6bcacf285805dd4fec117e
  if git -C "$root" merge-base --is-ancestor "$auth_reviewed" "$new" 2>/dev/null; then
    reviewed="$auth_reviewed"
  fi
  # Exact measured-observer source as part of the same independently reviewed
  # Authentication candidate. Do not admit additional runtime path changes.
  observer_reviewed=d6aa1f9ef66a2825469c7ef8b5fa5ec73f5c9fb9
  if git -C "$root" merge-base --is-ancestor "$observer_reviewed" "$new" 2>/dev/null; then
    reviewed="$observer_reviewed"
  fi
  [[ "$old" = 1e4157df21d690cda219b921b8f5b3319ec2db05 &&
     "$new" =~ ^[a-f0-9]{40}$ ]] || abort 'no reviewed portable source contract for this pair'
  git -C "$root" merge-base --is-ancestor "$old" "$reviewed" &&
    git -C "$root" merge-base --is-ancestor "$reviewed" "$new" ||
    abort 'candidate must include the reviewed migrator and Authentication source'
  # Later review tooling and tests may advance without changing the admitted
  # application/deployment inputs. The signed activation packet still binds
  # the exact candidate and independently observed image.
  git -C "$root" diff --quiet "$reviewed" "$new" -- . \
    ':(exclude)scripts/devcontainer/native-transition-check.sh' \
    ':(exclude)scripts/devcontainer/native-transition-refusal-smoke.py' \
    ':(exclude)scripts/devcontainer/native_transition_gate.py' \
    ':(exclude)scripts/devcontainer/lifecycle.sh' \
    ':(exclude)scripts/devcontainer/fresh-common.sh' \
    ':(exclude)scripts/devcontainer/fresh-compose.sh' \
    ':(exclude)scripts/devcontainer/portable_docker.py' \
    ':(exclude)scripts/devcontainer/native_transition_backend.py' \
    ':(exclude)scripts/devcontainer/native_transition_local.py' \
    ':(exclude)scripts/devcontainer/native_transition_binding.py' \
    ':(exclude)scripts/devcontainer/native_transition_lock.py' \
    ':(exclude)scripts/devcontainer/native_transition_approval.py' \
    ':(exclude)scripts/devcontainer/native_transition_consumption.py' \
    ':(exclude)scripts/devcontainer/native_transition_evidence.py' \
    ':(exclude).devcontainer/initialize-portable.py' \
    ':(exclude).devcontainer/portable-operator.sh' \
    ':(exclude)scripts/devcontainer/native-transition-gate-smoke.py' \
    ':(exclude)docs/**' ':(exclude)tests/**' ||
    abort 'candidate contains additional runtime changes requiring independent transition review'
  git -C "$root" show "$new:scripts/init_db.sh" | grep -Fq -- '--portable-6307' ||
    abort 'candidate is missing the bounded migrator'
  git -C "$root" show "$new:scripts/devcontainer/bootstrap-db.sh" | grep -Fq -- '--portable-6307' ||
    abort 'candidate is missing the bounded bootstrap delegation'
  git -C "$root" diff --quiet "$old" "$new" -- \
    compose.yml '.devcontainer/compose*.yml' .devcontainer/Dockerfile.postgres \
    .devcontainer/postgres-init .devcontainer/postgres-ready.sh deploy docker Dockerfile .env.example ||
    abort 'portable infrastructure inputs differ'
  [[ "$(git -C "$root" diff --name-status --no-renames "$old" "$new" -- migrations)" = \
     $'A	migrations/versions/20261221_auth_action_proofs.py' ]] ||
    abort 'portable migration change differs from the reviewed revision'
  printf '%s\n' "PORTABLE_TRANSITION_INSTALLED=$old" "PORTABLE_TRANSITION_CANDIDATE=$new" \
    'PORTABLE_TRANSITION_MIGRATION_FROM=20261203_integration_origins' \
    'PORTABLE_TRANSITION_MIGRATION_TO=20261221_auth_action_proofs' \
    'PORTABLE_TRANSITION_MIGRATION_PHASE_PRESENT=true' \
    'PORTABLE_TRANSITION_SOURCE_CONTRACT=PASS' \
    'PORTABLE_TRANSITION_ACTIVATION_AUTHORIZED=false'
  exit 0
fi
prepared=false
if [[ "${1:-}" = --prepared ]]; then
  shift
  [[ $# = 8 ]] || { usage >&2; exit 2; }
  prepared=true
  provider_id="$7"
  [[ "$provider_id" =~ ^sha256:[a-f0-9]{64}$ ]] || abort 'exact prepared provider image ID required'
  manifest="$8"
else
  [[ $# = 7 ]] || { usage >&2; exit 2; }
  manifest="$7"
fi
fresh_context "$1"
old="$2" new="$3" old_image="$4" new_image="$5" worker_digest="$6"

[[ "$old" =~ ^[a-f0-9]{40}$ && "$new" =~ ^[a-f0-9]{40}$ && "$old" != "$new" &&
   "$old_image" =~ ^sha256:[a-f0-9]{64}$ && "$new_image" =~ ^sha256:[a-f0-9]{64}$ &&
   "$old_image" != "$new_image" && "$worker_digest" =~ ^sha256:[a-f0-9]{64}$ &&
   "$manifest" =~ ^[a-f0-9]{64}$ ]] || abort 'exact and distinct source/image pins required'
git -C "$root" merge-base --is-ancestor "$old" "$new" 2>/dev/null ||
  abort 'candidate must be a known descendant of the installed source'

[[ -d "$state" && ! -L "$state" && "$(realpath -e "$state")" = "$state" &&
   "$(stat -c %u:%a "$state")" = "$(id -u):700" ]] || abort 'private local target required'
receipt() {
  local path="$state/$1"
  [[ -f "$path" && ! -L "$path" && "$(stat -c %u:%a:%h "$path")" = "$(id -u):600:1" &&
     "$(stat -c %s "$path")" -le 4096 ]] || abort 'local target receipt is not private'
  cat -- "$path"
}
[[ "$(receipt install-mode)" = native && "$(receipt installed-source)" = "$old" ]] ||
  abort 'installed local source differs'
port=$(receipt web-port)
check_port "$port"
checkout=$(receipt checkout)
expected_checkout="$old"
if [[ "$prepared" = true ]]; then
  [[ "${KAORI_PORTABLE_PROJECT:-}" = "$project" && "$checkout" = "$root" ]] ||
    abort 'prepared target requires the bound portable checkout'
  bash "$root/scripts/devcontainer/native-transition-check.sh" --source-contract "$old" "$new" >/dev/null
  expected_checkout="$new"
  for marker in upgrade-pending native-restore-pending config-pending worker-recreate-pending portable-editor-rebuild-pending publisher-web-switch.pending publisher-web-switch.verified; do
    [[ ! -e "$state/$marker" && ! -L "$state/$marker" ]] || abort 'prepared target lifecycle marker exists'
  done
fi
[[ "$checkout" = /* && "$(git -C "$checkout" rev-parse --show-toplevel 2>/dev/null)" = "$checkout" &&
   "$(git -C "$checkout" rev-parse HEAD)" = "$expected_checkout" ]] || abort 'installed checkout differs'
git -C "$checkout" diff --quiet && git -C "$checkout" diff --cached --quiet ||
  abort 'installed checkout contains tracked changes'
cluster=$(receipt cluster-id)
[[ "$cluster" =~ ^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$ ]] || abort 'invalid provider receipt'
checkpoint=$(receipt latest-checkpoint)
[[ "$checkpoint" == "$state/backups/checkpoint."* && "${checkpoint#"$state/backups/"}" != */* ]] ||
  abort 'checkpoint does not belong to this target'

service() {
  local name="$1" expected="$2" row
  row=$(docker_local inspect --type container --format \
    '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{.Image}}' \
    "$project-$name-1" 2>/dev/null) || abort 'running source container unavailable'
  [[ "$row" = "$project $name running $expected" ]] || abort 'running source image or service binding differs'
}
verify_prepared_services() {
  local rows service name expected observed reference resolved
  rows=$(docker_local ps --format '{{.Label "com.docker.compose.service"}}' \
    --filter "label=com.docker.compose.project=$project") || abort 'prepared project observation unavailable'
  [[ "$(printf '%s\n' "$rows" | LC_ALL=C sort)" = $'db\nredis' ]] ||
    abort 'prepared project writers are not quiescent'
  for name in workspace automation-worker secret-store; do
    case "$name" in
      workspace) expected="$old_image" ;;
      automation-worker) expected="$worker_digest" ;;
      secret-store) expected="$provider_id" ;;
    esac
    observed=$(docker_local inspect --type container --format \
      '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{.Image}}' \
      "$project-$name-1" 2>/dev/null) || abort 'prepared original service unavailable'
    [[ "$observed" = "$project $name exited $expected" ]] ||
      abort 'prepared original service identity or stopped state differs'
  done
  reference=$(docker_local inspect --type container --format '{{.Config.Image}}' "$project-secret-store-1")
  resolved=$(docker_local image inspect --format '{{.Id}}' "$image")
  [[ "$reference" = "$image" && "$resolved" = "$provider_id" ]] ||
    abort 'prepared provider reference differs from reviewed pinned image'
}

if [[ "$prepared" = true ]]; then
  verify_prepared_services
else
  service workspace "$old_image"
  service native-inventory-publisher "$old_image"
  service automation-worker "$worker_digest"
  service secret-store "${image##*@}"
fi
meta=$(docker_local image inspect --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}' \
  "$new_image" 2>/dev/null) || abort 'candidate image unavailable locally'
[[ "$meta" = "$new_image $new" ]] || abort 'candidate image does not identify the reviewed source'

python3 -I -B "$root/scripts/devcontainer/native_transition_evidence.py" --checkpoint "$checkpoint" \
  --manifest-sha256 "$manifest" --source-project "$project" --source-sha "$old" \
  --cluster-id "$cluster" --web-port "$port" --provider-image "$image"
if [[ "$prepared" = true ]]; then
  echo 'NATIVE_PREPARED_TRANSITION_READBACK=PASS; quiescent original and exact checkpoint/image identities; no deployment authority'
else
  echo 'NATIVE_TRANSITION_READBACK=PASS; required live image bindings and candidate revision; no deployment authority'
fi
