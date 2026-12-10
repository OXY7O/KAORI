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


@pytest.mark.parametrize(
    ('mode', 'target', 'registry', 'extra'),
    [
        ('--cloud', 'kaori-app-uat-example', 'ghcr.io/oxy7o/kaori', ()),
        ('--qualification', 'kaori-app-cloud', 'ghcr.io/oxy7o/kaori', ()),
        ('--cloud', 'kaori-app-cloud', 'registry.invalid/kaori', ()),
        ('--cloud', 'kaori-app-cloud', 'ghcr.io/oxy7o/kaori', ('--qualification',)),
        ('--cloud', 'kaori-app-cloud', 'ghcr.io/oxy7o/kaori', ('--local-port', '5500')),
    ],
)
def test_cloud_rejects_conflicting_mode_target_registry_or_profile(mode, target, registry, extra):
    result = cli(
        'install',
        mode,
        '--target',
        target,
        '--image',
        registry + '@sha256:' + 'a' * 64,
        '--source',
        'b' * 40,
        '--release',
        'v0.3.0-rc.19',
        *extra,
    )
    assert result.returncode != 0 and 'ABORT' in result.stderr
    assert 'NATIVE_HOST_PREPARED' not in result.stdout


def test_cloud_accepts_only_private_interactive_first_party_install():
    result = cli(
        'install',
        '--cloud',
        '--target',
        'kaori-app-cloud',
        '--image',
        'ghcr.io/oxy7o/kaori@sha256:' + 'a' * 64,
        '--source',
        'b' * 40,
        '--release',
        'v0.3.0-rc.19',
        '--postgres-image',
        'docker.io/library/postgres@sha256:' + 'c' * 64,
        '--redis-image',
        'docker.io/library/redis@sha256:' + 'd' * 64,
        '--provider-image',
        'docker.io/openbao/openbao@sha256:' + 'e' * 64,
        '--hostname',
        'app.kaori.cloud',
        '--admin-email',
        'admin@kaori.cloud',
    )
    assert result.returncode != 0 and 'private interactive terminal required' in result.stderr
    assert 'NATIVE_HOST_PREPARED' not in result.stdout


def test_server_wizard_dispatches_only_canonical_adapter():
    source = (ROOT / 'scripts/setup/environment.sh').read_text()
    assert 'exec bash "$root/deploy/server/deploy.sh"' in source
    assert '/etc/kaori/targets/$target/deploy.env' in source
    assert 'explicit --qualification required' in source
    assert 'docker compose' not in source
    assert 'operator init' not in source
    assert 'sudo' not in source
