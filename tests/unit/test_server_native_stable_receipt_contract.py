"""Same-digest native stable receipt transformation contracts (#5117)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RELEASE_STATE = ROOT / 'deploy/server/release-state.sh'
IMAGE = 'ghcr.io/oxy7o/kaori@sha256:' + 'a' * 64
SHA = 'b' * 40
DATE = '2026-12-12T13:48:29.123456789Z'
RC = 'v0.3.0-rc.27'
STABLE = '0.3.0'


def receipt_text(version: str = '0.3.0-rc.27') -> str:
    return f'KAORI_IMAGE={IMAGE}\nAPP_VERSION={version}\nAPP_BUILD_SHA={SHA}\nAPP_BUILD_DATE={DATE}\n'


def render(receipt: Path, identity: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            'bash',
            '-c',
            'set -Eeuo pipefail; source "$1"; shift; render_native_stable_release_receipt "$@"',
            'bash',
            str(RELEASE_STATE),
            str(receipt),
            *identity,
        ],
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )


def test_same_digest_stable_receipt_is_rendered_without_mutating_source(tmp_path: Path) -> None:
    receipt = tmp_path / 'candidate-release.env'
    receipt.write_text(receipt_text(), encoding='utf-8')
    result = render(receipt, [IMAGE, SHA, RC, STABLE, DATE])
    assert result.returncode == 0, result.stderr
    assert result.stdout == receipt_text(STABLE)
    assert receipt.read_text(encoding='utf-8') == receipt_text()
    assert list(tmp_path.iterdir()) == [receipt]


@pytest.mark.parametrize(
    ('index', 'value'),
    [
        (0, 'ghcr.io/oxy7o/kaori@sha256:' + 'c' * 64),
        (0, 'docker.io/oxy7o/kaori@sha256:' + 'a' * 64),
        (1, 'd' * 40),
        (2, 'v0.3.0-rc.26'),
        (2, 'v0.3.0'),
        (3, '0.4.0'),
        (3, '0.03.0'),
        (3, '0.3.0-rc.27'),
        (4, '2026-12-13T00:00:00Z'),
        (4, DATE + '\\nAPP_VERSION=0.3.0'),
    ],
)
def test_foreign_or_malformed_identity_emits_no_receipt(tmp_path: Path, index: int, value: str) -> None:
    receipt = tmp_path / 'candidate-release.env'
    receipt.write_text(receipt_text(), encoding='utf-8')
    identity = [IMAGE, SHA, RC, STABLE, DATE]
    identity[index] = value
    result = render(receipt, identity)
    assert result.returncode != 0
    assert not result.stdout
    assert receipt.read_text(encoding='utf-8') == receipt_text()


@pytest.mark.parametrize('fault', ['duplicate', 'extra', 'missing', 'stable', 'symlink', 'absent'])
def test_noncanonical_candidate_receipt_is_rejected(tmp_path: Path, fault: str) -> None:
    receipt = tmp_path / 'candidate-release.env'
    content = receipt_text()
    if fault == 'duplicate':
        content += 'APP_VERSION=0.3.0-rc.27\n'
    elif fault == 'extra':
        content += 'EXTRA=value\n'
    elif fault == 'missing':
        content = content.split('APP_BUILD_DATE=')[0]
    elif fault == 'stable':
        content = receipt_text(STABLE)
    if fault == 'symlink':
        original = tmp_path / 'original'
        original.write_text(content, encoding='utf-8')
        receipt.symlink_to(original)
    elif fault != 'absent':
        receipt.write_text(content, encoding='utf-8')
    result = render(receipt, [IMAGE, SHA, RC, STABLE, DATE])
    assert result.returncode != 0
    assert not result.stdout
    if fault != 'absent':
        assert receipt.read_text(encoding='utf-8') == content


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'wrong-project',
        'wrong-stable',
        'wrong-rc',
        'wrong-source',
        'wrong-image',
        'wrong-main',
        'wrong-profile',
        'wrong-cluster',
        'wrong-checkpoint',
        'wrong-run',
        'wrong-attempt',
        'foreign-evidence',
        'dev-policy',
        'extra-line',
        'symlink',
        'public-mode',
        'hardlink',
        'missing',
    ],
)
def test_production_intent_matches_private_exact_admission(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
policy="$2"
fault="$3"
project=kaori-app-cloud
sha=$(printf 'a%.0s' {1..40})
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'b%.0s' {1..64})
version=v0.3.0-rc.27
stable=0.3.0
main=$(printf 'c%.0s' {1..40})
profile=$(printf 'd%.0s' {1..64})
cluster=12345678-1234-1234-1234-123456789abc
checkpoint=$(printf 'e%.0s' {1..64})
run=1234
attempt=1
evidence=https://github.com/OXY7O/KAORI/issues/6295#issuecomment-1234
original=$(native_cloud_stable_intent_identity "$stable" "$main" "$checkpoint" "$run" "$attempt")
[[ "$original" = "production $project $sha $image $version $stable $main $profile $cluster $checkpoint $run $attempt" ]]
(umask 077; printf '%s %s\n' "$original" "$evidence" > "$policy")
case "$fault" in
  valid) ;;
  wrong-project) project=kaori-app-uat-test ;;
  wrong-stable) stable=0.4.0 ;;
  wrong-rc) version=v0.3.0-rc.26 ;;
  wrong-source) sha=$(printf 'f%.0s' {1..40}) ;;
  wrong-image) image=ghcr.io/oxy7o/kaori@sha256:$(printf 'f%.0s' {1..64}) ;;
  wrong-main) main=$(printf 'f%.0s' {1..40}) ;;
  wrong-profile) profile=$(printf 'f%.0s' {1..64}) ;;
  wrong-cluster) cluster=12345678-1234-1234-1234-123456789abd ;;
  wrong-checkpoint) checkpoint=$(printf 'f%.0s' {1..64}) ;;
  wrong-run) run=1235 ;;
  wrong-attempt) attempt=2 ;;
  foreign-evidence) evidence=https://github.com/OXY7O/KAORI/issues/1#issuecomment-1234 ;;
  dev-policy) printf '%s %s %s %s\n' "$profile" "$profile" "$cluster" "$evidence" > "$policy" ;;
  extra-line) printf '\n' >> "$policy" ;;
  symlink) mv "$policy" "$policy.real"; ln -s "$policy.real" "$policy" ;;
  public-mode) chmod 644 "$policy" ;;
  hardlink) ln "$policy" "$policy.link" ;;
  missing) rm "$policy" ;;
  *) exit 99 ;;
esac
expected=$(native_cloud_stable_intent_identity "$stable" "$main" "$checkpoint" "$run" "$attempt") || exit 1
verify_native_cloud_stable_admission_file "$policy" "$expected" "$evidence" || exit 1
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-intent',
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path / 'admission'),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr


def test_pending_stable_transition_blocks_existing_entrypoints() -> None:
    server = ROOT / 'deploy/server'
    lifecycle = (server / 'native-lifecycle.sh').read_text(encoding='utf-8')
    dispatcher = (server / 'native-cloud-delivery.sh').read_text(encoding='utf-8')
    upgrade = (server / 'native-upgrade.sh').read_text(encoding='utf-8')
    marker = 'native-stable-transition-pending'
    assert lifecycle.index('flock -n 8') < lifecycle.index(marker)
    assert lifecycle.index(marker) < lifecycle.index('require_qualified()')
    assert dispatcher.count(marker) == 2
    transition = upgrade.split('begin_native_cloud_stable_transition() {', 1)[1].split('\n}\n', 1)[0]
    assert transition.index('flock -n 8') < transition.index('require_qualified')
    assert transition.index('verify_native_cloud_stable_admission_file') < transition.index('record ')
    assert 'native-cloud-stable-admission' in transition
    assert 'native-cloud-upgrade-admission' not in transition
    assert 'rm --' not in transition
    assert 'begin_native_cloud_stable_transition' not in lifecycle + dispatcher
