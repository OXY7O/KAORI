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
