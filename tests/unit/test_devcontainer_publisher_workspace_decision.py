from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

NOW = datetime(2026, 12, 20, 7, tzinfo=UTC)


@pytest.fixture
def case():
    from scripts.devcontainer import publisher_workspace_decision as approval

    current = approval.WorkspaceTransition(
        target='kaori-dev-fresh-vscode-' + 'a' * 16,
        cluster='a1aaae88-0a9c-49d8-95a3-a38b48f46762',
        installed_source='b' * 40,
        candidate_source='c' * 40,
        original_image='sha256:' + 'd' * 64,
        candidate_image='sha256:' + 'e' * 64,
    )
    return approval, current, Ed25519PrivateKey.generate()


def test_workspace_transition_approval_is_exact_time_limited_and_not_publication(case):
    approval, current, key = case
    shown = []

    def confirm(summary, phrase):
        shown.append(summary)
        return phrase

    packet = approval.review_workspace_decision(current, confirm=confirm, sign=key.sign, clock=lambda: NOW)
    verified = approval.verify_workspace_decision(
        packet, current=current, verification_key=key.public_key(), now=NOW,
    )
    assert verified == current
    assert len(shown) == 1 and current.candidate_image in shown[0] and current.candidate_source in shown[0]
    assert 'does not enroll a publisher' in shown[0]


@pytest.mark.parametrize('drift', [
    'target', 'cluster', 'installed_source', 'candidate_source', 'original_image', 'candidate_image',
    'expiry', 'wrong_signer', 'extra_authority', 'duplicate_field',
])
def test_workspace_transition_cannot_be_reused_for_another_scope(case, drift):
    approval, current, key = case
    packet = approval.review_workspace_decision(
        current, confirm=lambda _summary, phrase: phrase, sign=key.sign, clock=lambda: NOW,
    )
    replacements = {
        'target': 'kaori-dev-fresh-vscode-' + 'f' * 16,
        'cluster': 'b2bbbe88-0a9c-49d8-95a3-a38b48f46762',
        'installed_source': 'd' * 40,
        'candidate_source': 'e' * 40,
        'original_image': 'sha256:' + 'a' * 64,
        'candidate_image': 'sha256:' + 'f' * 64,
    }
    live = replace(current, **{drift: replacements[drift]}) if drift in replacements else current
    verifier = Ed25519PrivateKey.generate().public_key() if drift == 'wrong_signer' else key.public_key()
    clock = NOW + timedelta(minutes=5) if drift == 'expiry' else NOW
    if drift == 'extra_authority':
        packet = packet[:-1] + b',"publication_authorized":true}'
    elif drift == 'duplicate_field':
        packet = b'{"action":"switch_publisher_workspace",' + packet[1:]
    with pytest.raises(ValueError):
        approval.verify_workspace_decision(packet, current=live, verification_key=verifier, now=clock)


def test_workspace_transition_signing_refuses_cancel_and_does_not_call_signer(case):
    approval, current, _ = case
    with pytest.raises(ValueError):
        approval.review_workspace_decision(
            current, confirm=lambda _summary, _phrase: '',
            sign=lambda _statement: pytest.fail('Signing must wait for exact affirmative confirmation.'),
            clock=lambda: NOW,
        )


@pytest.mark.parametrize('pin_kind', ['matching', 'missing', 'different'])
def test_workspace_transition_uses_only_the_installed_read_only_signing_pin(case, monkeypatch, pin_kind):
    from pathlib import Path

    from app.security import authority_files

    approval, current, key = case
    packet = approval.review_workspace_decision(
        current, confirm=lambda _summary, phrase: phrase, sign=key.sign, clock=lambda: NOW,
    )
    chosen = key if pin_kind != 'different' else Ed25519PrivateKey.generate()
    pin = None if pin_kind == 'missing' else chosen.public_key().public_bytes_raw().hex().encode('ascii') + b'\n'

    def read(directory, name, *, max_bytes):
        assert (directory, name, max_bytes) == (Path('/run/kaori/issuer-authority'), 'root.pub', 65)
        return pin

    monkeypatch.setattr(authority_files, 'read_authority_file', read)
    if pin_kind == 'matching':
        assert approval.verify_pinned_workspace_decision(packet, current=current, now=NOW) == current
    else:
        with pytest.raises(ValueError):
            approval.verify_pinned_workspace_decision(packet, current=current, now=NOW)


