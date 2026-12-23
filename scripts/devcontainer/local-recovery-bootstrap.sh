# Sourced by lifecycle.sh inside the target lock. Only first bootstrap calls these.
enroll_local_recovery_operator() (
  set +x
  set +a
  unset recovery_password recovery_confirmation
  local recovery_password recovery_confirmation LC_ALL=C
  [[ -t 0 && -t 1 && -n "${bootstrap_root:-}" ]] || abort 'private installer terminal and bootstrap authority required'
  printf '%s\n' 'Set an independent OpenBao recovery password for the designated custodian. It is not the KAORI login.'
  while :; do
    read -r -s -p 'Recovery password (32-64 printable non-space ASCII characters): ' recovery_password </dev/tty ||
      abort 'recovery password input interrupted'
    printf '\n' >/dev/tty
    read -r -s -p 'Confirm recovery password: ' recovery_confirmation </dev/tty ||
      abort 'recovery confirmation interrupted'
    printf '\n' >/dev/tty
    if [[ "$recovery_password" =~ ^[!-~]{32,64}$ && "$recovery_password" != "$bootstrap_root" &&
          "$recovery_password" = "$recovery_confirmation" ]]; then
      break
    fi
    unset recovery_password recovery_confirmation
    printf '%s\n' 'Choose a valid, distinct password and enter it identically twice.' >&2
  done
  printf '%s\n' "$project" "$bootstrap_root" "$recovery_password" "$recovery_confirmation" |
    "${compose[@]}" local-recovery-bootstrap enroll-installer-stdin "$cluster_id" ||
    abort 'recovery enrollment incomplete; do not retry or retire initial authority'
)

prove_local_install_recovery() {
  "${compose[@]}" local-recovery-bootstrap verify-install-recovery "$cluster_id" ||
    abort 'independent recovery proof failed; preserve installation and custody'
}


# The ordinary editor image contains dependencies, not checked-out Python modules.
# Give the isolated recovery command only the original installed Git tree from
# the private installer state volume, never a mutable editor bind.
run_installed_recovery() (
  local recovery_source
  recovery_source=$(mktemp -d "$state/.recovery-source.XXXXXXXX") || abort 'private recovery source unavailable'
  trap 'rm -rf -- "$recovery_source"' EXIT
  git -C "$root" archive "$installed_sha" app scripts | tar -xf - -C "$recovery_source" ||
    abort 'exact installed recovery source unavailable'
  [[ -f "$recovery_source/scripts/openbao_native_recovery.py" ]] ||
    abort 'installed recovery module unavailable'
  docker_local run --mount "type=bind,source=$recovery_source,target=/workspace/kaori,readonly" "$@"
)

