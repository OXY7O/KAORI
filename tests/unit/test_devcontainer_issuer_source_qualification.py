"""Issuer preparation may use only the reviewed returned-editor successor."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ('mode', 'allowed'),
    [
        ('exact', True),
        ('reviewed_return', True),
        ('unrelated_return', False),
        ('unrelated_source', False),
        ('unreviewed_drift', False),
        ('missing_pin', False),
        ('wrong_pin', False),
        ('later_drift', False),
        ('missing_return', False),
        ('identity_drift', False),
        ('not_portable', False),
        ('wrong_action', False),
    ],
)
def test_issuer_source_gate_preserves_exact_return_binding(tmp_path, mode, allowed):
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helpers = lifecycle.partition('\nissuer_receipt_source_compatible()')[2].partition(
        '\nrequire_publisher_stage_source()'
    )[0]
    assert helpers, 'issuer preparation requires its narrowly scoped source qualification'
    script = r"""
set -euo pipefail
mode=$1; state=$2; root=$state
project=kaori-dev-fresh-vscode-0123456789abcdef
KAORI_PORTABLE_PROJECT=$project
installed_sha=$(printf 'a%.0s' {1..40})
source_sha=$(printf 'b%.0s' {1..40})
returned_source=cf40c572df61541738beec5d6c08be467107d128
action=issuer-receipt-prepare
case "$mode" in
  exact) source_sha=$installed_sha;;
  not_portable) KAORI_PORTABLE_PROJECT=other;;
  wrong_action) action=inventory-publisher-stage;;
esac
abort() { echo "$*" >&2; exit 1; }
require_installed() { :; }
require_clean() { :; }
require_same_source() { [[ "$installed_sha" = "$source_sha" ]] || abort "source differs"; }
portable_editor_source_compatible() {
  [[ "$1" = "$installed_sha" && "$2" = "$returned_source" && "$mode" != unrelated_return ]]
}
git() {
  case "$3" in
    merge-base) [[ "$mode" != unrelated_source ]];;
    diff) [[ "$mode" != unreviewed_drift ]] &&
          { [[ "$mode" != later_drift ]] || [[ "$*" != *issuer-tooling-transition.tsv* ]]; };;
    show)
      [[ "$mode" != missing_pin ]] || return 1
      [[ "$mode" != wrong_pin ]] || { printf 'invalid pin\n'; return; }
      printf '%s %s\n' "$returned_source" "$(printf 'c%.0s' {1..40})";;
    ls-files) :;;
    *) return 1;;
  esac
}
publisher_workspace_identity() {
  printf 'workspace sha256:image running\n'
}
publisher_returned_predecessor() {
  [[ "$2" = issuer && "$mode" != missing_return ]] || return 1
  issuer_receipt_source_compatible "$returned_source"
}
publisher_original_workspace_intact() { [[ "$mode" != identity_drift ]]; }
"""
    script += '\nissuer_receipt_source_compatible()' + helpers
    script += '\nrequire_issuer_receipt_source\n'
    result = subprocess.run(
        ['bash', '-c', script, 'fixture', mode, str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is allowed, (mode, result.stderr)


def test_issuer_path_does_not_expand_shared_source_gate():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = lifecycle.split('  issuer-receipt-prepare)\n', 1)[1].split('\n    ;;', 1)[0]
    assert 'require_issuer_receipt_source' in action
    assert action.index('require_issuer_receipt_source') < action.index('verify_registration')
    shared = lifecycle.split('require_same_source() {', 1)[1].split('\n}', 1)[0]
    assert 'issuer' not in shared


@pytest.mark.parametrize(
    ('mode', 'allowed'),
    [
        ('good', True),
        ('missing_pointer', False),
        ('pending', False),
        ('tampered', False),
        ('unsigned', False),
        ('wrong_pin', False),
        ('wrong_editor', False),
        ('wrong_action', False),
    ],
)
def test_issuer_uses_only_committed_signed_editor_return(tmp_path, mode, allowed):
    import hashlib

    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = lifecycle.split('publisher_returned_predecessor() {', 1)[1].split('\n}', 1)[0]
    original = 'sha256:' + 'a' * 64
    editor = 'sha256:' + 'b' * 64
    returned = 'c' * 40
    raw = (
        f'{"d" * 40} {returned} cluster {original} {"e" * 64}'
        f' {"unsigned" if mode == "unsigned" else "signed-v1:" + "f" * 64}\n'
    ).encode()
    digest = hashlib.sha256(raw).hexdigest()
    archive = tmp_path / f'publisher-web-switch.returned-{digest}.verified'
    archive.write_bytes(raw + (b'tampered' if mode == 'tampered' else b''))
    archive.chmod(0o600)
    if mode != 'missing_pointer':
        pointer = tmp_path / 'publisher-editor-return.verified'
        pointer.write_text(f'{digest} {returned} {original} {editor}\n')
        pointer.chmod(0o600)
    if mode == 'pending':
        (tmp_path / 'publisher-editor-return.pending').touch()
    script = r"""
