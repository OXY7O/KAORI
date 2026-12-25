"""The publisher source transition must not change the native installed receipt."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_publisher_transition_is_not_generic_start_or_upgrade_authority():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    gate = lifecycle.split('require_publisher_stage_source() {', 1)[1].split('\n}', 1)[0]
    stage = lifecycle.split('  inventory-publisher-stage)\n', 1)[1].split('\n    ;;', 1)[0]
    assert 'require_installed' in gate and 'require_clean' in gate
    assert 'publisher_tooling_source_compatible' in gate
    assert 'require_publisher_enrollment_source' in stage
    assert '--source "$installed_sha"' in stage
    assert 'native-local-recovery-verified' in stage
    assert 'installed-source' not in stage
    assert (
        'publisher_tooling_source_compatible' not in lifecycle.split('require_same_source() {', 1)[1].split('\n}', 1)[0]
    )


def test_verified_publisher_runtime_can_use_only_narrow_host_tooling(tmp_path):
    import subprocess

    import pytest

    if not Path('/bin/bash').exists():
        pytest.skip('native lifecycle fixture requires Bash')
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = lifecycle.partition('\nread_verified_publisher_runtime_source()')[2].partition('\nquery()')[0]
    script = r"""
set -eu -o pipefail
state=$1; mode=$2; root=$state; project=local; action=inventory-publisher-stage
[[ "$mode" != return_recovery && "$mode" != return_bad_pin ]] || action=inventory-publisher-workspace-return-editor
installed_sha=$(printf 'd%.0s' {1..40})
portable_editor_source_compatible() { [[ "$mode" == return_recovery && "$1" = "$installed_sha" && "$2" = "$source_sha" ]]; }

source_sha=$(printf 'a%.0s' {1..40})
image=sha256:$(printf 'b%.0s' {1..64})
recorded=$(printf 'c%.0s' {1..40})
printf 'install %s cluster %s certificate signed-v1:digest\n' "$recorded" "$image" > "$state/publisher-web-switch.verified"
chmod 0600 "$state/publisher-web-switch.verified"
[[ "$mode" != legacy ]] || rm "$state/publisher-web-switch.verified"
abort() { echo "$*" >&2; exit 1; }
stat() {
    if [[ "$2" = %u:%a:%h ]]; then printf '1000:%s\n' "$(command stat -c %a:%h "$3")"
    else command stat "$@"; fi
}
require_installed() { :; }
require_clean() { :; }
require_publisher_stage_source() { [[ "$mode" = legacy ]] || abort 'legacy gate'; }
read_verified_publisher_workspace_receipt() {
    [[ "$mode" != bad_receipt ]] || return 1
    [[ "${1:-}" = "$recorded" ]] || return 1
    candidate=$image; fingerprint=certificate; publisher_workspace_approval=signed-v1:digest
}
git() {
    case "$3" in
        merge-base) [[ "$mode" != unrelated ]] ;;
        ls-files) : ;;
        diff)
           if [[ "$mode" = app_changed ]]; then printf 'app/run.py\n'
           elif [[ "$mode" = return_recovery || "$mode" = return_bad_pin || "$mode" = stage_recovery ]]; then
               printf 'scripts/devcontainer/inventory_editor_material.py\n'
           else printf 'scripts/devcontainer/lifecycle.sh\n'; fi ;;
        *) return 1 ;;
    esac
}
docker_local() { [[ "$*" = "publisher-workspace-image-check $image $recorded" ]]; }
verify_ready_publisher_workspace() { [[ "$mode" != image_drift && "$1 $2" = "$image certificate" ]]; }
"""
    script += '\nread_verified_publisher_runtime_source()' + helper
    script += '\nrequire_publisher_enrollment_source\nprintf "%s\\n" "$publisher_admitted_workspace_image"'
    for mode in ('valid', 'legacy', 'bad_receipt', 'unrelated', 'app_changed', 'image_drift',
                 'return_recovery', 'return_bad_pin', 'stage_recovery'):
        result = subprocess.run(
            ['bash', '-c', script, 'fixture', str(tmp_path), mode],
            capture_output=True, text=True, check=False,
        )
        assert (result.returncode == 0) == (mode in {'valid', 'legacy', 'return_recovery'}), (mode, result.stderr)
        if mode in ('valid', 'return_recovery'):
            assert result.stdout.strip() == 'sha256:' + 'b' * 64
        elif mode == 'legacy':
            assert not result.stdout.strip()


def test_existing_native_recovery_requalification_preserves_receipt_until_proof(tmp_path):
    import subprocess

    import pytest

    if not Path('/bin/bash').exists():
        pytest.skip('native lifecycle fixture requires Bash')
    content = (ROOT / 'scripts/devcontainer/local-recovery-bootstrap.sh').read_text()
    assert '\nrequalify_local_install_recovery()' in content
    for mode in ('valid', 'proof_failed', 'identity_drift', 'wrong_cluster', 'already_current'):
        target = tmp_path / mode
        target.mkdir()
        result = subprocess.run(
            ['bash', '-c', r"""
