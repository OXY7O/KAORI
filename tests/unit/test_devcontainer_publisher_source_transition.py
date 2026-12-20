"""The publisher source transition must not change the native installed receipt."""

from pathlib import Path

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
           else printf 'scripts/devcontainer/lifecycle.sh\n'; fi ;;
        *) return 1 ;;
    esac
}
docker_local() { [[ "$*" = "publisher-workspace-image-check $image $recorded" ]]; }
verify_ready_publisher_workspace() { [[ "$mode" != image_drift && "$1 $2" = "$image certificate" ]]; }
"""
    script += '\nread_verified_publisher_runtime_source()' + helper
    script += '\nrequire_publisher_enrollment_source\nprintf "%s\\n" "$publisher_admitted_workspace_image"'
    for mode in ('valid', 'legacy', 'bad_receipt', 'unrelated', 'app_changed', 'image_drift'):
        result = subprocess.run(
            ['bash', '-c', script, 'fixture', str(tmp_path), mode],
            capture_output=True, text=True, check=False,
        )
        assert (result.returncode == 0) == (mode in {'valid', 'legacy'}), (mode, result.stderr)
        if mode == 'valid':
            assert result.stdout.strip() == 'sha256:' + 'b' * 64
        elif mode == 'legacy':
            assert not result.stdout.strip()
