#!/usr/bin/env bash
# Shared local fresh-target context (#5574); not a production installer.
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
source "$root/scripts/devcontainer/cli-presentation.sh"
image='docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9'

abort() {
  printf 'KAORI fresh install: ABORT: %s\n' "$*" >&2
  exit 1
}

fresh_context() {
  project="$1"
  [[ "$project" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ ]] ||
    abort 'select a unique kaori-dev-fresh-* project'
  [[ -z "${KAORI_PORTABLE_PROJECT:-}" || "$project" = "$KAORI_PORTABLE_PROJECT" ]] ||
    abort 'portable operator target differs'
  [[ "$root" != /mnt/[a-zA-Z]/* ]] ||
    abort 'use a separate checkout on the Linux filesystem, not a Windows drive'
  state="$HOME/.kaori-dev/fresh/$project"
}

# Any selected protected credential session with uncertain completion holds
# the target. The native consumer clears it only after verified final proof.
require_no_fresh_credential_hold() {
  local marker
  for marker in fresh-credential-consumer.pending fresh-credential-consumer.session fresh-preinit.consumed.json fresh-preinit.dispatch.json; do
    [[ ! -e "$state/$marker" && ! -L "$state/$marker" ]] ||
      abort 'protected credential consumer reconciliation required; preserve target and independent custody'
  done
}

check_port() {
  [[ "$1" =~ ^[0-9]{4,5}$ && "$1" != 0* ]] ||
    abort 'supply an alternate loopback port (1024-65535, not 5000)'
  (( $1 >= 1024 && $1 <= 65535 )) || abort 'invalid loopback port'
  if [[ "$1" = 5000 && ! "$project" =~ ^kaori-dev-fresh-vscode-[0-9a-f]{16}$ ]]; then
    abort 'port 5000 is reserved for the automatically bound VS Code target'
  fi
}

# Ordinary source refreshes are limited to reviewed application paths.
# An exceptional historical transition must have a committed exact anchor
# and unchanged local infrastructure contracts, except the exact reviewed
# OpenBao observation-only Compose delta below. No migration, provider
# initialization, backup or general configuration authority is granted.
portable_editor_ordinary_diff() {
  git -C "$root" diff --quiet "$1" "$2" -- . \
    ':(exclude)docs/**' ':(exclude)tests/**' ':(exclude).github/**' \
    ':(exclude)app/templates/**' ':(exclude)app/static/js/**' ':(exclude)frontend/**' \
    ':(exclude)app/kubernetes/**' ':(exclude)app/artifact_registry/**' \
    ':(exclude)requirements/base.txt' ':(exclude)requirements/dev.txt' \
    ':(exclude)package.json' ':(exclude)package-lock.json'
}

# #6405/#6307: exact reviewed public-CA/HTTPS observation wiring only.
# Compare complete tree entries (including mode); never allow arbitrary
# changes to the native overlay or any other infrastructure file.
portable_editor_observation_compose_transition() {
  local old_entry="$1" new_entry="$2"
  [[ "$old_entry" = $'100644 blob b9e7c39224dd00cc3203001ff1d7ddbca6fe873d\t.devcontainer/compose.fresh-native.yml' &&
     "$new_entry" = $'100644 blob b40b6df6a155e5c9648fb957a28acb094852c3c7\t.devcontainer/compose.fresh-native.yml' ]]
}

portable_editor_transition_anchor() {
  local installed="$1" current="$2" policy from to extra anchor='' old_entry new_entry
  policy=$(git -C "$root" show "$current:scripts/devcontainer/portable-source-transitions.tsv" 2>/dev/null) ||
    return 1
  while read -r from to extra; do
    [[ -z "$from" || "$from" = \#* ]] && continue
    [[ "$from" =~ ^[a-f0-9]{40}$ && "$to" =~ ^[a-f0-9]{40}$ && -z "$extra" ]] || return 1
    if [[ "$from" = "$installed" ]]; then
      [[ -z "$anchor" ]] || return 1
      anchor="$to"
    fi
  done <<< "$policy"
  [[ -n "$anchor" && "$anchor" != "$installed" ]] || return 1
  git -C "$root" merge-base --is-ancestor "$installed" "$anchor" &&
    git -C "$root" merge-base --is-ancestor "$anchor" "$current" || return 1
  # Only the policy itself may be added after the reviewed implementation
  # anchor, along with the ordinary source-refresh paths.
  git -C "$root" diff --quiet "$anchor" "$current" -- . \
    ':(exclude)scripts/devcontainer/portable-source-transitions.tsv' \
    ':(exclude)docs/**' ':(exclude)tests/**' ':(exclude).github/**' \
    ':(exclude)app/templates/**' ':(exclude)app/static/js/**' ':(exclude)frontend/**' \
    ':(exclude)app/kubernetes/**' ':(exclude)app/artifact_registry/**' \
    ':(exclude)requirements/base.txt' ':(exclude)requirements/dev.txt' \
    ':(exclude)package.json' ':(exclude)package-lock.json' || return 1
  # Compare immutable local storage/provider/adapter inputs, including
  # PostgreSQL assets copied into the already-installed database image.
  git -C "$root" diff --quiet "$installed" "$current" -- \
    compose.yml '.devcontainer/compose*.yml' ':(exclude).devcontainer/compose.fresh-native.yml' .devcontainer/Dockerfile.postgres \
    .devcontainer/postgres-init .devcontainer/postgres-ready.sh \
    .devcontainer/devcontainer.json .devcontainer/portable-operator.sh \
    .devcontainer/initialize-portable.py .env.example docker/entrypoint.sh \
    scripts/devcontainer/fresh-install.sh scripts/devcontainer/bootstrap-db.sh \
    scripts/devcontainer/grant_postgres_runtime.sql scripts/init_db.sh \
    deploy/server/secret-store/prepare-storage-database.sql \
    deploy/server/secret-store/provision-storage-schema.sql \
    deploy/server/secret-store/verify-storage-schema.sql \
    deploy/server/secret-store/verify-storage-transport.sql || return 1
  if ! git -C "$root" diff --quiet "$installed" "$current" -- .devcontainer/compose.fresh-native.yml; then
    old_entry=$(git -C "$root" ls-tree "$installed" -- .devcontainer/compose.fresh-native.yml) || return 1
    new_entry=$(git -C "$root" ls-tree "$current" -- .devcontainer/compose.fresh-native.yml) || return 1
    portable_editor_observation_compose_transition "$old_entry" "$new_entry" || return 1
  fi
  printf '%s\n' "$anchor"
}

portable_editor_source_compatible() {
  local installed="$1" current="$2"
  [[ -n "${KAORI_PORTABLE_PROJECT:-}" && "$KAORI_PORTABLE_PROJECT" = "$project" &&
     "$installed" =~ ^[a-f0-9]{40}$ && "$current" =~ ^[a-f0-9]{40}$ ]] || return 1
  [[ "$installed" = "$current" ]] && return 0
  git -C "$root" merge-base --is-ancestor "$installed" "$current" || return 1
  git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet || return 1
  portable_editor_ordinary_diff "$installed" "$current" ||
    portable_editor_publisher_tooling_only "$installed" "$current" ||
    portable_editor_canonical_inventory_source "$installed" "$current" ||
    portable_editor_transition_anchor "$installed" "$current" >/dev/null
}

# #5257: the exact source-qualified canonical inventory/browser candidate is
# separately bound to the original Development installation. Only this
# reviewed tree plus its own source-gate implementation/tests can use the
# existing exact publisher transition pin. No general app, Dockerfile,
# Compose, dependency, migration or native installation bypass is admitted.
canonical_inventory_transition_anchor() {
  local installed="$1" anchor="$2"
  local reviewed
  [[ "$installed" = a678475c44fcc922bc6ededf592a6e727465bead &&
     "$anchor" =~ ^[a-f0-9]{40}$ ]] || return 1
  # Preserve the previous source-qualified reopen and admit only the exact
  # reviewed recovery tree, not future arbitrary runtime changes.
  for reviewed in cc655e611a23b6ffda62d541a1b495192392d940 87e011145eee332bc635b13c3569ca3daf6623d5 bbeafd5c9b304e12729c6633e5382769d4be6e68 887022927ea41844902fdde05527fb6cd8a94fa6 17fc2ce0fb197025958bab927bd971335d05b61b 08eca50b38aa555e6ec6fb3ff411228e605260e0 93b84531d4a75f5ec447bef140b89dcf58e4d06e 4a5b8e36667bd4cb1126665a757ed0f5b6ba3d1e 36e98f38d8a7005d84bd216385c21d463a8ee5b5 37c2b414a476bba1f77bbdc02f1871be1bb16cd3; do
    if git -C "$root" merge-base --is-ancestor "$reviewed" "$anchor" &&
       git -C "$root" diff --quiet "$reviewed" "$anchor" -- . \
         ':(exclude)scripts/devcontainer/fresh-common.sh' \
         ':(exclude)tests/unit/test_devcontainer_publisher_source_transition.py'; then
      return 0
    fi
  done
  return 1
}

portable_editor_canonical_inventory_source() {
  local installed="$1" candidate="$2" policy from anchor extra
  [[ "$installed" != "$candidate" ]] || return 1
  policy=$(git -C "$root" show "$candidate:scripts/devcontainer/publisher-tooling-transition.tsv" 2>/dev/null) ||
    return 1
  [[ -n "$policy" && "$policy" != *$'\n'* ]] || return 1
  read -r from anchor extra <<< "$policy"
  [[ "$from" = "$installed" && -z "$extra" ]] || return 1
  canonical_inventory_transition_anchor "$installed" "$anchor" &&
    publisher_tooling_source_compatible "$installed" "$candidate"
}

# Publisher staging alone may use an exact reviewed installer-tooling revision.
# The installed source and recovery proof remain the original authority.
publisher_tooling_source_compatible() {
  local installed="$1" candidate="$2" policy from anchor extra path changed
  [[ "$installed" =~ ^[a-f0-9]{40}$ && "$candidate" =~ ^[a-f0-9]{40}$ ]] || return 1
  [[ "$installed" != "$candidate" ]] || return 0
  policy=$(git -C "$root" show "$candidate:scripts/devcontainer/publisher-tooling-transition.tsv" 2>/dev/null) ||
    return 1
  [[ -n "$policy" && "$policy" != *$'\n'* ]] || return 1
  read -r from anchor extra <<< "$policy"
  [[ "$from" = "$installed" && "$anchor" =~ ^[a-f0-9]{40}$ && -z "$extra" ]] || return 1
  git -C "$root" merge-base --is-ancestor "$installed" "$anchor" &&
    git -C "$root" merge-base --is-ancestor "$anchor" "$candidate" || return 1
  git -C "$root" diff --quiet "$anchor" "$candidate" -- . \
    ':(exclude)scripts/devcontainer/publisher-tooling-transition.tsv' || return 1
  # The exact combined #5257 candidate includes the canonical app adapter;
  # keep the general tooling-only allowlist below unchanged.
  if canonical_inventory_transition_anchor "$installed" "$anchor"; then
    return 0
  fi
  changed=$(git -C "$root" diff --name-only --no-renames "$installed" "$anchor") || return 1
  [[ -n "$changed" ]] || return 1
  while IFS= read -r path; do
    case "$path" in
      .devcontainer/initialize-portable.py|.devcontainer/portable-operator.sh|\
      scripts/devcontainer/fresh-common.sh|scripts/devcontainer/lifecycle.sh|scripts/devcontainer/local-recovery-bootstrap.sh|\
      scripts/devcontainer/inventory_enrollment_candidate.py|scripts/devcontainer/inventory_enrollment_decision.py|\
      scripts/devcontainer/inventory_enrollment_intake.py|scripts/devcontainer/inventory_publisher_identity.py|\
      scripts/devcontainer/inventory_publisher_deployment_review.py|scripts/devcontainer/inventory_publisher_handoff.py|scripts/devcontainer/inventory_publisher_activation.py|\
      scripts/devcontainer/publisher-tooling-transition.tsv|deploy/server/secret-store/INVENTORY_PUBLISHER.md|\
      tests/unit/test_devcontainer_publisher_deployment_review.py|tests/unit/test_devcontainer_inventory_publisher_handoff.py|tests/unit/test_devcontainer_publisher_activation.py|tests/unit/test_devcontainer_inventory_publisher_identity.py|\
      tests/unit/test_devcontainer_inventory_enrollment_candidate.py|\
      tests/unit/test_devcontainer_inventory_enrollment_decision.py|\
      tests/unit/test_devcontainer_inventory_enrollment_intake.py|\
      tests/unit/test_devcontainer_publisher_source_transition.py|\
      app/infrastructure_automation/ssh_import_review.py|scripts/devcontainer/ssh_import_handoff.py|\
      tests/unit/test_ssh_import_broker_handoff.py|scripts/devcontainer/fresh-compose.sh|\
      scripts/devcontainer/portable_docker.py|scripts/devcontainer/inventory_editor_material.py|\
      scripts/devcontainer/inventory_editor_overlap_observation.py|scripts/devcontainer/inventory_editor_launch.py|\
      scripts/devcontainer/inventory_editor_browser_bridge.py|scripts/devcontainer/inventory_editor_browser_pipe.py|\
      tests/unit/test_editor_inventory_browser_bridge.py|tests/unit/test_editor_inventory_launch.py|\
      scripts/server_database_boundary.py|tests/unit/test_native_checkpoint_contract.py|\
      tests/unit/test_devcontainer_portable_adapter.py|tests/unit/test_editor_inventory_material.py|\
      tests/unit/test_publisher_web_overlap_observation.py|tests/contracts/release/test_server_postgres_role_boundary_contract.py|\
      tests/integrations/test_inventory_review_transaction_5257.py) ;;
      *) return 1 ;;
    esac
  done <<< "$changed"
}

# This never admits runtime source, migrations, Compose, Dockerfile or
# dependency changes. The reviewed publisher tooling can reopen the existing
# mutable editor without building the application image again.
portable_editor_publisher_tooling_only() {
  local installed="$1" candidate="$2" changed path
  [[ "$installed" != "$candidate" ]] || return 1
  publisher_tooling_source_compatible "$installed" "$candidate" || return 1
  changed=$(git -C "$root" diff --name-only --no-renames "$installed" "$candidate") || return 1
  [[ -n "$changed" ]] || return 1
  while IFS= read -r path; do
    case "$path" in
      scripts/devcontainer/*|scripts/server_database_boundary.py|.devcontainer/initialize-portable.py|.devcontainer/portable-operator.sh|deploy/server/secret-store/INVENTORY_PUBLISHER.md|tests/*) ;;
      *) return 1 ;;
    esac
  done <<< "$changed"
}

# Only source-refresh evidence, not a backup, migration or installation
# receipt. Bind it to the original installation and the verified source.
portable_editor_baseline() {
  local installed="$1" current="$2" recorded_installed recorded_source extra
  local receipt="$state/portable-editor-source"
  portable_editor_source_compatible "$installed" "$current" || return 1
  if [[ -e "$receipt" || -L "$receipt" ]]; then
    [[ -f "$receipt" && ! -L "$receipt" &&
       "$(stat -c %u:%a:%h "$receipt")" = "$(id -u):600:1" ]] ||
      abort 'unsafe portable editor source receipt'
    read -r recorded_installed recorded_source extra < "$receipt" ||
      abort 'invalid portable editor source receipt'
    [[ "$recorded_installed" = "$installed" && -z "$extra" ]] &&
      portable_editor_source_compatible "$installed" "$recorded_source" ||
      abort 'portable editor source receipt differs from installed authority'
    printf '%s\n' "$recorded_source"
  else
    printf '%s\n' "$installed"
  fi
}

portable_editor_diff_required() {
  local installed="$1" current="$2" baseline current_anchor baseline_anchor
  shift 2
  portable_editor_source_compatible "$installed" "$current" || return 1
  baseline=$(portable_editor_baseline "$installed" "$current") ||
    abort 'portable editor source baseline unavailable'
  if portable_editor_publisher_tooling_only "$installed" "$current" ||
     portable_editor_canonical_inventory_source "$installed" "$current"; then
    # The exact canonical transition admits only the reviewed tree. Evaluate
    # changed application/dependency paths against the actual prior baseline;
    # preserve the original dependency image when dependency inputs match.
    if git -C "$root" diff --quiet "$baseline" "$current" -- "$@"; then
      return 1
    else
      [[ $? = 1 ]] || abort 'portable tooling source comparison failed'
      return 0
    fi
  fi
  # Each newly reviewed historical anchor requires its own rebuild.
  # A receipt for an earlier anchor must not suppress that rebuild.
  if ! portable_editor_ordinary_diff "$installed" "$current"; then
    current_anchor=$(portable_editor_transition_anchor "$installed" "$current") ||
      abort 'historical source transition is not approved'
    if [[ "$baseline" = "$installed" ]] ||
       portable_editor_ordinary_diff "$installed" "$baseline"; then
      return 0
    fi
    baseline_anchor=$(portable_editor_transition_anchor "$installed" "$baseline") ||
      abort 'historical editor baseline is not approved'
    if [[ "$baseline_anchor" != "$current_anchor" ]]; then
      git -C "$root" merge-base --is-ancestor "$baseline" "$current" ||
        abort 'reviewed historical transition must advance the editor baseline'
      return 0
    fi
  fi
  if git -C "$root" diff --quiet "$baseline" "$current" -- "$@"; then
    return 1
  else
    [[ $? = 1 ]] || abort 'portable source comparison failed'
    return 0
  fi
}

portable_editor_refresh_required() {
  portable_editor_diff_required "$@" app/templates app/static/js frontend app/kubernetes app/artifact_registry \
    requirements/base.txt requirements/dev.txt package.json package-lock.json
}

portable_editor_rebuild_required() {
  portable_editor_diff_required "$@" requirements/base.txt requirements/dev.txt
}

# Private, exact pending evidence prevents automatic replay of a partially
# replaced application runtime. It is never used to admit schema changes.
require_portable_rebuild_pending() {
  local receipt="$state/portable-editor-rebuild-pending"
  [[ -n "${KAORI_PORTABLE_PROJECT:-}" && "$KAORI_PORTABLE_PROJECT" = "$project" &&
     -f "$receipt" && ! -L "$receipt" &&
     "$(stat -c %u:%a:%h "$receipt")" = "$(id -u):600:1" ]] &&
    cmp -s "$receipt" <(printf '%s %s\n' "$installed_sha" "$source_sha") ||
    abort 'invalid portable dependency rebuild receipt; preserve target'
}

begin_portable_rebuild() {
  local temporary
  temporary=$(mktemp "$state/.portable-editor-rebuild.XXXXXXXX")
  printf '%s %s\n' "$installed_sha" "$source_sha" > "$temporary"
  chmod 0600 "$temporary"
  ln -- "$temporary" "$state/portable-editor-rebuild-pending" ||
    abort 'portable dependency rebuild already pending; preserve target'
  rm -- "$temporary"
}

record_portable_editor_source() {
  local installed="$1" current="$2" temporary
  portable_editor_source_compatible "$installed" "$current" ||
    abort 'portable editor source is not compatible'
  [[ "$(git -C "$root" rev-parse HEAD)" = "$current" ]] &&
    git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
    abort 'checkout changed during portable editor refresh'
  # Validate any existing receipt before replacement.
  if portable_editor_refresh_required "$installed" "$current"; then :; fi
  temporary=$(mktemp "$state/.portable-editor-source.XXXXXXXX")
  printf '%s %s\n' "$installed" "$current" > "$temporary"
  chmod 0600 "$temporary"
  mv -T -- "$temporary" "$state/portable-editor-source"
}

# Common read-only target identity guard. A receipt proves local target binding,
# not runtime readiness; callers still own source, cluster and lifecycle checks.
require_native_target() {
  local receipt mode
  [[ -d "$state" && ! -L "$state" &&
     "$(stat -c %u:%a "$state")" = "$(id -u):700" ]] ||
    abort 'private native target state unavailable'
  for receipt in checkout install-mode web-port; do
    [[ -f "$state/$receipt" && ! -L "$state/$receipt" &&
       "$(stat -c %u:%a:%h "$state/$receipt")" = "$(id -u):600:1" ]] ||
      abort "invalid native target receipt: $receipt"
  done
  [[ "$(cat "$state/checkout")" = "$root" ]] ||
    abort 'target belongs to another checkout'
  mode=$(cat "$state/install-mode")
  [[ "$mode" = native || "$mode" = native-recovery ]] ||
    abort 'legacy ENV Compose target retired; native target required'
  check_port "$(cat "$state/web-port")"
}

# Fresh native PostgreSQL roots never live in the application checkout.
# Older installed targets must retain their original source/layout; do not
# silently import, copy or recreate their credentials on this candidate.
require_native_db_credentials() {
  local directory="$state/postgres-credentials" asset
  [[ -d "$directory" && ! -L "$directory" &&
     "$(stat -c %u:%a "$directory")" = "$(id -u):700" ]] ||
    abort 'private native PostgreSQL credential directory unavailable; preserve original source and state'
  for asset in postgres-bootstrap.env postgres-migrate.env; do
    [[ ! -e "$root/secrets/devcontainer/$asset" && ! -L "$root/secrets/devcontainer/$asset" ]] ||
      abort 'unexpected checkout-local PostgreSQL credential; preserve original source and state'
    [[ -f "$directory/$asset" && ! -L "$directory/$asset" && -s "$directory/$asset" &&
       "$(stat -c %u:%a:%h "$directory/$asset")" = "$(id -u):600:1" ]] ||
      abort 'invalid private native PostgreSQL credential custody'
  done
}

# Never inherit current project/database/runtime selectors from another
# checkout. Preserve only Docker connectivity and host execution context.
docker_local() {
  local -a vars=("PATH=$PATH" "HOME=$HOME")
  local key
  for key in DOCKER_HOST DOCKER_CONTEXT DOCKER_CONFIG DOCKER_TLS_VERIFY \
    DOCKER_CERT_PATH XDG_RUNTIME_DIR SSH_AUTH_SOCK WSL_INTEROP WSL_DISTRO_NAME TERM \
    KAORI_FRESH_PROJECT KAORI_FRESH_WEB_PORT KAORI_FRESH_DB_ENV_FILE \
    KAORI_FRESH_PG_TLS_DIR KAORI_FRESH_PUBLIC_CA_FILE KAORI_FRESH_FRONTEND_DIR KAORI_FRESH_NATIVE_DIR KAORI_SECRET_STORE_IMAGE \
    KAORI_SECRET_STORE_ENV_FILE KAORI_SECRET_STORE_CONFIG_DIR KAORI_SECRET_STORE_AUDIT_DIR \
    KAORI_MANAGED_ISSUER_JOB_IMAGE KAORI_MANAGED_ISSUER_AUTHORITY_VOLUME \
    KAORI_PORTABLE_PROJECT KAORI_PORTABLE_SOURCE KAORI_PORTABLE_HOST_ROOT KAORI_PORTABLE_WSL_DISTRO KAORI_PORTABLE_EDITOR KAORI_PORTABLE_PUBLISHER_PLAN KAORI_PORTABLE_PUBLISHER_SWITCH KAORI_PORTABLE_PUBLISHER_ACTIVATION KAORI_PORTABLE_NATIVE_TRANSITION_IMAGE KAORI_PORTABLE_PENDING_PUBLICATION
  do
    if [[ -v "$key" ]]; then vars+=("$key=${!key}"); fi
  done
  if [[ -n "${KAORI_PORTABLE_PROJECT:-}" ]]; then
    env -i "${vars[@]}" python3 -I "$root/scripts/devcontainer/portable_docker.py" "$@"
  else
    env -i "${vars[@]}" docker "$@"
  fi
}


# The local native target uses the same independently generated Redis
# service authority as the server. A recovery re-delivers the exact
# protected scope before Redis starts; partial delivery is not replayable.
prepare_local_redis() {
  local selector="$1"
  python3 -I - "$state" "$selector" <<'PY' || abort 'Redis service material delivery failed'
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from urllib.parse import unquote, urlsplit


def require(condition):
    if not condition:
        raise ValueError()


def private(info, *, empty=False):
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)
    require(info.st_size == 0 if empty else 0 < info.st_size <= 8192)


try:
    target = Path(sys.argv[1])
    directory = target / 'redis'
    env_file = directory / 'redis.env'
    acl = directory / 'users.acl'
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700 and not os.path.lexists(acl))
    fd = os.open(env_file, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'w', encoding='ascii') as stream:
        private(os.fstat(stream.fileno()), empty=True)
        selector = sys.argv[2]
        if selector == 'fresh':
            password = secrets.token_hex(32)
        else:
            fd = os.open(target / 'startup/redis-clients.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'r', encoding='utf-8') as source:
                private(os.fstat(source.fileno()))
                envelope = json.load(source)
            require(set(envelope) == {'version', 'material'} and type(envelope['version']) is int)
            require(str(envelope['version']) == selector and 1 <= envelope['version'] <= 2147483647)
            material = envelope['material']
            indices = {'REDIS_URL': 0, 'CELERY_BROKER_URL': 1, 'RATELIMIT_STORAGE_URI': 2, 'CELERY_RESULT_BACKEND': 3}
            require(set(material) == {'schema', *indices}
                    and material['schema'] == 'kaori.secrets.kv2.redis_client_connections.v1')
            password = None
            for name, index in indices.items():
                url = urlsplit(material[name])
                candidate = unquote(url.password or '')
                require(url.scheme == 'redis' and url.hostname == 'redis' and url.port == 6379
                        and url.path == f'/{index}' and url.username == '' and not url.query and not url.fragment)
                require(password is None or candidate == password)
                password = candidate
        require(isinstance(password, str) and re.fullmatch(r'[A-Za-z0-9_-]{32,256}', password))
        stream.write('REDIS_PASSWORD=' + password + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    restricted_acl = ''
    auth_file = directory / 'inventory-authentication-budget.json'
    if os.path.lexists(auth_file):
        fd = os.open(auth_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'r', encoding='ascii') as source:
            private(os.fstat(source.fileno()))
            auth = json.load(source)
        require(type(auth) is dict and set(auth) == {'schema', 'budget_key', 'password'}
                and auth['schema'] == 'kaori.login_budget.redis_acl.v1')
        require(all(type(auth[key]) is str and re.fullmatch(r'[a-f0-9]{64}', auth[key])
                    for key in ('budget_key', 'password')))
        require(auth['password'] not in (password, auth['budget_key']))
        budget = bytes.fromhex(auth['budget_key'])
        patterns = []
        for kind in ('identity', 'origin-identity'):
            prefix = f'kaori:login-{kind}:'
            namespace = hmac.digest(budget, (prefix + 'namespace:v1').encode(), 'sha256').hex()[:24]
            namespace_prefix = f'~{prefix}v1:{namespace}:'
            patterns.extend((namespace_prefix + '[0-3]' + '[0-9a-f]' * 4,
                             namespace_prefix + 'qualification-probe'))
        restricted_acl = (
            'user kaori_inventory_authentication_budget on #'
            + hashlib.sha256(auth['password'].encode()).hexdigest()
            + ' ' + ' '.join(patterns) + ' -@all +select|2 +eval +get +set +incr +ttl +acl|whoami\n'
        )
        startup = target / 'startup'
        info = startup.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and not stat.S_IMODE(info.st_mode) & 0o022)
        overlap_version = 1 if selector == 'fresh' else int(selector)
        fd = os.open(startup / 'login-budget-overlap.json',
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            json.dump({'version': overlap_version, 'material': {
                'schema': 'kaori.login_budget.overlap.v1', 'budget_key': auth['budget_key'],
            }}, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
    fd = os.open(acl, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as stream:
        stream.write('user default on #' + hashlib.sha256(password.encode()).hexdigest() + ' ~* &* +@all\n')
        stream.write(restricted_acl)
        stream.flush()
        os.fsync(stream.fileno())
except Exception:
    raise SystemExit('ABORT: private Redis service material not delivered; preserve target.') from None
PY
  docker_local run --rm --network none --user 0 --entrypoint sh \
    --mount "type=bind,source=$state/redis,target=/material" redis:7-alpine \
    -ec 'chown "$(id -u redis):$(id -g redis)" /material/users.acl'
}

verify_local_redis() {
  "${compose[@]}" exec -T redis sh -ec '
    test -n "$REDIS_PASSWORD"
    test "$(REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --raw ping)" = PONG
    unauth=$(env -u REDISCLI_AUTH redis-cli --raw ping 2>/dev/null || true)
    case "$unauth" in NOAUTH*) ;; *) exit 1 ;; esac
    wrong=$(REDISCLI_AUTH=invalid-local-probe redis-cli --raw ping 2>/dev/null || true)
    case "$wrong" in NOAUTH*|WRONGPASS*) ;; *) exit 1 ;; esac
  ' || abort 'authenticated Redis positive/negative checks failed'
  cli_evidence 'Redis authentication verified' 'NATIVE_REDIS_AUTHENTICATION=PASS'
}

prepare_frontend() {
  # The existing workspace initialization owns the shared dependency volume.
  # Wait for its ownership handoff before running the non-root builder.
  local ready=false
  for _ in {1..30}; do
    if "${compose[@]}" exec -T -u vscode workspace test -w /workspace/kaori/node_modules; then
      ready=true
      break
    fi
    sleep 2
  done
  [[ "$ready" = true ]] || abort 'frontend dependency volume is not writable by vscode'
  "${compose[@]}" run --rm --no-deps frontend-assets
  # Verify from the serving runtime, not merely the builder.
  "${compose[@]}" exec -T -u vscode workspace test -s /workspace/kaori/app/static/css/output.css
  "${compose[@]}" exec -T -u vscode workspace test -s /workspace/kaori/app/static/vendor/manifest.json
  git -C "$root" diff --quiet -- app/static/css app/static/vendor app/static/fonts ||
    abort 'frontend preparation changed tracked source; inspect rather than reset'
  cli_evidence 'Application assets prepared' 'FRONTEND_ASSETS=PASS'
}

# Observe worker replies before Beat is permitted to start.
bundle_automation_container() {
  docker_local ps -q --no-trunc --filter "label=com.docker.compose.project=$project" \
    --filter 'label=com.docker.compose.service=automation-worker'
}

verify_worker_replies() {
  local automation_id hostname
  local -a args=()
  automation_id=$(bundle_automation_container) || abort 'cannot inspect automation worker'
  if [[ -n "$automation_id" ]]; then
    [[ "$automation_id" =~ ^[a-f0-9]{64}$ ]] || abort 'ambiguous automation worker state'
    hostname=$(docker_local inspect --format '{{.Config.Hostname}}' "$automation_id") ||
      abort 'automation worker identity unavailable'
    [[ "$hostname" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]{0,62}$ ]] || abort 'invalid automation worker hostname'
    args=("automation@$hostname")
  fi
  bash "$root/scripts/devcontainer/fresh-compose.sh" "$project" exec -T -u vscode workspace \
    python -m scripts.devcontainer.worker_readiness "${args[@]}"
}

# Observe the complete running runtime without activation.
verify_workers() {
  local running_beat
  verify_worker_replies
  running_beat=$(bash "$root/scripts/devcontainer/fresh-compose.sh" "$project" ps --status running --services beat)
  [[ "$running_beat" = beat ]] || abort 'Beat container is not running'
  cli_evidence 'Task scheduler verified' 'BEAT_CONTAINER=PASS'
}
