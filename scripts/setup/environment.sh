#!/usr/bin/env bash
# Environment selection/presentation only. Existing lifecycle adapters mutate.
set +x
set -Eeuo pipefail
umask 077
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
source "$root/scripts/devcontainer/cli-presentation.sh"
abort() { printf 'ABORT: %s\n' "$*" >&2; exit 1; }
usage() {
  cat <<'EOF'
KAORI | Environment setup
Usage: ./kaori setup
       ./kaori setup --web --qualification  # global fresh qualification
       ./kaori setup --web  # isolated contributor review
       ./kaori COMMAND --qualification
         --target kaori-app-NAME --image IMAGE@sha256:DIGEST --source SHA --release VERSION
Commands: prepare, prepare-recovery, preflight, install, start, stop, restart, doctor,
          backup, restore, resume, resume-install, upgrade, rollback, stop-failed-upgrade
Existing native candidate compatibility only (not normal fresh onboarding):
          report-publish, report-verify, report-stage, report-activate,
          archive-publish, archive-verify, archive-activate, ldap-publish, ldap-verify
Inventory publisher on an already qualified bundled UAT instance:
          ./kaori inventory-publisher-enroll --qualification --target NAME
          ./kaori ssh-credential-enroll --qualification --target NAME
          ./kaori ssh-credential-enroll-recovery --qualification --target NAME
          Requires a pinned bundle and separately authorized OpenBao operator.
          This is enrollment only; no install, Publish, or Apply.
Fresh install uses Local storage; ordinary static credentials are configured
in KAORI UI after qualification. Database S3 cutover is not yet admitted.
First-party Cloud: install --cloud --target kaori-app-cloud (exact artifact and bundled profile options)
               finalize-install --cloud (original identity, --to reviewed host source)
               Requires app.kaori.cloud and a clean checkout; no public edge mutation.
Fresh install: install --qualification --target kaori-app-uat-NAME (same identity flags)
               --postgres-image DIGEST OR --external-postgres-input-dir ABSOLUTE_PATH
               --redis-image DIGEST --provider-image DIGEST [--tls-dir ABSOLUTE_PATH|auto]
               --hostname HOST --admin-email EMAIL [--customer-env ABSOLUTE_PATH]
               [--local-port PORT]  # local HTTPS
               A pinned deployment bundle supplies release/image options automatically.
               Generates short-lived private internal PKI by default; isolated installation only.
               Executes existing prepare/preflight/install/doctor.
Prepare: --postgres-image DIGEST --redis-image DIGEST --provider-image DIGEST
         --tls-dir ABSOLUTE_PATH --hostname HOST --admin-email EMAIL
Prepare-recovery: same prepare flags plus --checkpoint PATH --custody-dir PATH
Restore/resume/rollback: --checkpoint ABSOLUTE_PATH
Resume-install: late pre-Beat verifier-only repair; same next-identity flags as upgrade.
Upgrade: --next-image IMAGE@sha256:DIGEST --to SHA --next-release VERSION
Server actions require a separately prepared distinct target and private
candidate-release.env, exact local image and clean checkout or verified
deployment bundle (isolated qualification only). Environment
selection expresses intent only; qualification never activates live releases.
Development: ./kaori install --environment development [local options]
Normal VS Code DevContainer: Reopen in Container (see docs/DEVELOPMENT.md).
EOF
}
private_terminal() {
  [[ -t 0 && -t 1 && -t 2 ]] || abort 'private interactive terminal required'
}
if [[ "${1:-}" = setup ]]; then
  shift
  if [[ "${1:-}" = --help && $# = 1 ]]; then usage; exit 0; fi
  if [[ "${1:-}" = --web && ( $# = 1 || ( $# = 2 && "$2" = --qualification ) ) ]]; then
    private_terminal
    shift
    exec python3 "$root/scripts/setup/web_wizard.py" "$@"
  fi
  [[ $# = 0 ]] || abort 'setup takes no options; use explicit lifecycle command for automation'
  private_terminal
  cli_banner 'Setup environment'
  printf '  1) Development — local DevContainer / Linux/WSL\n  2) Staging — governed server qualification\n  3) Production — governed server qualification\n'
  read -r -p 'Select environment [1-3]: ' selection
  case "$selection" in
    1)
      printf '  1) Normal VS Code DevContainer\n  2) Isolated native CLI\n'
      read -r -p 'Select Development adapter [1-2]: ' adapter
      case "$adapter" in
        1)
          cli_status ACTION 'In VS Code, open the repository and select Dev Containers: Reopen in Container.'
          cli_status INFO 'Use existing DevContainer hooks; see docs/DEVELOPMENT.md. No CLI target was created.'
          exit 0 ;;
        2) ;;
        *) abort 'invalid Development adapter' ;;
      esac
      cli_status INFO 'Isolated native CLI requires Linux/WSL, UID/GID 1000, Docker Compose, clean checkout and independent recovery custody.'
      read -r -p 'Isolated project [kaori-dev-fresh-local]: ' project
      read -r -p 'Local web port [5500]: ' port
      exec bash "$root/kaori" install --project "${project:-kaori-dev-fresh-local}" --port "${port:-5500}" ;;
    2) environment=staging ;;
    3) environment=production ;;
    *) abort 'invalid environment selection' ;;
  esac
  cli_banner 'Governed server qualification'
  cli_status INFO 'Selecting Production does not authorize production activation.'
  cli_status ACTION 'Prepare a distinct target, immutable images, approved TLS, private independent roots and candidate identity using the server runbook.'
  cli_status ACTION 'Do not run the legacy default host bootstrap against an active target.'
  read -r -p 'Distinct project (kaori-app-*): ' target
  read -r -p 'Immutable application image: ' image
  read -r -p 'Exact source SHA: ' sha
  read -r -p 'Release version (vX.Y.Z or RC): ' release
  if [[ ! -e "/etc/kaori/targets/$target/deploy.env" ]]; then
    cli_status ACTION 'Fresh target: see ./kaori setup --help for the prepare command; prepare independently approved TLS first.'
    cli_status INFO 'No target configuration exists; installation has not started.'
    exit 0
  fi
  read -r -p 'Type QUALIFY to run read-only preflight: ' answer
  [[ "$answer" = QUALIFY ]] || abort 'qualification not confirmed'
  bash "$root/kaori" preflight --environment "$environment" --qualification --target "$target" --image "$image" --source "$sha" --release "$release"
  cli_status PASS 'Read-only preflight completed; no runtime has been started.'
  read -r -p 'Type INSTALL to enter the guarded native installation: ' answer
  [[ "$answer" = INSTALL ]] || { cli_status INFO 'Preflight only; no installation performed.'; exit 0; }
  exec bash "$root/kaori" install --environment "$environment" --qualification --target "$target" --image "$image" --source "$sha" --release "$release"