set -eu -o pipefail
umask 077
state=$1; mode=$2
root=$state; project=kaori-dev-fresh-vscode-0123456789abcdef
installed_sha=$(printf 'a%.0s' {1..40}); old_sha=$(printf 'b%.0s' {1..40})
source_sha=$(printf 'c%.0s' {1..40})
cluster_id=aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee
image=sha256:$(printf 'd%.0s' {1..64})
expected_workspace=$(printf 'e%.0s' {1..64})
proof=$state/native-local-recovery-verified
case "$mode" in
  wrong_cluster) printf '%s %s\n' "$old_sha" 00000000-0000-0000-0000-000000000000 > "$proof" ;;
  already_current) printf '%s %s\n' "$installed_sha" "$cluster_id" > "$proof" ;;
  *) printf '%s %s\n' "$old_sha" "$cluster_id" > "$proof" ;;
esac
chmod 600 "$proof"
printf '%s\n' native > "$state/install-mode"
cp "$proof" "$state/before"
mkdir -p "$state/fixture-source/app" "$state/fixture-source/scripts"
printf "%s\n" "exact source" > "$state/fixture-source/scripts/openbao_native_recovery.py"
abort() { echo "$*" >&2; exit 1; }
require_publisher_stage_source() { :; }
require_clean() { :; }
verify_native_ready() { :; }
verify_peer_inactive() { :; }
require_checkpoint_publisher_inactive() { :; }
confirm() { :; }
verify_recovery_terminal() { :; }
git() {
  if [[ "$3" = merge-base ]]; then return 0; fi
  if [[ "$3" = rev-parse ]]; then printf '%s\n' "$source_sha"; fi
  if [[ "$3" = archive ]]; then
    [[ "$4 $5 $6" = "$installed_sha app scripts" ]] || return 9
    tar -C "$state/fixture-source" -cf - app scripts
  fi
}
stat() {
  if [[ "$2" = %u:%a:%h ]]; then printf '1000:%s\n' "$(command stat -c %a:%h "$3")"
  else command stat "$@"; fi
}
publisher_workspace_identity() {
  if [[ "$mode" = identity_drift && -e "$state/called" ]]; then
    echo changed
  else
    printf '%s %s %s true\n' "$expected_workspace" "$image" '2026-12-22T00:00:00Z'
  fi
}
docker_local() {
  case "$1" in
    publisher-workspace-image-check) [[ "$2 $3" = "$image $installed_sha" ]];;
    run)
      touch "$state/called"
      [[ "$mode" != proof_failed ]] || return 42
      [[ "$*" = *"--read-only"* && "$*" = *"verify-install-recovery $cluster_id" ]]
      [[ "$*" != *"/workspace/kaori/app"* && "$*" != *"/workspace/kaori/scripts"* ]]
      local arg source_mount=''
      for arg in "$@"; do
        if [[ "$arg" = type=bind,source="$state"/.recovery-source.*,target=/workspace/kaori,readonly ]]; then
          source_mount=${arg#type=bind,source=}; source_mount=${source_mount%,target=/workspace/kaori,readonly}
        fi
      done
      [[ -n "$source_mount" && "$(cat "$source_mount/scripts/openbao_native_recovery.py")" = "exact source" ]]
      ;;
    *) return 1 ;;
  esac
}
""" + content + '\nrequalify_local_install_recovery\n',
             'fixture', str(target), mode],
            capture_output=True, text=True, check=False,
        )
        actual = (target / 'native-local-recovery-verified').read_text()
        previous = (target / 'before').read_text()
        assert (result.returncode == 0) == (mode in {'valid', 'already_current'}), (mode, result.stderr)
        if mode == 'valid':
            assert actual.startswith('a' * 40)
            assert (target / ('native-local-recovery-verified.pre-' + 'b' * 40)).read_text() == previous
        else:
            assert actual == previous
        assert (target / 'called').exists() == (mode in {'valid', 'proof_failed', 'identity_drift'})
        assert not list(target.glob('.recovery-source.*'))


def test_canonical_inventory_transition_accepts_only_reviewed_tree_and_exact_pin():
    import subprocess

    content = (ROOT / 'scripts/devcontainer/fresh-common.sh').read_text()
    helpers = content.split('canonical_inventory_transition_anchor() {', 1)[1].split(
        '# This never admits runtime source', 1,
    )[0]
    script = r"""