def test_installer_stages_only_a_verified_decision_without_switching_workspace():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    lifecycle = (root / 'scripts/devcontainer/lifecycle.sh').read_text()
    stage = lifecycle.split('\n  inventory-publisher-workspace-stage-decision)', 1)[1].split(
        '\n  inventory-publisher-workspace-switch)', 1
    )[0]
    for check in ('require_clean', 'merge-base --is-ancestor', 'publisher_workspace_identity', 'publisher-workspace-image-check',
                  'native-local-recovery-verified', 'verify_native_ready', 'verify_pinned_workspace_decision'):
        assert stage.index(check) < stage.index('ln -T')
    assert '<&7' in stage
    assert 'publisher-workspace-switch "$candidate"' not in stage
    assert 'publisher-web-switch.pending' not in stage


@pytest.mark.parametrize('verification', ['accepted', 'denied', 'drift', 'renewed', 'bad_renewal'])
def test_installer_decision_stage_writes_only_after_verified_stable_workspace(tmp_path, verification):
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    source = (root / 'scripts/devcontainer/lifecycle.sh').read_text()
    branch = source.split('\n  inventory-publisher-workspace-stage-decision)', 1)[1].split(
        '\n    ;;', 1
    )[0]
    installed = 'b' * 40
    cluster = 'a1aaae88-0a9c-49d8-95a3-a38b48f46762'
    recovery = tmp_path / 'native-local-recovery-verified'
    recovery.write_text(f'{installed} {cluster}\n')
    recovery.chmod(0o600)
    (tmp_path / 'install-mode').write_text('native\n')
    decision = tmp_path / 'publisher-workspace-switch-decision.json'
    if verification in {'renewed', 'bad_renewal'}:
        decision.write_bytes(b'earlier decision')
        decision.chmod(0o444)
    fixture = """
set -euo pipefail
state=$1; verification=$2; installed_sha=$3; cluster_id=$4; root=$state
source_sha=$(printf 'c%.0s' {1..40})
project=kaori-dev-fresh-vscode-aaaaaaaaaaaaaaaa
KAORI_PORTABLE_PROJECT=$project
fixture_original="original sha256:$(printf 'd%.0s' {1..64})"
candidate_fixture="sha256:$(printf 'e%.0s' {1..64})"
abort() { printf '%s\\n' "$*" >&2; exit 1; }
require_installed() { :; }
require_clean() { :; }
require_checkpoint_publisher_inactive() { :; }
verify_native_ready() { :; }
publisher_workspace_review_prerequisites() { [[ "$1" = "$fixture_original" && "$2" = verify ]]; }
stat() {
  if [[ "$2" = %u:%a:%h ]]; then
    printf '1000:%s\\n' "$(command stat -c %a:%h "$3")"
  else
    command stat "$@"
  fi
}
git() {
  case "$3" in
    ls-files|merge-base) : ;;
    rev-parse) printf '%s\\n' "$source_sha" ;;
    *) return 2 ;;
  esac
}
publisher_workspace_identity() {
  if [[ "$verification" = drift && -e "$state/changed" ]]; then printf 'different\\n'
  else printf '%s\\n' "$fixture_original"; fi
}
docker_local() {
  case "$1" in
    publisher-workspace-image-check) [[ "$2" = "$candidate_fixture" && "$3" = "$source_sha" ]] ;;
    exec)
      [[ "$verification" != denied && "$verification" != bad_renewal ]] || return 1
      cat
      if [[ "$verification" = drift ]]; then touch "$state/changed"; fi ;;
    *) abort 'unexpected runtime operation' ;;
  esac
}
set -- "$candidate_fixture"
"""
    selector = source[source.index('\npublisher_switch_decision_path()'):
                      source.index('\npublisher_successor_archive()')]
    run = subprocess.run(
        ['bash', '-c', fixture + selector + branch, 'fixture', str(tmp_path), verification, installed, cluster],
        input=b'verifier fixture', capture_output=True, check=False,
    )
    decision = tmp_path / 'publisher-workspace-switch-decision.json'
    if verification in {'accepted', 'renewed'}:
        assert run.returncode == 0, run.stderr
        assert decision.read_bytes() == b'verifier fixture' and decision.stat().st_mode & 0o777 == 0o444
    elif verification == 'bad_renewal':
        assert run.returncode != 0
        assert decision.read_bytes() == b'earlier decision'
        assert b'preserve previously staged' not in run.stderr
    else:
        assert run.returncode != 0 and not decision.exists()
    assert not (tmp_path / 'publisher-web-switch.pending').exists()
    assert not list(tmp_path.glob('.publisher-workspace-decision.*'))


