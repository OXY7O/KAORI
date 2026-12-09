"""Environment selection contracts, no host or Docker mutation."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def cli(*args):
    return subprocess.run(['bash', str(ROOT / 'kaori'), *args], capture_output=True, text=True, check=False)


def test_setup_help_and_explicit_development_are_nonmutating():
    result = cli('setup', '--help')
    assert result.returncode == 0
    assert 'qualification' in result.stdout
    assert 'Development' in result.stdout
    assert cli('version', '--environment', 'development').stdout == (ROOT / 'VERSION').read_text()


@pytest.mark.parametrize(
    'args',
    [
        ('setup',),
        ('install', '--environment'),
        ('install', '--environment', 'uat'),
        ('install', '--environment', 'production'),
        ('install', '--environment', 'staging', '--qualification'),
        ('status', '--environment', 'staging', '--qualification'),
        ('install', '--environment', 'production', '--qualification', '--target', 'kaori-production'),
        ('doctor', '--environment', 'staging', '--qualification', '--qualification'),
    ],
)
def test_environment_rejects_ambiguous_or_noninteractive_requests(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_server_wizard_dispatches_only_canonical_adapter():
    source = (ROOT / 'scripts/setup/environment.sh').read_text()
    assert 'exec bash "$root/deploy/server/deploy.sh"' in source
    assert '/etc/kaori/targets/$target/deploy.env' in source
    assert 'explicit --qualification required' in source
    assert 'docker compose' not in source
    assert 'operator init' not in source
    assert 'sudo' not in source
