"""Native Dev Container binding contracts; no Docker or provider mutation."""

import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BINDING = runpy.run_path(str(ROOT / '.devcontainer/render-native-compose.py'))
PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
IMAGE = 'registry.invalid/openbao@sha256:' + 'b' * 64


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / 'checkout'
    state = tmp_path / PROJECT
    (root / '.devcontainer').mkdir(parents=True)
    (root / 'secrets/devcontainer').mkdir(parents=True)
    state.mkdir()
    for name, value in {'checkout': str(root), 'web-port': '5000', 'install-mode': 'native'}.items():
        (state / name).write_text(value + '\n')
    (root / '.env').write_text(
        '\n'.join(scope + '_OPENBAO_VERSION=1' for scope in BINDING['SELECTORS']) + '\n'
        'TEST_PRIVATE_VALUE=must-not-appear-in-rendered-compose\n'
    )
    for name, _output in BINDING['FRAGMENTS']:
        (root / '.devcontainer' / name).write_text((ROOT / '.devcontainer' / name).read_text())
    return root, state


def test_render_exact_native_fragments_without_secret_values(checkout):
    root, state = checkout
    BINDING['main'](root, state, PROJECT, IMAGE)
    target = root / 'secrets/devcontainer'
    for _name, output in BINDING['FRAGMENTS']:
        path = target / output
        text = path.read_text()
        assert 'must-not-appear-in-rendered-compose' not in text
        assert '${KAORI_FRESH_' not in text and '${KAORI_SECRET_STORE_' not in text
        assert path.stat().st_mode & 0o777 == 0o600
    native = target / 'compose.vscode-native.yml'
    assert native.read_text().startswith('name: ' + PROJECT + '\n')
    assert 'KAORI_DEV_VSCODE_NATIVE: "1"' in native.read_text()
    inode = native.stat().st_ino
    BINDING['main'](root, state, PROJECT, IMAGE)
    assert native.stat().st_ino == inode


def test_native_observation_workers_receive_only_deployment_trust(checkout):
    root, state = checkout
    BINDING['main'](root, state, PROJECT, IMAGE)
    native = (root / 'secrets/devcontainer/compose.vscode-native.yml').read_text()
    # Parse the ordinary YAML anchors and service blocks; the DB overlay uses
    # Compose-specific !override and the operator jobs are out of this scope.
    anchors, services = native.split('services:\n', 1)
    application_services = services.split('  workspace:\n', 1)[1].split('  db-first-run:\n', 1)[0]
    config = yaml.safe_load(anchors + 'services:\n  workspace:\n' + application_services)
    workers = config['services']
    for name in ('runtime-worker', 'validation-worker'):
        worker = workers[name]
        assert worker['environment'] == {
            **config['x-runtime-env'],
            'KAORI_INTERNAL_SECRET_STORE_PROVIDER': 'openbao',
            'KAORI_INTERNAL_SECRET_STORE_ENDPOINT': 'https://secret-store:8200',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
            'INTEGRATION_OPENBAO_CA_BUNDLE': '/run/kaori/openbao-ca.crt',
        }
        assert worker['volumes'][0] == {
            'type': 'bind',
            'source': str(state / 'public-ca.crt'),
            'target': '/run/kaori/openbao-ca.crt',
            'read_only': True,
            'bind': {'create_host_path': False},
        }
        assert worker['volumes'][1:] == workers['inventory-worker']['volumes']
    for name in (
        'inventory-worker',
        'registry-security-worker',
        'maintenance-worker',
        'analytics-worker',
        'reports-worker',
        'forecasting-worker',
        'resolver-execution-worker',
        'resolver-maintenance-worker',
        'beat',
    ):
        assert workers[name]['environment'] == config['x-runtime-env']
        assert config['x-openbao-observation-ca'] not in workers[name]['volumes']


def test_reject_foreign_receipt(checkout):
    root, state = checkout
    (state / 'checkout').write_text('/another/checkout\n')
    with pytest.raises(ValueError, match='receipt mismatch'):
        BINDING['main'](root, state, PROJECT, IMAGE)


def test_reject_duplicate_selector(checkout):
    root, state = checkout
    with (root / '.env').open('a') as stream:
        stream.write('FLASK_OPENBAO_VERSION=2\n')
    with pytest.raises(ValueError, match='version selector'):
        BINDING['main'](root, state, PROJECT, IMAGE)


