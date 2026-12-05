"""Names-only infrastructure phase receipts; no Docker needed."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'scripts/devcontainer/preinit-progress.sh'


@pytest.fixture
def state(tmp_path):
    target = tmp_path / 'state'
    target.mkdir(mode=0o700)
    return target


def invoke(state, command, *args):
    return subprocess.run(
        [
            'bash',
            '-c',
            'set -eu; umask 077; state="$1"; source "$2"; shift 2; ' + command,
            'test',
            str(state),
            str(HELPER),
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_progress_replaces_previous_phase_and_reports(state):
    result = invoke(state, 'preinit_progress pki running; preinit_progress database-redis-start failed; preinit_report')
    assert result.returncode == 0
    assert result.stdout == ''
    assert result.stderr == 'KAORI_PREINIT_PHASE=database-redis-start KAORI_PREINIT_RESULT=failed\n'
    receipt = state / 'preinit-progress'
    assert receipt.read_text() == 'database-redis-start failed\n'
    assert receipt.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('phase,result', [('private-value', 'failed'), ('pki', 'secret-value')])
def test_refuse_unknown_fields(state, phase, result):
    reply = invoke(state, 'preinit_progress "$1" "$2"', phase, result)
    assert reply.returncode != 0
    assert not (state / 'preinit-progress').exists()


def test_report_does_not_echo_unrecognized_contents(state):
    receipt = state / 'preinit-progress'
    receipt.write_text('secret-value failed\n')
    receipt.chmod(0o600)
    reply = invoke(state, 'preinit_report')
    assert reply.returncode == 0
    assert reply.stderr == ''


def test_symlink_is_never_followed(state):
    original = state / 'original'
    original.write_text('preserve')
    (state / 'preinit-progress').symlink_to(original)
    reply = invoke(state, 'preinit_progress pki failed')
    assert reply.returncode != 0
    assert original.read_text() == 'preserve'


def test_missing_receipt_is_safe(state):
    reply = invoke(state, 'preinit_report')
    assert reply.returncode == 0 and reply.stderr == ''