set -eu -o pipefail
state=$1; scenario=$2; root=$state
source_sha=$3; installed_sha=$(printf 'd%.0s' {1..40})
project=kaori-dev-fresh-vscode-0123456789abcdef
action=issuer-receipt-prepare
[[ "$scenario" != wrong_action ]] || action=inventory-publisher-stage
editor_image=$4; old_image=$5
observed="container $editor_image start true"
abort() { echo "$*" >&2; exit 1; }
stat() {
  if [[ "$2" = %u:%a:%h ]]; then printf '1000:%s\n' "$(command stat -c %a:%h "$3")"; else command stat "$@"; fi
}
git() { [[ "$3" = merge-base ]]; }
portable_editor_source_compatible() { return 1; }
issuer_receipt_source_compatible() { [[ "$scenario" != wrong_pin && "$1" = "$source_sha" ]]; }
require_editor_return_inactive() { :; }
publisher_workspace_identity() { printf '%s\n' "$observed"; }
verify_returned_editor_identity() { [[ "$scenario" != wrong_editor && "$return_editor_image" = "$editor_image" ]]; }
read_publisher_workspace_receipt() {
  read -r _ _ _ candidate fingerprint publisher_workspace_approval < "$1"
  [[ "$2" = "$source_sha" && "$candidate" = "$old_image" ]]
}
docker_local() {
  if [[ "$1" = image && "$2" = inspect ]]; then printf '%s\n' "$editor_image"
  elif [[ "$1" = publisher-workspace-image-check ]]; then [[ "$2" = "$old_image" && "$3" = "$source_sha" ]]
  else return 1; fi
}
"""
    script += '\npublisher_returned_predecessor() {' + helper
    script += '\n}\npublisher_returned_predecessor "$observed" issuer'
    result = subprocess.run(
        ['bash', '-c', script, 'fixture', str(tmp_path), mode, returned, editor, original],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is allowed, (mode, result.stderr)
    if allowed:
        assert result.stdout.strip() == 'e' * 64


@pytest.mark.parametrize(
    ('mode', 'allowed'),
    [
        ('exact', True),
        ('current_holding', True),
        ('registration_holding', True),
        ('registration_holding_wrong_tree', False),
        ('current_holding_wrong_tree', False),
        ('wrong_tree', False),
        ('wrong_baseline', False),
        ('other_source', False),
        ('unrelated_delta', False),
        ('missing_policy', False),
        ('wrong_action', False),
        ('extra_field', False),
    ],
)
def test_holding_renewal_pin_covers_full_exact_tree(mode, allowed):
    import hashlib

    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = lifecycle.split('issuer_holding_renewal_source_compatible() {', 1)[1].split('\n}', 1)[0]
    rows = '100644 blob ' + 'a' * 40 + '\tapp/issuer.py\n'
    digest = hashlib.sha256(rows.encode()).hexdigest()
    # The fake Git exposes only the exact source checks used by the gate.
    script = r"""
set -euo pipefail
mode=$1; expected=$2; root=/fixture; source_sha=$(printf 'c%.0s' {1..40}); action=issuer-receipt-prepare
[[ "$mode" != wrong_action ]] || action=other
git() {
  case "$3" in
    show)
      [[ "$mode" != missing_policy ]] || return 1
      baseline=25a17759e88577bc594f47d570575768d9da8322
      if [[ "$mode" = current_holding* ]]; then baseline=9ad89067a8a02cca5a21adbd783a32a268000f38; fi
      if [[ "$mode" = registration_holding* ]]; then baseline=f8aacf673f3e57ad70b0a98f31c2124542d1a4f1; fi
      [[ "$mode" != wrong_baseline ]] || baseline=$(printf 'b%.0s' {1..40})
      pin=$expected
      [[ "$mode" != wrong_tree && "$mode" != current_holding_wrong_tree && "$mode" != registration_holding_wrong_tree ]] || pin=$(printf '0%.0s' {1..64})
      printf '%s %s' "$baseline" "$pin"
      [[ "$mode" != extra_field ]] || printf ' extra'
      printf '\n';;
    merge-base) [[ "$mode" != other_source ]];;
    diff) [[ "$mode" != unrelated_delta ]];;
    ls-tree)
      printf '100644 blob %s\tapp/issuer.py\n' "$(printf 'a%.0s' {1..40})"
      printf '100644 blob %s\tscripts/devcontainer/issuer-renewal-holding-transition.tsv\n' "$(printf 'b%.0s' {1..40})";;
    *) return 1;;
  esac
}
"""
    script += (
        '\nissuer_holding_renewal_source_compatible() {' + helper + '\n}\nissuer_holding_renewal_source_compatible\n'
    )
    result = subprocess.run(
        ['bash', '-c', script, 'fixture', mode, digest], capture_output=True, text=True, check=False
    )
    assert (result.returncode == 0) is allowed, (mode, result.stderr)


def test_registration_helper_mounts_current_application_and_script_dependencies_readonly():
    import yaml

    compose = yaml.load((ROOT / '.devcontainer/compose.fresh-native.yml').read_text(), Loader=yaml.BaseLoader)
    for name in ('native-registration', 'native-issuer-receipt-prepare'):
        service = compose['services'][name]
        assert './app:/workspace/kaori/app:ro' in service['volumes']
        assert './scripts:/workspace/kaori/scripts:ro' in service['volumes']
        assert service['read_only'] == 'true'
        assert service['user'] == '1000:1000'
        assert service['cap_drop'] == ['ALL']
        assert 'docker.sock' not in str(service['volumes'])
    assert compose['services']['native-registration']['network_mode'] == 'service:native-registration-proxy'
    assert compose['services']['native-issuer-receipt-prepare']['network_mode'] == 'service:native-checkpoint-proxy'