# Existing-native identity proof is deliberately separate from fresh bootstrap.
# No mutable editor mounts, reenrollment or migration; commit only after the
# isolated installed image proves real original custody.
requalify_local_install_recovery() (
  require_publisher_stage_source
  verify_recovery_terminal
  [[ "$(cat "$state/install-mode")" = native ]] || abort 'existing native target required'
  local proof="$state/native-local-recovery-verified"
  [[ -f "$proof" && ! -L "$proof" && "$(stat -c %u:%a:%h "$proof")" = 1000:600:1 &&
     "$(stat -c %s "$proof")" = 78 ]] || abort 'protected previous recovery receipt required'
  local previous previous_sha previous_cluster extra observed workspace image_id backup tmp
  previous=$(cat "$proof")
  read -r previous_sha previous_cluster extra <<< "$previous"
  [[ "$previous_sha" =~ ^[a-f0-9]{40}$ && "$previous_cluster" = "$cluster_id" && -z "$extra" ]] &&
    printf '%s %s\n' "$previous_sha" "$cluster_id" | cmp -s - "$proof" ||
    abort 'previous recovery receipt does not match the native cluster'
  if [[ "$previous_sha" = "$installed_sha" ]]; then
    printf '%s\n' 'LOCAL_NATIVE_RECOVERY_REQUALIFICATION=ALREADY_CURRENT'
    return
  fi
  git -C "$root" merge-base --is-ancestor "$previous_sha" "$installed_sha" ||
    abort 'previous independent recovery source is not an ancestor'
  verify_native_ready
  verify_peer_inactive
  require_checkpoint_publisher_inactive
  observed=$(publisher_workspace_identity) || abort 'unique existing workspace required'
  read -r workspace image_id _ <<< "$observed"
  [[ "$workspace" =~ ^[a-f0-9]{64}$ && "$image_id" =~ ^sha256:[a-f0-9]{64}$ ]] ||
    abort 'invalid existing workspace identity'
  docker_local publisher-workspace-image-check "$image_id" "$installed_sha" ||
    abort 'installed recovery image is not qualified'
  confirm "Prove independent custody for existing source $installed_sha, cluster $cluster_id, image $image_id; no enrollment or publication"
  [[ "$(publisher_workspace_identity)" = "$observed" &&
     "$(git -C "$root" rev-parse HEAD)" = "$source_sha" ]] || abort 'target drift before custody proof'
  require_clean
  run_installed_recovery --rm -it --no-healthcheck --pull never --network "${project}_default" --user 1000:1000 \
    --workdir /workspace/kaori --entrypoint python --read-only \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m --cap-drop ALL --security-opt no-new-privileges:true \
    --mount "type=bind,source=$state/public-ca.crt,target=/run/kaori/operator-ca.crt,readonly" \
    -e APP_ENV=production -e FLASK_SKIP_DOTENV=1 -e "KAORI_LOCAL_RECOVERY_TARGET=$project" \
    -e INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200 \
    -e INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt \
    "$image_id" -B -m scripts.openbao_native_recovery verify-install-recovery "$cluster_id" ||
    abort 'independent custody proof failed; preserve original recovery receipt'
  verify_native_ready
  verify_peer_inactive
  require_checkpoint_publisher_inactive
  [[ "$(publisher_workspace_identity)" = "$observed" &&
     "$(git -C "$root" rev-parse HEAD)" = "$source_sha" &&
     -f "$proof" && ! -L "$proof" && "$(stat -c %u:%a:%h "$proof")" = 1000:600:1 ]] &&
    printf '%s\n' "$previous" | cmp -s - "$proof" || abort 'target or prior receipt drift after custody proof'
  require_clean
  backup="$state/native-local-recovery-verified.pre-$previous_sha"
  tmp=$(mktemp -d "$state/.recovery-requalify.XXXXXXXX")
  trap 'rm -f -- "$tmp/previous" "$tmp/current"; rmdir -- "$tmp"' EXIT
  printf '%s\n' "$previous" > "$tmp/previous"
  printf '%s %s\n' "$installed_sha" "$cluster_id" > "$tmp/current"
  chmod 0600 "$tmp/previous" "$tmp/current"
  if [[ -e "$backup" || -L "$backup" ]]; then
    [[ -f "$backup" && ! -L "$backup" && "$(stat -c %u:%a:%h "$backup")" = 1000:600:1 ]] &&
      cmp -s "$tmp/previous" "$backup" || abort 'preserved recovery receipt differs'
  else
    ln -T "$tmp/previous" "$backup" || abort 'cannot preserve previous recovery receipt'
    rm -- "$tmp/previous"
  fi
  sync -f "$backup"
  sync -f "$tmp/current"
  mv -T -- "$tmp/current" "$proof"
  sync -f "$state"
  printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$proof" ||
    abort 'requalified recovery receipt readback failed'
  printf '%s\n' 'LOCAL_NATIVE_RECOVERY_REQUALIFICATION=PASS; no enrollment or publication performed.'
)