set -eu -o pipefail
mode=$1
root=/fixture
fixture_installed=a678475c44fcc922bc6ededf592a6e727465bead
fixture_anchor=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
fixture_candidate=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
git() {
    case "$3" in
      show) printf '%s %s\n' "$fixture_installed" "$fixture_anchor" ;;
      merge-base) [[ "$mode" != unrelated ]] ;;
      diff)
        if [[ "$4" = --quiet && "$5" = "$fixture_anchor" && "$6" = "$fixture_candidate" ]]; then
            [[ "$mode" != after_anchor_drift ]]
        elif [[ "$4" = --quiet && "$5" = cc655e611a23b6ffda62d541a1b495192392d940 ]]; then
            [[ "$mode" != extra_tree_change && "$mode" != recovery_valid && "$mode" != material_valid && "$mode" != browser_valid ]]
        elif [[ "$4" = --quiet && "$5" = 87e011145eee332bc635b13c3569ca3daf6623d5 ]]; then
            [[ "$mode" = recovery_valid ]]
        elif [[ "$4" = --quiet && "$5" = bbeafd5c9b304e12729c6633e5382769d4be6e68 ]]; then
            [[ "$mode" = material_valid ]]
        elif [[ "$4" = --quiet && "$5" = 887022927ea41844902fdde05527fb6cd8a94fa6 ]]; then
            [[ "$mode" = browser_valid ]]
        elif [[ "$4" = --name-only ]]; then
            # A generic tooling allowlist must not authorize the application file.
            printf 'app/infrastructure_automation/plan_routes.py\n'
        else
            return 1
        fi ;;
      *) return 1 ;;
    esac
}
"""
    script += '\ncanonical_inventory_transition_anchor() {' + helpers
    script += '\nportable_editor_canonical_inventory_source "$fixture_installed" "$fixture_candidate"'
    for mode in ('valid', 'recovery_valid', 'material_valid', 'browser_valid', 'unrelated', 'extra_tree_change', 'after_anchor_drift'):
        result = subprocess.run(['bash', '-c', script, 'fixture', mode], capture_output=True, check=False)
        assert (result.returncode == 0) == (mode in {'valid', 'recovery_valid', 'material_valid', 'browser_valid'}), (mode, result.stderr)


@pytest.mark.parametrize('case', ['exact', 'missing', 'symlink', 'switch_pending', 'other_action'])
def test_installed_signed_guard_admits_only_pending_failed_launch_recovery(tmp_path, case):
    import subprocess
    from pathlib import Path

    lifecycle = Path('scripts/devcontainer/lifecycle.sh').read_text()
    guard = lifecycle.split('\nrequire_installed() {', 1)[1].split('\n}\n', 1)[0]
    (tmp_path / 'publisher-web-switch.verified').write_text('fixture')
    (tmp_path / 'installed-source').write_text('a'*40)
    (tmp_path / 'cluster-id').write_text('12345678-1234-4234-8234-123456789abc')
    attempt = tmp_path / 'local-pending-publication-activation.pending'
    if case in ('exact', 'switch_pending', 'other_action'):
        attempt.write_text('fixture')
    elif case == 'symlink':
        attempt.symlink_to(tmp_path / 'publisher-web-switch.verified')
    if case == 'switch_pending':
        (tmp_path / 'publisher-web-switch.pending').write_text('fixture')
    cmd = 'abort() { exit 1; }\nrequire_installed() {' + guard + '\n}\nstate=$1\naction=$2\nrequire_installed'
    result = subprocess.run(['bash', '-c', cmd, 'fixture', str(tmp_path),
                             'start' if case == 'other_action' else 'inventory-publisher-failed-launch-reconcile'],
                            check=False)
    assert (result.returncode == 0) is (case == 'exact')


@pytest.mark.parametrize('case', ['clean', 'active_attempt', 'dispatch', 'enrollment_pending', 'cleanup_pending',
                                  'foreign_marker', 'running_writer', 'stopped_reviewer'])
def test_editor_return_requires_no_live_or_unresolved_publication(tmp_path, case):
    import subprocess

    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'require_editor_return_inactive() {' in script
    helper = script.split('require_editor_return_inactive() {', 1)[1].split('\n}', 1)[0]
    marker = {
        'active_attempt': 'local-pending-publication-activation.verified',
        'dispatch': 'local-pending-publication-dispatch.verified',
        'enrollment_pending': 'local-inventory-enrollment.pending',
        'cleanup_pending': 'failed-launch-cleanup.pending',
        'foreign_marker': 'local-pending-publication-activation.pending',
    }.get(case)
    if marker:
        path = tmp_path / marker
        if case == 'foreign_marker':
            path.symlink_to(tmp_path / 'missing')
        else:
            path.write_text('fixture')
    prefix = r"""
