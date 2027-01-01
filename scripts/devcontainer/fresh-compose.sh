#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"
[[ $# -ge 2 ]] || abort 'usage: fresh-compose.sh PROJECT COMPOSE_ARGUMENTS...'
fresh_context "$1"
shift
require_native_target
require_native_db_credentials
# The runtime asset cache belongs only to this target, outside the checkout.
# Refuse symlinks; Docker must not silently create root-owned bind sources.
for directory in "$state/frontend" "$state/frontend/vendor" "$state/frontend/fonts"; do
  [[ ! -L "$directory" ]] || abort 'frontend runtime directory must not be a symlink'
  mkdir -p -m 0700 "$directory"
  [[ -d "$directory" && "$(stat -c %u "$directory")" = "$(id -u)" ]] ||
    abort 'frontend runtime directory must belong to the target operator'
done
port=$(cat "$state/web-port")
[[ -f "$root/.env" && ! -L "$root/.env" ]] || abort 'canonical local ENV missing'
# Internal portable editor projection is sanitized inside the operator.
# Never inherit the internal projection flag from the caller.
unset KAORI_PORTABLE_EDITOR
if [[ "$1" = editor-config || "$1" = editor-config-readback ]]; then
  for marker in "$state/publisher-web-switch.pending" "$state/publisher-web-switch.verified" "$state/publisher-editor-return.pending"; do
    [[ ! -e "$marker" && ! -L "$marker" ]] || abort 'preserve separately managed publisher workspace'
  done
  [[ $# = 1 && -n "${KAORI_PORTABLE_PROJECT:-}" ]] || abort 'portable editor projection requires operator'
  if [[ "$1" = editor-config-readback ]]; then
    [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
       "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
      flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for editor readback'
    export KAORI_PORTABLE_EDITOR=2
  else
    export KAORI_PORTABLE_EDITOR=1
  fi
  set -- config --no-env-resolution --format json
fi
unset KAORI_PORTABLE_PUBLISHER_PLAN KAORI_PORTABLE_PUBLISHER_SWITCH KAORI_PORTABLE_PUBLISHER_ACTIVATION
unset KAORI_PORTABLE_NATIVE_TRANSITION_IMAGE KAORI_PORTABLE_PENDING_PUBLICATION
if [[ "$1" = native-transition-image ]]; then
  [[ $# = 7 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     ( "$2" = migrate || "$2" = workspace ) && "$3" =~ ^sha256:[a-f0-9]{64}$ &&
     "$4" =~ ^[a-f0-9]{40}$ && "$5" =~ ^[a-f0-9-]{36}$ && "$6" =~ ^[a-f0-9]{64}$ && ( "$7" = signed || "$7" = local-dev ) ]] ||
    abort 'exact portable transition phase, image, source and operation required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for native transition'
  [[ "$(git -C "$root" rev-parse HEAD)" = "$4" ]] &&
    git -C "$root" diff --quiet && git -C "$root" diff --cached --quiet ||
    abort 'native transition source drift'
  [[ -f "$state/latest-checkpoint" && ! -L "$state/latest-checkpoint" ]] || abort "missing native transition checkpoint"
  checkpoint=$(cat "$state/latest-checkpoint")
  [[ "$checkpoint" == "$state/backups/checkpoint."* && "${checkpoint#"$state/backups/"}" != */* ]] ||
    abort "checkpoint does not belong to target"
  manifest_pin=$(sha256sum -- "$checkpoint/SHA256SUMS")
  python3 -I -B "$root/scripts/devcontainer/native_transition_evidence.py" \
    --verify-transition-state "$state" --operation "$5" --approval-sha256 "$6" \
    --candidate-sha "$4" --authority-kind "$7" --checkpoint "$checkpoint" --manifest-sha256 "${manifest_pin%% *}" \
    --source-project "$project" --source-sha "$(cat "$state/installed-source")" \
    --cluster-id "$(cat "$state/cluster-id")" --web-port "$port" --provider-image "$image"
  export KAORI_PORTABLE_NATIVE_TRANSITION_IMAGE="$2 $3 $4"
  set -- config --quiet
fi
if [[ "$1" = publisher-activation ]]; then
  [[ $# = 7 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     ( "$2" = plan || "$2" = apply ) && "$3" =~ ^sha256:[a-f0-9]{64}$ &&
     "$4" =~ ^[a-f0-9]{40}$ && "$5" =~ ^[a-f0-9]{40}$ &&
     "$6" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     "$7" =~ ^[a-f0-9]{64}$ ]] || abort 'exact bound publisher activation required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for publisher activation'
  export KAORI_PORTABLE_PUBLISHER_ACTIVATION="$2 $3 $4 $5 $6 $7"
  set -- config --quiet
fi
if [[ "$1" = publisher-canonical-review ]]; then
  [[ $# = 7 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     "$2" =~ ^sha256:[a-f0-9]{64}$ && "$3" =~ ^[a-f0-9]{40}$ &&
     "$4" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     "$5" =~ ^sha256:[a-f0-9]{64}$ && "$6" =~ ^[a-f0-9]{40}$ && "$7" =~ ^[a-f0-9]{64}$ ]] ||
    abort 'exact bound signed canonical publisher review required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for canonical review'
  export KAORI_PORTABLE_PENDING_PUBLICATION="canonical $2 $3 $4 $5 $6 $7"
  set -- config --quiet
fi
if [[ "$1" = publisher-canonical-recovery ]]; then
  [[ $# = 9 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     "$2" =~ ^sha256:[a-f0-9]{64}$ && "$3" =~ ^[a-f0-9]{40}$ &&
     "$4" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     "$5" =~ ^sha256:[a-f0-9]{64}$ && "$6" =~ ^[a-f0-9]{40}$ && "$7" =~ ^[a-f0-9]{64}$ &&
     "$8" =~ ^sha256:[a-f0-9]{64}$ && "$9" =~ ^[a-f0-9]{40}$ ]] ||
    abort 'exact bound canonical failed-attempt recovery required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for canonical recovery'
  export KAORI_PORTABLE_PENDING_PUBLICATION="canonical-recovery $2 $3 $4 $5 $6 $7 $8 $9"
  set -- config --quiet
fi
if [[ "$1" = publisher-exclusive-review ]]; then
  [[ $# = 6 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     "$2" =~ ^sha256:[a-f0-9]{64}$ && "$3" =~ ^[a-f0-9]{40}$ &&
     "$4" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     "$5" =~ ^sha256:[a-f0-9]{64}$ && "$6" =~ ^[a-f0-9]{40}$ ]] ||
    abort 'exact bound exclusive publisher review required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for exclusive review'
  export KAORI_PORTABLE_PENDING_PUBLICATION="exclusive $2 $3 $4 $5 $6"
  set -- config --quiet
fi
if [[ "$1" = publisher-pending-activation ]]; then
  [[ $# = 5 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     ( "$2" = plan || "$2" = apply ) && "$3" =~ ^sha256:[a-f0-9]{64}$ &&
     "$4" =~ ^[a-f0-9]{40}$ && "$5" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    abort 'exact bound pending publisher activation required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for pending activation'
  export KAORI_PORTABLE_PENDING_PUBLICATION="$2 $3 $4 $5"
  set -- config --quiet
fi
if [[ "$1" = publisher-workspace-switch ]]; then
  [[ $# = 3 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" && "$2" =~ ^sha256:[a-f0-9]{64}$ &&
     "$3" =~ ^[a-f0-9]{40}$ ]] || abort 'bound portable operator and exact image/source required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for publisher workspace switch'
  export KAORI_PORTABLE_PUBLISHER_SWITCH="$2:$3"
  set -- up -d --no-deps --no-build --pull never --force-recreate workspace
fi
if [[ "$1" = publisher-workspace-plan ]]; then
  [[ $# = 2 && -n "${KAORI_PORTABLE_PROJECT:-}" && "$2" =~ ^sha256:[a-f0-9]{64}$ ]] ||
    abort 'bound portable operator and exact image required'
  export KAORI_PORTABLE_PUBLISHER_PLAN="$2"
  set -- config --no-env-resolution --format json
fi
# Guard the two new pipe-only consumers against use on an existing target.
# The controller supplies inherited global and target locks, never a terminal.
require_native_installer_pipe() {
  [[ "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ &&
     "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     "$1" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ &&
     -p /dev/stdin && ! -t 0 ]] || abort 'bound protected installer pipe required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required'
  [[ ! -e "$state/installed-source" && ! -L "$state/installed-source" &&
     -f "$state/native-schema-ready" && ! -L "$state/native-schema-ready" &&
     "$(cat "$state/native-schema-ready")" = "$(git -C "$root" rev-parse HEAD) $1" ]] ||
    abort 'exact virgin native schema required'
}
if [[ "$1" = native-admin-bootstrap ]]; then
  [[ $# = 2 ]] || abort 'exact native administrator cluster required'
  require_native_installer_pipe "$2"
  set -- exec -T -u vscode -e KAORI_NATIVE_FRESH_BOOTSTRAP=1 workspace flask --app run:app bootstrap-admin --protected-installer-stdin
fi
# Recovery operator overlay is selected only for exact bootstrap actions.
# Ordinary editor projections, lifecycle starts and service builds never load it.
recovery_overlay=()
if [[ "$1" = local-recovery-bootstrap ]]; then
  [[ $# = 3 && "$3" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    abort 'exact recovery bootstrap action and cluster required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for recovery bootstrap'
  recovery_overlay=(-f "$root/scripts/devcontainer/recovery-operator.compose.yml")
  tty_args=()
  case "$2" in
    enroll-installer-stdin) tty_args=(-T) ;;
    verify-install-recovery-stdin) require_native_installer_pipe "$3"; tty_args=(-T) ;;
    verify-install-recovery) [[ -t 0 && -t 1 ]] || abort 'private recovery terminal required' ;;
    *) abort 'unsupported local recovery action' ;;
  esac
  [[ ! -e "$state/installed-source" && ! -L "$state/installed-source" && -f "$state/native-schema-ready" &&
     ! -L "$state/native-schema-ready" ]] || abort 'fresh local bootstrap required for recovery enrollment'
  set -- run --rm --no-deps --pull never "${tty_args[@]}" native-local-recovery-operator "$2" "$3"
fi
managed_issuer_runtime=false
if [[ "$1" = managed-issuer-runtime ]]; then
  [[ $# = 3 && "${KAORI_PORTABLE_PROJECT:-}" = "$project" &&
     "$2" =~ ^sha256:[a-f0-9]{64}$ && ( "$3" = config || "$3" = start ) ]] ||
    abort 'exact managed issuer installer image and operation required'
  [[ "$(readlink -- "/proc/$$/fd/8")" = "$HOME/.kaori-dev/fresh/lifecycle.lock" &&
     "$(readlink -- "/proc/$$/fd/9")" = "$state/lifecycle.lock" ]] &&
    flock -n 8 && flock -n 9 || abort 'bound lifecycle locks required for managed issuer runtime'
  export KAORI_MANAGED_ISSUER_JOB_IMAGE="$2"
  export KAORI_MANAGED_ISSUER_AUTHORITY_VOLUME="$project-issuer-authority"
  managed_issuer_runtime=true
  if [[ "$3" = config ]]; then set -- config --quiet
  else set -- up -d --no-deps native-issuer-owner-proxy native-issuer-checker-proxy native-issuer-possession-proxy
  fi
fi
# Reject Compose global flags that could escape the reviewed target.
case "$1" in
  ps|exec|logs|config|up|stop|restart|run|start) ;;
  automation-build)
    [[ $# = 1 && -n "${KAORI_PORTABLE_PROJECT:-}" ]] ||
      abort 'portable automation build requires the bound operator'
    set -- build automation-worker
    ;;
  editor-build)
    [[ $# = 1 && -n "${KAORI_PORTABLE_PROJECT:-}" ]] ||
      abort 'portable editor build requires the bound operator'
    set -- build workspace inventory-worker registry-security-worker maintenance-worker runtime-worker \
      validation-worker analytics-worker reports-worker forecasting-worker resolver-execution-worker \
      resolver-maintenance-worker beat automation-worker
    ;;
  build)
    [[ $# = 1 && -n "${KAORI_PORTABLE_PROJECT:-}" ]] ||
      abort 'portable image prebuild accepts no additional arguments'
    ;;
  *) abort 'use a target-scoped command; no global flags or destructive teardown' ;;
esac
if [[ "$1" = config && "${KAORI_PORTABLE_EDITOR:-}" != 1 && "${KAORI_PORTABLE_EDITOR:-}" != 2 && -z "${KAORI_PORTABLE_PUBLISHER_PLAN:-}" && ( $# -ne 2 || "$2" != --quiet ) ]]; then
  abort 'config is allowed only with --quiet; resolved ENV contains credentials'
fi
# Global target flags are excluded by the command allowlist. Only inspect
# Compose-level mutation flags here; psql -v/-f and other exec arguments
# belong to the container command, not the host Compose CLI.
if [[ "$1" = up || "$1" = run ]]; then
  for argument in "$@"; do
    case "$argument" in
      --remove-orphans|--renew-anon-volumes)
        abort 'destructive Compose option refused' ;;
    esac
  done
fi

profile=()
if [[ "$1" = ps || "$1" = logs || "$1" = exec || "$1" = build ]]; then
  profile=(--profile operator-bootstrap)
elif [[ "$1" = stop || "$1" = restart || "$1" = start ]]; then
  for argument in "$@"; do
    if [[ "$argument" = secret-store || "$argument" = native-registration-proxy || "$argument" = native-checkpoint-proxy ]]; then
      profile=(--profile operator-bootstrap)
      break
    fi
  done
fi

# Keep this consumer opt-in even when inspecting or building the normal fleet.
if [[ "$1" = ps || "$1" = logs || "$1" = stop || "$1" = restart || "$1" = start || "$1" = exec ]]; then
  for argument in "$@"; do
    if [[ "$argument" = automation-worker ]]; then
      profile=(--profile local-automation)
      break
    fi
  done
fi

managed_issuer_runtime_overlay=()
if [[ "$managed_issuer_runtime" = true ]]; then
  managed_issuer_runtime_overlay=(-f "$root/.devcontainer/compose.managed-issuer.yml")
  profile=(--profile managed-issuer)
fi
managed_issuer_prepare_overlay=()
managed_issuer_marker="$state/managed-issuer-prepared-source"
if [[ "$managed_issuer_runtime" != true && ( -e "$managed_issuer_marker" || -L "$managed_issuer_marker" ) ]]; then
  [[ -f "$managed_issuer_marker" && ! -L "$managed_issuer_marker" &&
     "$(cat "$managed_issuer_marker")" =~ ^[a-f0-9]{40}$ &&
     "$(cat "$managed_issuer_marker")" = "$(cat "$state/prepared-source")" &&
     "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
    abort 'managed issuer preparation binding changed; preserve target'
  managed_issuer_prepare_overlay=(-f "$root/.devcontainer/compose.managed-issuer-prepare.yml")
fi

KAORI_FRESH_NATIVE_DIR="$state/startup" \
KAORI_FRESH_PROJECT="$project" \
KAORI_FRESH_WEB_PORT="$port" \
KAORI_FRESH_DB_ENV_FILE="$state/postgres-secret-store.env" \
KAORI_FRESH_PG_TLS_DIR="$state/pg-tls" \
KAORI_FRESH_PUBLIC_CA_FILE="$state/public-ca.crt" \
KAORI_FRESH_FRONTEND_DIR="$state/frontend" \
KAORI_SECRET_STORE_IMAGE="$image" \
KAORI_SECRET_STORE_ENV_FILE="$state/secret-store.env" \
KAORI_SECRET_STORE_CONFIG_DIR="$state/config" \
KAORI_SECRET_STORE_AUDIT_DIR="$state/audit" \
docker_local compose --project-directory "$root" --env-file "$root/.env" \
  --project-name "$project" \
  -f "$root/compose.yml" \
  -f "$root/.devcontainer/compose.devcontainer.yml" \
  -f "$root/secrets/devcontainer/compose.host-overrides.yml" \
  -f "$root/.devcontainer/compose.secret-store.yml" \
  -f "$root/.devcontainer/compose.fresh-openbao.yml" \
  -f "$root/.devcontainer/compose.fresh-native.yml" \
  "${recovery_overlay[@]}" "${managed_issuer_prepare_overlay[@]}" "${managed_issuer_runtime_overlay[@]}" "${profile[@]}" "$@"