enroll_local_inventory_writer_with_recovery() {
  local admission_source publisher_admitted_workspace_image=''
  if [[ -n "${KAORI_PORTABLE_PROJECT:-}" ]]; then
    [[ "$project" = "$KAORI_PORTABLE_PROJECT" && "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ ]] ||
      abort 'publisher recovery requires an exact portable target'
    require_publisher_enrollment_source
    admission_source="$installed_sha"
  else
    require_same_source
    admission_source="$source_sha"
  fi
  [[ "$(cat "$state/install-mode")" = native && -t 0 && -t 1 && -t 2 && "$(id -u)" = 1000 ]] ||
    abort 'private terminal of the native local installer is required'
  local recovery="$state/native-local-recovery-verified"
  [[ -f "$recovery" && ! -L "$recovery" && "$(stat -c %u:%a:%h "$recovery")" = 1000:600:1 ]] &&
    printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$recovery" ||
    abort 'this installation has no verified independent OpenBao recovery'
  local admission="$state/local-inventory-enrollment-admission.json"
  [[ -f "$admission" && ! -L "$admission" && "$(stat -c %u:%a:%h "$admission")" = 1000:444:1 &&
     "$(stat -c %s "$admission")" -le 32768 ]] ||
    abort 'verified public enrollment admission unavailable'
  verify_native_ready
  local workspace image_id binding
  workspace=$(docker_local ps --no-trunc -q --filter "label=com.docker.compose.project=$project" \
    --filter 'label=com.docker.compose.service=workspace')
  [[ "$workspace" =~ ^[a-f0-9]{64}$ ]] || abort 'unique workspace image unavailable'
  image_id=$(docker_local inspect --type container --format '{{.Image}}' "$workspace")
  [[ "$image_id" =~ ^sha256:[a-f0-9]{64}$ &&
     ( -z "$publisher_admitted_workspace_image" || "$image_id" = "$publisher_admitted_workspace_image" ) ]] ||
    abort 'immutable admitted workspace image unavailable'
  [[ "$(docker_local network inspect --format '{{index .Labels "com.docker.compose.project"}}' "${project}_default")" = "$project" ]] ||
    abort 'native local provider network differs'
  binding=$(sha256sum -- "$admission")
  binding=${binding%% *}
  if [[ -n "${KAORI_PORTABLE_PROJECT:-}" ]]; then
    local staged="$state/local-inventory-enrollment-staged"
    [[ -f "$staged" && ! -L "$staged" && "$(stat -c %u:%a:%h "$staged")" = 1000:444:1 ]] &&
      printf '%s %s %s %s %s
' "$installed_sha" "$source_sha" "$cluster_id" "$image_id" "$binding" |
      cmp -s - "$staged" || abort 'qualified portable publisher intake receipt required'
  fi
  local setup_origin="$state/local-inventory-setup-intake.verified"
  if [[ -e "$setup_origin" || -L "$setup_origin" ]]; then
    [[ -n "${KAORI_PORTABLE_PROJECT:-}" && -f "$setup_origin" && ! -L "$setup_origin" &&
       "$(stat -c %u:%a:%h "$setup_origin")" = 1000:444:1 ]] &&
      cmp -s "$setup_origin" "$state/local-inventory-enrollment-staged" ||
      abort 'independent setup provenance does not match staged enrollment'
    docker_local publisher-workspace-image-check "$image_id" "$installed_sha" ||
      abort 'exact immutable installed recovery image required'
    publisher_admitted_workspace_image="$image_id"
  fi
  local verified="$state/local-inventory-enrollment-$binding.verified"
  [[ ! -e "$verified" && ! -L "$verified" ]] || abort 'exact enrollment already verified'
  confirm 'Enroll the independently approved inventory writer; no Publish or Apply'
  local marker="$state/local-inventory-enrollment.pending"
  (set -C; printf '%s %s %s\n' "$cluster_id" "$admission_source" "$binding" > "$marker") ||
    abort 'inventory enrollment pending; preserve it for audit reconciliation'
  local -a source_mounts=() runner=(docker_local run)
  if [[ -e "$setup_origin" ]]; then
    runner=(run_installed_recovery)
  fi
  if [[ -z "$publisher_admitted_workspace_image" ]]; then
    source_mounts=(--mount "type=bind,source=$root/app,target=/workspace/kaori/app,readonly"
                   --mount "type=bind,source=$root/scripts,target=/workspace/kaori/scripts,readonly")
  fi
  "${runner[@]}" --rm -it --no-healthcheck --pull never --network "${project}_default" --user 1000:1000 \
    --workdir /workspace/kaori --entrypoint python --read-only \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m --cap-drop ALL --security-opt no-new-privileges:true \
    "${source_mounts[@]}" \
    --mount "type=bind,source=$state/public-ca.crt,target=/run/kaori/operator-ca.crt,readonly" \
    --mount "type=bind,source=$admission,target=/run/kaori/inventory-enrollment-admission.json,readonly" \
    -e APP_ENV=production -e "KAORI_LOCAL_RECOVERY_TARGET=$project" \
    -e KAORI_NATIVE_INVENTORY_RECOVERY=1 -e KAORI_LOCAL_INVENTORY_RECOVERY=1 -e "APP_BUILD_SHA=$admission_source" \
    -e "KAORI_NATIVE_RECOVERY_IMAGE=$image_id" -e INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200 \
    -e INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt \
    "$image_id" -B -m scripts.openbao_native_recovery recover-inventory-publisher "$cluster_id" ||
    abort 'local recovery enrollment incomplete; preserve pending receipt and audit'
  ln -- "$marker" "$verified" || abort 'cannot commit verified local enrollment receipt'
  rm -- "$marker"
  printf '%s\n' 'LOCAL_INVENTORY_PUBLISHER_ENROLLED=PASS; no inventory published or execution authorized.'
}

# Same exact precheck for diagnostics and explicitly requested recovery.
check_local_ssh_enrollment() (
  set +x
  set +a
  local operation="${1:-check}"
  [[ "$operation" = check || "$operation" = recovery ]] || abort 'invalid local SSH action'
  require_installed
  local portable_check=false
  if [[ -n "${KAORI_PORTABLE_PROJECT:-}" ]]; then
    [[ "$operation" = check && "$project" = "$KAORI_PORTABLE_PROJECT" &&
       "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ &&
       "$root" = /workspace/kaori && "$HOME" = /home/vscode && -S /var/run/docker.sock ]] ||
      abort 'portable broker permits only the explicit approval precheck'
    [[ -n "${KAORI_PORTABLE_SOURCE:-}" ]] &&
      git -C "$root" merge-base --is-ancestor "$installed_sha" "$source_sha" ||
      abort 'portable precheck requires the installed source in this checkout'
    portable_check=true
  fi
  # The offline portable verifier reads only the exact installed Git archive.
  # Native recovery (which can write) must still reject dirty source.
  if [[ "$portable_check" != true ]]; then
    require_clean
    [[ -z "$(git -C "$root" ls-files --others --exclude-standard -- app scripts)" ]] ||
      abort 'SSH approval check requires clean application and installer source'
    if [[ "$source_sha" != "$installed_sha" ]]; then
      portable_editor_source_compatible "$installed_sha" "$source_sha" ||
        abort 'SSH approval check requires installed or reviewed portable source'
    fi
  fi
  [[ "$(id -u)" = 1000 && "$(cat "$state/install-mode")" = native ]] ||
    abort 'existing native DevContainer required'
  local proof="$state/native-local-recovery-verified"
  [[ -f "$proof" && ! -L "$proof" && "$(stat -c %u:%a:%h "$proof")" = 1000:600:1 ]] &&
    printf '%s %s\n' "$installed_sha" "$cluster_id" | cmp -s - "$proof" ||
    abort 'verified independent OpenBao recovery unavailable'
  local packet="$state/local-ssh-enrollment-admission.json"
  local review="$state/local-ssh-enrollment-reviewer.pub"
  local custody="$state/local-ssh-enrollment-custodian.pub"
  local file
  for file in "$packet" "$review" "$custody"; do
    [[ -f "$file" && ! -L "$file" && -s "$file" && "$(stat -c %u:%a:%h "$file")" = 1000:600:1 &&
       "$(stat -c %s "$file")" -le 16384 ]] || abort 'deployment-owned SSH approval or signer pin unavailable'
  done
  local workspace image_id evidence
  workspace=$(docker_local ps --no-trunc -q --filter "label=com.docker.compose.project=$project" \
    --filter 'label=com.docker.compose.service=workspace')
  [[ "$workspace" =~ ^[a-f0-9]{64}$ ]] || abort 'unique workspace unavailable'
  image_id=$(docker_local inspect --type container --format '{{.Image}}' "$workspace")
  [[ "$image_id" =~ ^sha256:[a-f0-9]{64}$ ]] || abort 'immutable workspace image unavailable'
  local -a sandbox=(--no-healthcheck --pull never --user 1000:1000
    --workdir /workspace/kaori --entrypoint python --read-only --cap-drop ALL --security-opt no-new-privileges:true
    --mount "type=bind,source=$root/app,target=/workspace/kaori/app,readonly"
    --mount "type=bind,source=$root/scripts,target=/workspace/kaori/scripts,readonly"
    --mount "type=bind,source=$packet,target=/run/kaori/ssh-enrollment/admission.json,readonly"
    --mount "type=bind,source=$review,target=/run/kaori/ssh-enrollment/reviewer.pub,readonly"
    --mount "type=bind,source=$custody,target=/run/kaori/ssh-enrollment/custodian.pub,readonly")
  if [[ "$portable_check" = true ]]; then
    # Stream only the installed Git tree, never the editor checkout or secret
    # files. The approved packet and public pins are separate read-only mounts.
    evidence=$(git -C "$root" archive "$installed_sha" app scripts |
      docker_local run --rm -i --network none --no-healthcheck --pull never --user 1000:1000 \
        --entrypoint sh --read-only --cap-drop ALL --security-opt no-new-privileges:true \
        --tmpfs /tmp:rw,noexec,nosuid,nodev,size=96m,uid=1000,gid=1000,mode=0700 \
        --mount "type=bind,source=$packet,target=/run/kaori/ssh-enrollment/admission.json,readonly" \
        --mount "type=bind,source=$review,target=/run/kaori/ssh-enrollment/reviewer.pub,readonly" \
        --mount "type=bind,source=$custody,target=/run/kaori/ssh-enrollment/custodian.pub,readonly" \
        -e KAORI_LOCAL_SSH_APPROVAL_CHECK=1 -e "KAORI_LOCAL_RECOVERY_TARGET=$project" \
        "$image_id" -ec 'mkdir /tmp/source; tar -xf - -C /tmp/source; cd /tmp/source
          exec python -B -m scripts.ssh_native_enrollment check-local "$@"' \
        kaori-ssh-check "$project" "$installed_sha" "$image_id" "$cluster_id") ||
      abort 'signed portable SSH approval denied'
  else
    evidence=$(docker_local run --rm --network none "${sandbox[@]}" \
      -e KAORI_LOCAL_SSH_APPROVAL_CHECK=1 -e "KAORI_LOCAL_RECOVERY_TARGET=$project" \
      "$image_id" -B -m scripts.ssh_native_enrollment check-local "$project" "$source_sha" "$image_id" "$cluster_id") ||
      abort 'signed DevContainer SSH approval denied'
  fi
  [[ "$evidence" =~ ^([a-f0-9-]{36})\ ([a-f0-9]{64})\ (create|verify)$ ]] ||
    abort 'malformed SSH approval evidence'
  local record_id="${BASH_REMATCH[1]}" digest="${BASH_REMATCH[2]}" mode="${BASH_REMATCH[3]}"
  if [[ "$operation" = check ]]; then
    printf '%s\n' 'LOCAL_SSH_APPROVAL_CHECK=PASS; no credentials enrolled, no host access authorized.'
    return 0
  fi
  [[ -t 0 && -t 1 && -t 2 ]] || abort 'private terminal of the native local installer is required'
  local pending="$state/local-ssh-enrollment.pending"
  local verified="$state/local-ssh-enrollment-$record_id-$digest.verified"
  [[ ! -e "$pending" && ! -L "$pending" && ! -e "$verified" && ! -L "$verified" ]] ||
    abort 'SSH enrollment pending or already recorded; reconcile provider audit before another attempt'
  local intake="/run/user/1000/kaori/$project/ssh-enrollment-intake"
  local credential="$intake/credential" ca="$state/public-ca.crt"
  [[ -d "$intake" && ! -L "$intake" && "$(realpath -e -- "$intake")" = "$intake" &&
     "$(stat -c %u:%a "$intake")" = 1000:700 && "$(stat -f -c %T "$intake")" = tmpfs &&
     -f "$credential" && ! -L "$credential" && -s "$credential" &&
     "$(stat -c %u:%a:%h "$credential")" = 1000:600:1 && "$(stat -c %s "$credential")" -le 16384 &&
     -f "$ca" && ! -L "$ca" ]] || abort 'private local SSH intake or approved provider trust unavailable'
  [[ "$(docker_local network inspect --format '{{index .Labels "com.docker.compose.project"}}' "${project}_default")" = "$project" ]] ||
    abort 'native local provider network differs'
  verify_native_ready
  confirm 'Enroll the independently approved SSH key for this target only; no host access or execution'
  local readback result
  (set -C; printf '%s %s %s %s %s %s\n' "$source_sha" "$image_id" "$cluster_id" "$record_id" "$digest" "$mode" > "$pending") ||
    abort 'SSH enrollment pending; preserve it for audit reconciliation'
  readback=$(mktemp "$intake/.ssh-readback.XXXXXXXX") || abort 'could not stage sanitized recovery readback'
  docker_local run --rm -it --network "${project}_default" "${sandbox[@]}" \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m \
    --mount "type=bind,source=$ca,target=/run/kaori/operator-ca.crt,readonly" \
    --mount "type=bind,source=$credential,target=/run/kaori/ssh-enrollment/credential,readonly" \
    --mount "type=bind,source=$readback,target=/run/kaori/ssh-enrollment/recovery-readback" \
    -e APP_ENV=production -e "KAORI_LOCAL_RECOVERY_TARGET=$project" \
    -e KAORI_NATIVE_SSH_RECOVERY=1 -e KAORI_LOCAL_SSH_RECOVERY=1 -e "APP_BUILD_SHA=$source_sha" \
    -e "KAORI_NATIVE_RECOVERY_IMAGE=$image_id" -e "KAORI_NATIVE_SSH_ADMISSION_DIGEST=$digest" \
    -e INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200 \
    -e INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt \
    "$image_id" -B -m scripts.openbao_native_recovery recover-ssh-enrollment "$cluster_id" ||
    abort 'SSH recovery incomplete; preserve pending evidence and reconcile provider audit'
  [[ -f "$readback" && ! -L "$readback" && "$(stat -c %u:%a:%h "$readback")" = 1000:600:1 &&
     "$(stat -c %s "$readback")" -le 256 ]] || abort 'SSH recovery readback unavailable'
  result=$(<"$readback")
  [[ "$result" =~ ^NATIVE_SSH_READBACK=PASS\ version=1\ tokens=retired\ issuer=retired\ execution=denied\ created_at=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z)$ ]] ||
    abort 'SSH readback or token retirement uncertain; preserve pending evidence'
  (set -C; printf '%s %s %s %s %s %s version=1 created_at=%s\n' \
    "$source_sha" "$image_id" "$cluster_id" "$record_id" "$digest" "$mode" "${BASH_REMATCH[1]}" > "$verified") ||
    abort 'cannot commit verified local enrollment receipt'
  rm -- "$readback" "$pending"
  printf '%s\n' 'LOCAL_SSH_ENROLLMENT=PASS; metadata collection and host access review remain separate.'
)