set -eu
state=$1; mode=$2; project=kaori-dev-fresh-vscode-1111111111111111
abort() { echo "$*" >&2; exit 1; }
docker_local() {
  case "$mode $*" in
    'running_writer '*native-inventory-publisher*) printf 'running\n' ;;
    'stopped_reviewer '*editor-inventory-pending-reviewer*) printf 'stopped\n' ;;
  esac
  return 0
}
"""
    result = subprocess.run(['bash', '-c', prefix + '\nrequire_editor_return_inactive() {' + helper
                             + '\n}\nrequire_editor_return_inactive', 'fixture', str(tmp_path), case],
                            capture_output=True, text=True, check=False)
    assert (result.returncode == 0) == (case == 'clean'), (case, result.stderr)


def test_return_action_reuses_existing_editor_start_instead_of_flask_or_provider_reset():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = lifecycle.split('  inventory-publisher-workspace-return-editor)\n', 1)[1].split('\n    ;;', 1)[0]
    assert 'read_verified_publisher_runtime_source' in action
    assert 'require_editor_return_inactive' in action
    assert 'verify_native_ready' in action
    assert 'require_same_source' not in action
    assert 'editor-build' in action
    assert 'publisher-editor-return.pending' in action
    assert 'publisher-web-switch.returned-' in action
    assert '--force-recreate workspace' in action
    assert 'verify_app' in action
    assert 'flask --app' not in action
    assert 'rm -v' not in action and 'down -v' not in action


def test_editor_return_build_has_same_client_egress_as_existing_start():
    import runpy

    host = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    for action, expected in (('start', 'bridge'), ('publisher-web-return-editor', 'bridge'),
                             ('publisher-web-resume', 'none'), ('publisher-web-repair-review', 'none')):
        args = host['operator_args']('/var/run/docker.sock', 'a'*64, 'operator:sha', action)
        assert args[args.index('--network') + 1] == expected


@pytest.mark.parametrize('case', [
    'legacy', 'pointer', 'repeat', 'missing', 'bad_archive', 'unsigned', 'foreign_source',
    'image_drift', 'editor_drift', 'multiple', 'pending_return', 'foreign_pointer',
])
def test_returned_editor_reentry_uses_only_durable_signed_predecessor(tmp_path, case):
    import hashlib
    import subprocess

    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = lifecycle.split('publisher_returned_predecessor() {', 1)[1].split('\n}', 1)[0]
    old_image = 'sha256:' + 'b' * 64
    editor_image = 'sha256:' + 'c' * 64
    source = 'd' * 40
    recorded = 'e' * 40
    fingerprint = 'f' * 64
    packet = b'protected signed decision'
    signed = hashlib.sha256(packet).hexdigest()
    archive_raw = f"{'a' * 40} {recorded} cluster {old_image} {fingerprint} signed-v1:{signed}\n".encode()
    if case == 'unsigned':
        archive_raw = archive_raw.replace(f' signed-v1:{signed}'.encode(), b'')
    digest = hashlib.sha256(archive_raw).hexdigest()
    path = tmp_path / f'publisher-web-switch.returned-{digest}.verified'
    if case != 'missing':
        path.write_bytes(archive_raw + (b'tamper' if case == 'bad_archive' else b''))
        path.chmod(0o600)
    if case in ('multiple', 'repeat'):
        other = tmp_path / ('publisher-web-switch.returned-' + '1' * 64 + '.verified')
        other.write_bytes(b'prior archived return')
        other.chmod(0o600)
    if case in ('pointer', 'repeat', 'foreign_pointer'):
        pointer = tmp_path / 'publisher-editor-return.verified'
        pointer.write_text(f"{digest} {source} {old_image} "
                           f"{'sha256:' + '9' * 64 if case == 'foreign_pointer' else editor_image}\n")
        pointer.chmod(0o600)
    if case == 'pending_return':
        (tmp_path / 'publisher-editor-return.pending').write_text('interrupted')
    script = r"""