def test_reject_symlinked_output(checkout):
    root, state = checkout
    BINDING['main'](root, state, PROJECT, IMAGE)
    path = root / 'secrets/devcontainer/compose.vscode-native.yml'
    path.unlink()
    path.symlink_to(root / '.env')
    with pytest.raises(ValueError, match='custody'):
        BINDING['main'](root, state, PROJECT, IMAGE)


@pytest.mark.parametrize('value', ['unsafe # comment', 'unsafe\nname: other', '$OTHER', ''])
def test_refuse_interpolation_injection(value):
    with pytest.raises(ValueError, match='selector'):
        BINDING['render']('source: ${KAORI_FRESH_PROJECT:?required}', {'KAORI_FRESH_PROJECT': value})


def test_configuration_verifier_matches_native_worker_overrides(checkout):
    root, state = checkout
    BINDING['main'](root, state, PROJECT, IMAGE)
    native = (root / 'secrets/devcontainer/compose.vscode-native.yml').read_text()
    anchors, services = native.split('services:\n', 1)
    application_services = services.split('  workspace:\n', 1)[1].split('  db-first-run:\n', 1)[0]
    workers = yaml.safe_load(anchors + 'services:\n  workspace:\n' + application_services)['services']
    script = (ROOT / 'scripts/devcontainer/configuration.sh').read_text()
    overrides = script.split('    # These are the reviewed service-specific overrides', 1)[1]
    overrides = overrides.split('\n', 1)[1].split('    # Compare exact individual values', 1)[0]
    keys = (
        'KAORI_INTERNAL_SECRET_STORE_PROVIDER',
        'KAORI_INTERNAL_SECRET_STORE_ENDPOINT',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
        'INTEGRATION_OPENBAO_CA_BUNDLE',
    )
    workspace = (ROOT / '.devcontainer/compose.fresh-openbao.yml').read_text()
    workspace = workspace.split('  workspace:\n', 1)[1].split('    environment:\n', 1)[1]
    workspace_env = yaml.safe_load(workspace.split('    volumes:\n', 1)[0])
    observation_services = ('workspace', 'runtime-worker', 'validation-worker')
    names = observation_services + tuple(name for name in workers if name not in observation_services)
    # Run the actual override logic in one shell; this also catches values
    # leaking from one service into the next in the associative array.
    fields = ('WAIT_FOR_DB', 'WAIT_FOR_SCHEMA', 'KAORI_DEV_SESSION_NAMESPACE', *keys)
    args = ' '.join('"${expected[' + key + ']-__UNSET__}"' for key in fields)
    probe = '\n'.join(
        (
            'set -euo pipefail',
            'declare -A expected=()',
            'project=fixture',
            'for service in "$@"; do',
            overrides,
            'printf "%s\\n" ' + args,
            'done',
        )
    )
    output = subprocess.run(
        ['bash', '-c', probe, 'profile-probe', *names], check=True, capture_output=True, text=True
    ).stdout.splitlines()
    assert len(output) == len(names) * 7
    for index, name in enumerate(names):
        waits = 'false' if name == 'workspace' else 'true'
        session = 'fixture' if name == 'workspace' else '__UNSET__'
        env = workspace_env if name == 'workspace' else workers[name]['environment']
        assert output[index * 7 : (index + 1) * 7] == [
            waits,
            waits,
            session,
            *(str(env.get(key, '__UNSET__')) for key in keys),
        ]


@pytest.mark.parametrize('key', ['INTEGRATION_OPENBAO_ALLOWED_ORIGINS', 'INTEGRATION_OPENBAO_CA_BUNDLE'])
@pytest.mark.parametrize('value', ['', 'unexpected'])
def test_configuration_verifier_rejects_unexpected_worker_trust_env(key, value):
    script = (ROOT / 'scripts/devcontainer/configuration.sh').read_text()
    marker = 'docker_local exec "$container" python -c ' + "'"
    verifier = script.split(marker, 1)[1].split('\n\' "$service"', 1)[0]
    command = [sys.executable, '-c', verifier, 'inventory-worker']
    assert subprocess.run(command, env={}, check=False).returncode == 0
    assert subprocess.run(command, env={key: value}, check=False).returncode == 1
