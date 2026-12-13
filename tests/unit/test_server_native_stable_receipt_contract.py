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
