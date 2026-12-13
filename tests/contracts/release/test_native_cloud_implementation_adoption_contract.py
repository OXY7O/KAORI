"""Executable Git path-boundary contracts for native implementation adoption."""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / 'deploy/server'


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            'git',
            '-C',
            str(repo),
            '-c',
            'user.name=KAORI Contract Fixture',
            '-c',
            'user.email=fixture@example.invalid',
            '-c',
            'commit.gpgsign=false',
            *args,
        ],
        check=check,
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    ('path', 'allowed'),
    [
        ('scripts/environment-credential-preflight.sh', False),
        ('deploy/server/release-state.sh', False),
        ('deploy/server/native-preflight.sh', False),
        ('compose.production.yml', False),
        ('Dockerfile', False),
        ('scripts/setup/environment.sh', False),
        ('deploy/server/native-cloud-delivery.sh', True),
        ('deploy/server/native-upgrade.sh', True),
        ('deploy/kaori-cloud/NATIVE_RECOVERY_QUALIFICATION.md', True),
        ('tests/contracts/release/fixture.py', True),
        ('.github/ci/fixture.sh', True),
    ],
)
def test_native_cloud_candidate_path_policy_uses_real_git(
    tmp_path: Path, path: str, allowed: bool
) -> None:
    source = (SERVER / 'native-upgrade.sh').read_text(encoding='utf-8')
    guard = source.split('verify_native_upgrade_candidate() {', 1)[1].split('\n}\n', 1)[0]
    path_block = guard.split('diff --quiet --no-renames "$sha" "$next_sha" -- ', 1)[1].split('||', 1)[0]
    pathspec = shlex.split(path_block.replace('\\\n', ' '))

    # No remote, real artifact, host, credentials, Docker, or release tag.
    _git(tmp_path, 'init', '--quiet')
    changed = tmp_path / path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text('installed fixture\n', encoding='utf-8')
    _git(tmp_path, 'add', '--', path)
    _git(tmp_path, 'commit', '--quiet', '-m', 'Installed fixture')
    installed = _git(tmp_path, 'rev-parse', 'HEAD').stdout.strip()
    changed.write_text('candidate fixture\n', encoding='utf-8')
    _git(tmp_path, 'add', '--', path)
    _git(tmp_path, 'commit', '--quiet', '-m', 'Candidate fixture')
    candidate = _git(tmp_path, 'rev-parse', 'HEAD').stdout.strip()
    result = _git(
        tmp_path,
        'diff',
        '--quiet',
        '--no-renames',
        installed,
        candidate,
        '--',
        *pathspec,
        check=False,
    )
    assert result.returncode == (0 if allowed else 1), result.stderr


def test_native_adoption_executes_reviewed_candidate_before_writer_drain() -> None:
    dispatcher = (SERVER / 'native-cloud-delivery.sh').read_text(encoding='utf-8')
    deploy = dispatcher.split('native_deploy() {', 1)[1].split('\nnative_publish() {', 1)[0]
    assert deploy.index('cmp -s /usr/local/sbin/kaori-cloud-delivery') < deploy.index(
        'bash "$release/deploy/server/deploy.sh" --native-cloud-upgrade'
    )
    source = (SERVER / 'native-upgrade.sh').read_text(encoding='utf-8')
    upgrade = source.split('upgrade_native_cloud_candidate() {', 1)[1].split('\n}\n', 1)[0]
    assert upgrade.index('preflight_native_cloud_upgrade') < upgrade.index(
        'require_native_cloud_upgrade_admission'
    )
    assert upgrade.index('require_native_cloud_upgrade_admission') < upgrade.index(
        'capture_native_physical_checkpoint_candidate'
    )