fi
command_name="${1:-}"
global_fresh=false
cloud=false
if [[ "${2:-}" = --cloud ]]; then
  cloud=true
  global_fresh=true
  environment=''
  shift 2
elif [[ "${2:-}" = --qualification ]]; then
  global_fresh=true
  environment=''
  shift
else
  [[ $# -ge 3 && "$2" = --environment ]] || abort 'explicit qualification required'
  environment="$3"
  shift 3
  case "$environment" in staging|production) ;; *) abort 'unsupported engineering environment' ;; esac
fi
case "$command_name" in
  registration-enroll|registration-cycle|registration-status|registration-schedule|registration-recover)
    abort 'legacy registration command retired; native identity recovery requires qualification (#5968)' ;;
  inventory-publisher-enroll|ssh-credential-enroll|ssh-credential-enroll-recovery|prepare|prepare-recovery|report-publish|report-verify|report-stage|report-activate|archive-publish|archive-verify|archive-activate|ldap-publish|ldap-verify|preflight|install|start|stop|restart|doctor|backup|restore|resume|resume-install|finalize-install|upgrade|rollback|stop-failed-upgrade|version|upgrade-check) ;;
  *) abort 'command is not admitted for the server candidate' ;;
esac
declare -A options=()
qualification=false
install_confirmation=''
while (($#)); do
  case "$1" in
    --qualification)
      [[ "$qualification" = false ]] || abort 'duplicate qualification flag'
      qualification=true; shift ;;
    --install-confirmation)
      [[ $# -ge 2 && -z "$install_confirmation" && -n "$2" ]] || abort 'invalid installation confirmation'
      install_confirmation="$2"; shift 2 ;;
    --target|--image|--source|--release|--checkpoint|--next-image|--to|--next-release|--postgres-image|--redis-image|--provider-image|--tls-dir|--hostname|--admin-email|--custody-dir|--external-postgres-input-dir|--version|--customer-env|--local-port)
      [[ $# -ge 2 && -n "$2" && "$2" != --* && ! -v "options[$1]" ]] || abort 'missing or duplicate option'
      options["$1"]="$2"; shift 2 ;;
    *) abort 'unknown server option' ;;
  esac
done
[[ "$qualification" = true || "$cloud" = true ]] || abort 'explicit --qualification required; live server activation is not admitted'
[[ "$cloud" = false || "$qualification" = false ]] || abort 'Cloud and qualification modes are mutually exclusive'
# Read immutable release identity from the verified installer, never source a
# customer-controlled shell file. Explicit conflicting options are refused.
if [[ -e "$root/deployment-bundle.json" || -L "$root/deployment-bundle.json" ]]; then
  [[ "$global_fresh" = true && "$cloud" = false ]] || abort 'deployment bundle requires global qualification'
  pinned_plan=$(python3 -I "$root/scripts/setup/deployment_bundle.py" plan) ||
    abort 'deployment bundle release plan unavailable'
  if [[ "$pinned_plan" != unbound ]]; then
    mapfile -t pinned <<< "$pinned_plan"
    [[ ${#pinned[@]} = 6 ]] || abort 'invalid pinned release plan'
    pin_option() {
      [[ ! -v "options[$1]" || "${options[$1]}" = "$2" ]] || abort 'immutable installer plan cannot be overridden'
      options["$1"]="$2"
    }
    pin_option --source "${pinned[0]}"
    pin_option --release "${pinned[1]}"
    pin_option --image "${pinned[2]}"
    if [[ "$command_name" = install ]]; then
      pin_option --redis-image "${pinned[4]}"
      pin_option --provider-image "${pinned[5]}"
      if [[ ! -v 'options[--external-postgres-input-dir]' ]]; then
        pin_option --postgres-image "${pinned[3]}"
      fi
    fi
  fi
fi
target="${options[--target]:-}"
image="${options[--image]:-}"
sha="${options[--source]:-}"
release="${options[--release]:-}"
[[ "$target" =~ ^kaori-app-[a-z0-9]+(-[a-z0-9]+)*$ ]] || abort 'distinct target required'
[[ "$image" == */* && "$image" =~ @sha256:[0-9a-f]{64}$ &&
   "$sha" =~ ^[0-9a-f]{40}$ && "$release" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] ||
  abort 'exact immutable image, source and release required'
args=("$image" "$sha" "$release")
if [[ "$cloud" = true ]]; then
  [[ "$target" = kaori-app-cloud && "$image" = ghcr.io/oxy7o/kaori@sha256:* ]] ||
    abort 'Cloud requires the permanent first-party target and GHCR artifact'
  case "$command_name" in install|start|stop|restart|doctor|preflight|finalize-install) ;; *) abort 'Cloud lifecycle action not admitted' ;; esac
  [[ ! -v 'options[--external-postgres-input-dir]' && ! -v 'options[--local-port]' &&
     ! -v 'options[--customer-env]' ]] || abort 'Cloud requires bundled PostgreSQL and private upstream'
  if [[ "$command_name" = install ]]; then
    [[ "${options[--hostname]:-}" = app.kaori.cloud ]] || abort 'Cloud requires app.kaori.cloud'
  fi
elif [[ "$target" = kaori-app-cloud ]]; then
  abort 'Permanent Cloud target requires explicit --cloud'
fi
external_profile=false
prepare_fresh=false
if [[ "$global_fresh" = true ]]; then
  [[ "$cloud" = true || "$target" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ ]] ||
    abort 'Installation requires a dedicated application instance'
  case "$command_name" in inventory-publisher-enroll|ssh-credential-enroll|ssh-credential-enroll-recovery|install|start|stop|restart|doctor|preflight|version|upgrade-check|finalize-install) ;; *) abort 'fresh product qualification command not admitted' ;; esac
  if [[ "$command_name" = install ]]; then
    prepare_fresh=true
    if [[ ! -v 'options[--tls-dir]' ]]; then options[--tls-dir]=auto; fi
    if [[ -v 'options[--external-postgres-input-dir]' ]]; then
      [[ ! -v 'options[--postgres-image]' && "${options[--external-postgres-input-dir]}" = /* ]] ||
        abort 'select one PostgreSQL profile and canonical DBA custody directory'
      external_profile=true
    else
      [[ -n "${options[--postgres-image]:-}" ]] || abort 'bundled PostgreSQL image required'
    fi
  fi
fi
case "$command_name" in
  inventory-publisher-enroll|ssh-credential-enroll|ssh-credential-enroll-recovery)
    [[ "$global_fresh" = true && "$cloud" = false && -n "${pinned_plan:-}" && "$pinned_plan" != unbound &&
       "$target" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ && ${#options[@]} = 4 ]] ||
      abort 'enrollment requires a pinned qualification bundle and exact existing UAT target' ;;
  version|upgrade-check)
    [[ "$global_fresh" = true && -n "${pinned_plan:-}" && "$pinned_plan" != unbound ]] ||
      abort 'installed release inspection requires a pinned source-less qualification bundle'
    if [[ "$command_name" = upgrade-check && -v 'options[--version]' ]]; then
      [[ ${#options[@]} = 5 && "${options[--version]}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
        abort 'select an exact stable version'
    else
      [[ ${#options[@]} = 4 ]] || abort 'unexpected inspection option'
    fi ;;
  install)
    if [[ "$prepare_fresh" = true ]]; then
      expected=10
      if [[ -v 'options[--customer-env]' ]]; then
        [[ "${options[--customer-env]}" = /* ]] || abort 'absolute private customer ENV path required'
        expected=11
      fi
      if [[ -v 'options[--local-port]' ]]; then
        local_port="${options[--local-port]}"
        [[ "${options[--hostname]:-}" = "$target.invalid" &&
           "$local_port" =~ ^[1-9][0-9]{3,4}$ ]] &&
          (( local_port >= 1024 && local_port <= 65535 )) ||
          abort 'Local HTTPS requires a fresh instance and port 1024–65535'
        expected=$((expected + 1))
      fi
      [[ ${#options[@]} = "$expected" && ( "${options[--tls-dir]:-}" = auto || "${options[--tls-dir]:-}" = /* ) ]] ||
        abort 'fresh qualification requires exact artifacts, internal TLS mode, hostname and administrator email'
      for name in --redis-image --provider-image --hostname --admin-email; do
        [[ -n "${options[$name]:-}" ]] || abort 'missing host preparation input'
      done
    else
      [[ ${#options[@]} = 4 ]] || abort 'unexpected lifecycle option'
    fi ;;
  prepare|prepare-recovery)
    expected=10
    if [[ "$command_name" = prepare-recovery ]]; then
      expected=12
      [[ "${options[--checkpoint]:-}" = /* && "${options[--custody-dir]:-}" = /* ]] || abort 'absolute checkpoint and custody paths required'
    fi
    [[ ${#options[@]} = "$expected" && "${options[--tls-dir]:-}" = /* ]] || abort 'prepare requires immutable infrastructure images and approved TLS/hostname/admin inputs'
    for name in --postgres-image --redis-image --provider-image --hostname --admin-email; do
      [[ -n "${options[$name]:-}" ]] || abort 'missing host preparation input'
    done ;;
  restore|resume|rollback)
    [[ "${options[--checkpoint]:-}" = /* && ${#options[@]} = 5 ]] || abort 'one absolute checkpoint required'
    args+=("${options[--checkpoint]}") ;;
  finalize-install)
    [[ "$cloud" = true && ${#options[@]} = 5 && "${options[--to]:-}" =~ ^[0-9a-f]{40}$ ]] ||
      abort 'Cloud finalization requires exact reviewed host source'
    args+=("${options[--to]}") ;;
  upgrade|resume-install)
    [[ ${#options[@]} = 7 && "${options[--next-image]:-}" == */* &&
       "${options[--next-image]:-}" =~ @sha256:[0-9a-f]{64}$ &&
       "${options[--to]:-}" =~ ^[0-9a-f]{40}$ &&
       "${options[--next-release]:-}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$ ]] ||
      abort 'upgrade requires exact next image, source and release'
    args+=("${options[--next-image]}" "${options[--to]}" "${options[--next-release]}") ;;
  *) [[ ${#options[@]} = 4 ]] || abort 'unexpected lifecycle option' ;;
esac
# Only the root fresh installation orchestrator consumes guided confirmation.
[[ -z "$install_confirmation" || "$prepare_fresh" = true ]] || abort 'installation confirmation is not valid for this action'
# Derive the authority path from the explicit target, not ambient configuration.
selected="/etc/kaori/targets/$target/deploy.env"
[[ -z "${KAORI_DEPLOY_ENV_FILE:-}" || "$KAORI_DEPLOY_ENV_FILE" = "$selected" ]] ||
  abort 'ambient deployment target conflicts with explicit target'
export KAORI_DEPLOY_ENV_FILE="$selected"
case "$command_name" in preflight|doctor|version|upgrade-check) ;; *) private_terminal ;; esac
cli_banner 'Application setup'
if [[ "$global_fresh" = true ]]; then
  cli_field Purpose 'Application installation'
else
  case "$environment" in staging) cli_field Environment Staging ;; production) cli_field Environment Production ;; esac
fi
if [[ "$global_fresh" = true ]]; then
  cli_field Instance "${target#kaori-app-uat-}"
else
  cli_field Instance "$target"
fi
cli_field Release "$release"
if [[ "${KAORI_TECHNICAL_OUTPUT:-0}" = 1 ]]; then cli_field Source "$sha"; fi
if [[ "$command_name" = inventory-publisher-enroll ]]; then
  cli_status INFO 'Inventory enrollment only; no installation, reset, inventory write or Apply.'
elif [[ "$command_name" = ssh-credential-enroll || "$command_name" = ssh-credential-enroll-recovery ]]; then
  cli_status INFO 'Approved SSH credential enrollment only; no reinstall, host contact or Apply.'
else
  cli_status INFO 'Installing a separate application instance. Existing deployments and public routing remain unchanged.'
fi
if [[ "$prepare_fresh" = true ]]; then
  [[ "$(id -u)" = 0 ]] || abort 'Installation requires a local host administrator'
  expected_confirmation="INSTALL ${target#kaori-app-uat-}"
  if [[ -v 'options[--local-port]' ]]; then
    cli_field Access "https://localhost:${options[--local-port]}/"
  elif [[ "${options[--hostname]}" = *.invalid ]]; then
    cli_field Access 'HTTPS ingress not configured'
  else
    cli_field Access "https://${options[--hostname]}/"
  fi
  if [[ -z "$install_confirmation" ]]; then
    cli_status INFO 'Authorize the reviewed installation, required immutable images, private configuration and recovery setup.'
    if [[ "$external_profile" = true ]]; then
      cli_status INFO 'Confirm DBA-approved private single-writer database routing and independent custody.'
    fi
    printf 'Type exactly: %s\n' "$expected_confirmation"
    read -r -p 'Confirmation: ' install_confirmation || abort 'Installation cancelled'
  fi
  [[ "$install_confirmation" = "$expected_confirmation" ]] || abort 'Installation confirmation did not match'
  # Quiet Compose progress is presentation only; never suppress warnings,
  # error streams or provider/credential prompts.
  if [[ "${KAORI_TECHNICAL_OUTPUT:-0}" != 1 ]]; then export COMPOSE_PROGRESS=quiet; fi
  cli_status INFO 'Preparing private host configuration and required images.'
  # Forward explicit authorization only to the same fresh target. Lower
  # layer source, artifact, target, custody and runtime checks remain mandatory.
  # Use the existing host preparation and lifecycle; no second deployment engine.
  if [[ "$external_profile" = true ]]; then
    database_args=(--external-postgres-input-dir "${options[--external-postgres-input-dir]}")
    preflight_args=(--external-infrastructure)
    install_action=--native-external-install-uat
    doctor_action=--native-external-doctor
  else
    database_args=(--postgres-image "${options[--postgres-image]}")
    preflight_args=()
    install_action=--native-install-uat
    if [[ "$cloud" = true ]]; then install_action=--native-install-cloud; fi
    doctor_action=--native-doctor
  fi
  customer_args=()
  if [[ "$cloud" = true ]]; then customer_args+=(--cloud-install); fi
  if [[ -v 'options[--customer-env]' ]]; then customer_args=(--customer-env "${options[--customer-env]}"); fi
  if [[ -v 'options[--local-port]' ]]; then customer_args+=(--local-port "${options[--local-port]}"); fi
  python3 "$root/deploy/server/prepare-native-host.py" --target "$target" --image "$image" --source "$sha" --release "$release" \
    --authorized-install-target "$target" "${database_args[@]}" --redis-image "${options[--redis-image]}" --provider-image "${options[--provider-image]}" \
    --tls-dir "${options[--tls-dir]}" --hostname "${options[--hostname]}" --admin-email "${options[--admin-email]}" "${customer_args[@]}"
  bash "$root/deploy/server/native-preflight.sh" "${args[@]}" "${preflight_args[@]}"
  cli_status INFO 'Installing infrastructure and application services.'
  bash "$root/deploy/server/deploy.sh" "$install_action" "${args[@]}" "--authorized-install-target=$target"
  cli_status INFO 'Verifying installed application health.'
  bash "$root/deploy/server/deploy.sh" "$doctor_action" "${args[@]}"
  cli_banner 'Installation completed'
  cli_field Instance "${target#kaori-app-uat-}"
  cli_field Release "$release"
  cli_status PASS 'Internal application health verified.'
  access_args=(--hostname "${options[--hostname]}")
  if [[ -v 'options[--local-port]' ]]; then access_args=(--local-port "${options[--local-port]}"); fi
  if ! python3 -I "$root/scripts/setup/private_upstream.py" "$target" "${access_args[@]}"; then
    cli_status ACTION 'Private upstream details unavailable. Inspect the application network.'
  fi
  exit 0
fi
if [[ "$global_fresh" = true ]]; then
  # Read only the adapter's root-owned canonical configuration; the lifecycle
  # independently validates all target, path, image, profile and lock bindings.
  [[ -f "$selected" && ! -L "$selected" && "$(stat -c %u:%a:%h "$selected")" = 0:600:1 ]] ||
    abort 'private prepared target configuration required'
  if [[ "$command_name" = inventory-publisher-enroll ]]; then
    if grep -Fxq 'KAORI_POSTGRES_DEPLOYMENT_PROFILE=external' "$selected"; then
      abort 'inventory enrollment requires bundled PostgreSQL'
    fi
    exec bash "$root/deploy/server/deploy.sh" --native-inventory-publisher-enroll "${args[@]}"
  fi
  if [[ "$command_name" = ssh-credential-enroll || "$command_name" = ssh-credential-enroll-recovery ]]; then
    if grep -Fxq 'KAORI_POSTGRES_DEPLOYMENT_PROFILE=external' "$selected"; then
      abort 'SSH enrollment requires bundled PostgreSQL'
    fi
    exec bash "$root/deploy/server/deploy.sh" "--native-$command_name" "${args[@]}"
  fi
  if [[ "$command_name" = version || "$command_name" = upgrade-check ]]; then
    version_action=--native-version
    if grep -Fxq 'KAORI_POSTGRES_DEPLOYMENT_PROFILE=external' "$selected"; then version_action=--native-external-version; fi
    bash "$root/deploy/server/deploy.sh" "$version_action" "${args[@]}"
    if [[ "$command_name" = version ]]; then exit 0; fi
    discovery=(--check --installed-release "$release" --installed-source "$sha" --installed-image "$image")
    if [[ -v 'options[--version]' ]]; then discovery+=(--version "${options[--version]}"); fi
    exec python3 -I "$root/scripts/setup/release_selection.py" "${discovery[@]}"
  fi
  if grep -Fxq 'KAORI_POSTGRES_DEPLOYMENT_PROFILE=external' "$selected"; then
    case "$command_name" in
      preflight) exec bash "$root/deploy/server/native-preflight.sh" "${args[@]}" --external-infrastructure ;;
      restart)
        bash "$root/deploy/server/deploy.sh" --native-external-stop "${args[@]}"
        exec bash "$root/deploy/server/deploy.sh" --native-external-start "${args[@]}" ;;
      *) exec bash "$root/deploy/server/deploy.sh" "--native-external-$command_name" "${args[@]}" ;;
    esac
  fi
fi
if [[ "$command_name" = prepare || "$command_name" = prepare-recovery ]]; then
  recovery_args=()
  if [[ "$command_name" = prepare-recovery ]]; then
    recovery_args=(--checkpoint "${options[--checkpoint]}" --custody-dir "${options[--custody-dir]}")
  fi
  exec python3 "$root/deploy/server/prepare-native-host.py" --target "$target" --image "$image" --source "$sha" --release "$release" \
    --postgres-image "${options[--postgres-image]}" --redis-image "${options[--redis-image]}" --provider-image "${options[--provider-image]}" \
    --tls-dir "${options[--tls-dir]}" --hostname "${options[--hostname]}" --admin-email "${options[--admin-email]}" "${recovery_args[@]}"
fi
if [[ "$command_name" = restart ]]; then
  # Adapter owns each guarded action and requires confirmation at both boundaries.
  bash "$root/deploy/server/deploy.sh" --native-stop "${args[@]}"
  exec bash "$root/deploy/server/deploy.sh" --native-start "${args[@]}"
fi
exec bash "$root/deploy/server/deploy.sh" "--native-$command_name" "${args[@]}"