@pytest.mark.parametrize('case', ['valid', 'expired', 'symlink', 'changed', 'missing'])
def test_switch_revalidates_the_staged_decision_against_the_running_workspace(tmp_path, case):
    import hashlib
    import subprocess
    from pathlib import Path

    lifecycle = (Path(__file__).resolve().parents[2] / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = lifecycle.partition('\nverify_staged_publisher_workspace_decision()')[2].partition('\npublisher_original_workspace_intact()')[0]
    payload = b'test-only signed decision'
    decision = tmp_path / 'publisher-workspace-switch-decision.json'
    if case == 'symlink':
        target = tmp_path / 'other'
        target.write_bytes(payload)
        target.chmod(0o444)
        decision.symlink_to(target)
    elif case != 'missing':
        decision.write_bytes(payload)
        decision.chmod(0o444)
    fixture = r"""
set -eu -o pipefail
state=$1; defect=$2; root=$state
project=kaori-dev-fresh-vscode-aaaaaaaaaaaaaaaa
source_sha=expected-head; installed_sha=installed; cluster_id=cluster; candidate=candidate
require_clean() { :; }
git() { printf '%s\n' "$source_sha"; }
if [[ "$defect" = changed ]]; then touch "$state/changed"; fi
publisher_workspace_identity() {
  [[ ! -f "$state/changed" ]] || return 1
  printf 'original image started true\n'
}
stat() {
  if [[ "$2" = %u:%a:%h ]]; then
    printf '1000:%s\n' "$(command stat -c %a:%h "$3")"
  else
    command stat "$@"
  fi
}
docker_local() {
  [[ "$1 $2 $3 $4" = 'exec -i -u 1000' && "$5" = original ]] || return 1
  [[ "${*: -4}" = '--original-image image --candidate-image candidate' ]] || return 1
  [[ "$defect" != expired ]] || return 1
  cat
}
"""
    command = fixture + '\nverify_staged_publisher_workspace_decision()' + helper
    command += '\nverify_staged_publisher_workspace_decision "$state/publisher-workspace-switch-decision.json" "original image started true"'
    result = subprocess.run(['bash', '-c', command, 'fixture', str(tmp_path), case], capture_output=True, text=True)
    assert (result.returncode == 0) == (case == 'valid'), result.stderr
    if case == 'valid':
        assert result.stdout.strip() == hashlib.sha256(payload).hexdigest()


def test_same_signed_decision_is_required_before_pending_and_before_compose_switch():
    from pathlib import Path

    lifecycle = (Path(__file__).resolve().parents[2] / 'scripts/devcontainer/lifecycle.sh').read_text()
    switch = lifecycle.split('\n  inventory-publisher-workspace-switch)', 1)[1].split(
        '\n  inventory-publisher-workspace-reconcile)', 1
    )[0]
    early, after = switch.split("confirm 'Switch only", 1)
    assert 'verify_staged_publisher_workspace_decision' in early
    fresh, later = after.split('> "$pending"', 1)
    assert 'verify_staged_publisher_workspace_decision' in fresh
    assert 'fresh_decision_digest" = "$decision_digest' in fresh
    assert 'publisher-workspace-switch "$candidate" "$source_sha"' in later


@pytest.mark.parametrize('mode', ['approved', 'cancelled', 'foreign', 'stage_rejected'])
def test_operator_signs_and_stages_only_the_live_workspace_manifest(case, mode):
    from dataclasses import asdict
    from types import SimpleNamespace

    approval, current, key = case
    events = []

    def collect():
        events.append('collect')
        manifest = asdict(current)
        if mode == 'foreign':
            manifest['candidate_source'] = 'f' * 40
        return manifest

    def confirm(summary, phrase):
        events.append('confirm')
        assert current.candidate_image in summary and current.original_image in summary
        return '' if mode == 'cancelled' else phrase

    def sign(statement):
        events.append('sign')
        return key.sign(statement)

    def stage(raw):
        events.append('stage')
        assert approval.verify_workspace_decision(raw, current=current, verification_key=key.public_key(), now=NOW)
        return SimpleNamespace(returncode=int(mode == 'stage_rejected'))

    expected = ['collect', 'confirm', 'sign', 'stage']
    if mode == 'approved':
        approval.authorize_and_stage_workspace_decision(
            target=current.target, candidate_source=current.candidate_source, candidate_image=current.candidate_image,
            collect=collect, confirm=confirm, sign=sign, stage=stage, clock=lambda: NOW,
        )
    else:
        with pytest.raises(ValueError):
            approval.authorize_and_stage_workspace_decision(
                target=current.target, candidate_source=current.candidate_source, candidate_image=current.candidate_image,
                collect=collect, confirm=confirm, sign=sign, stage=stage, clock=lambda: NOW,
            )
        expected = {'cancelled': ['collect', 'confirm'], 'foreign': ['collect'], 'stage_rejected': expected}[mode]
    assert events == expected