set -eu -o pipefail
state=$1; scenario=$2; root=$state; source_sha=$3; installed_sha=$(printf 'a%.0s' {1..40})
cluster_id=cluster; project=kaori-dev-fresh-vscode-1111111111111111
editor_image=$4; old_image=$5; expected_fingerprint=$6; recorded=$7
observed="container $editor_image start true"
abort() { echo "$*" >&2; exit 1; }
stat() {
    if [[ "$2" = %u:%a:%h ]]; then printf '1000:%s\n' "$(command stat -c %a:%h "$3")"
    else command stat "$@"; fi
}
git() { [[ "$3" = merge-base && "$scenario" != foreign_source ]]; }
portable_editor_source_compatible() { return 0; }
require_editor_return_inactive() { :; }
publisher_workspace_identity() { printf '%s\n' "$observed"; }
verify_returned_editor_identity() {
    [[ "$scenario" != editor_drift && "$return_editor_image" = "$editor_image" ]]
}
read_publisher_workspace_receipt() {
    read -r _ _ _ candidate fingerprint publisher_workspace_approval < "$1"
    [[ "$2" = "$recorded" && "$candidate" = "$old_image" ]]
}
docker_local() {
    if [[ "$1" = image && "$2" = inspect ]]; then printf '%s\n' "$editor_image"
    elif [[ "$1" = publisher-workspace-image-check ]]; then
        [[ "$scenario" != image_drift && "$2" = "$old_image" && "$3" = "$recorded" ]]
    else return 1; fi
}
"""
    result = subprocess.run(['bash', '-c', script + '\npublisher_returned_predecessor() {' + helper
                             + '\n}\npublisher_returned_predecessor "$observed"',
                             'fixture', str(tmp_path), case, source, editor_image, old_image, fingerprint, recorded],
                            capture_output=True, text=True, check=False)
    assert (result.returncode == 0) is (case in ('legacy', 'pointer', 'repeat')), (case, result.stderr)
    if result.returncode == 0:
        assert result.stdout.strip() == fingerprint


def test_reentry_reuses_protected_material_and_preserves_old_decision_before_switch():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    prerequisites = lifecycle.split('publisher_workspace_review_prerequisites() {', 1)[1].split('\n}', 1)[0]
    stage = lifecycle.split('  inventory-publisher-workspace-stage-decision)\n', 1)[1].split('\n    ;;', 1)[0]
    switch = lifecycle.split('  inventory-publisher-workspace-switch)\n', 1)[1].split('\n    ;;', 1)[0]
    returned = lifecycle.split('  inventory-publisher-workspace-return-editor)\n', 1)[1].split('\n    ;;', 1)[0]
    assert 'publisher_returned_predecessor "$observed"' in prerequisites
    assert 'publisher-web-review-material' in prerequisites
    assert 'publisher_workspace_review_prerequisites "$original" verify' in stage
    assert 'publisher_returned_predecessor "$original" pin' in stage
    assert 'pin_publisher_workspace_decision' in switch
    assert 'publisher_workspace_review_prerequisites "$before" verify' in switch
    assert 'publisher-editor-return.verified' in returned


@pytest.mark.parametrize('case', ['pin', 'repeat', 'tamper', 'conflict', 'symlink'])
def test_workspace_decision_pin_survives_staging_replacement(tmp_path, case):
    import hashlib
    import subprocess

    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = lifecycle.split('pin_publisher_workspace_decision() {', 1)[1].split('\n}', 1)[0]
    old = b'exact original decision'
    decision = tmp_path / 'publisher-workspace-switch-decision.json'
    decision.write_bytes(old if case != 'tamper' else b'other decision')
    decision.chmod(0o444)
    fingerprint = hashlib.sha256(old).hexdigest()
    pinned = tmp_path / f'publisher-workspace-switch-decision.{fingerprint}.json'
    if case in ('repeat', 'conflict'):
        pinned.write_bytes(old if case == 'repeat' else b'conflict')
        pinned.chmod(0o444)
    if case == 'symlink':
        pinned.symlink_to(decision)
    script = r"""
set -eu -o pipefail
state=$1; decision=$2; digest=$3
stat() {
    if [[ "$2" = %u:%a:%h ]]; then printf '1000:%s\n' "$(command stat -c %a:%h "$3")"
    else command stat "$@"; fi
}
"""
    result = subprocess.run(['bash', '-c', script + '\npin_publisher_workspace_decision() {' + helper
                             + '\n}\npin_publisher_workspace_decision "$decision" "$digest"',
                             'fixture', str(tmp_path), str(decision), fingerprint],
                            capture_output=True, text=True, check=False)
    assert (result.returncode == 0) is (case in ('pin', 'repeat')), (case, result.stderr)
    if result.returncode == 0:
        decision.unlink()
        decision.write_bytes(b'fresh decision')
        assert pinned.read_bytes() == old and pinned.stat().st_nlink == 1
