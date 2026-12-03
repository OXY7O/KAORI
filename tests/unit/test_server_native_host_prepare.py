"""Synthetic host preparation contracts; no privileged writes or Docker."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('native_host_prepare', ROOT / 'deploy/server/prepare-native-host.py')
assert spec and spec.loader
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


def test_native_templates_use_local_storage_and_exact_selectors():
    text = prepare.app_config('kaori.test.internal', 'admin@test.internal')
    for key in ('REPORT_STORAGE_BACKEND', 'ARCHIVE_STORAGE_BACKEND',
                'REPORT_LOCAL_STORAGE_DIR', 'ARCHIVE_LOCAL_STORAGE_DIR'):
        assert not any(line.startswith(key + '=') for line in text.splitlines())
    assert 'KAORI_PUBLIC_BASE_URL=https://kaori.test.internal\n' in text
    assert 'ADMIN_EMAIL=admin@test.internal\n' in text
    selectors = prepare.selectors()
    assert selectors.count('_OPENBAO_VERSION=1\n') == 5


def test_generated_deploy_env_rejects_shell_interpolation():
    with pytest.raises(RuntimeError):
        prepare.env_text({'KEY': '$(id)'})
    with pytest.raises(RuntimeError):
        prepare.env_text({'KEY': 'a\nb'})
    assert prepare.env_text({'KEY': 'safe-value'}) == 'KEY=safe-value\n'


def test_preparation_exclusive_and_no_runtime_start():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    assert 'os.O_EXCL' in source
    assert 'exist_ok=False' in source
    assert 'host-prepare-pending' in source
    assert 'secrets.token_hex(32)' in source
    assert 'sslserver' in source and 'subjectAltName' in source
    assert 'no services started' in source
    assert 'docker compose up' not in source
    assert 'operator init' not in source


_PROVIDER_IMAGE = 'registry.invalid/openbao@sha256:' + 'a' * 64
_IMAGE_ID = 'sha256:' + 'b' * 64
_TARGET = 'kaori-app-external-test'
_STORAGE_URL = (
    'postgresql://bao_login:synthetic-storage@db.invalid/baodb'
    '?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem'
)


def _provider_fixture():
    image = {
        'Id': _IMAGE_ID, 'RepoDigests': [_PROVIDER_IMAGE],
        'Config': {'Entrypoint': ['/entrypoint'], 'Env': ['PATH=/bin'], 'Volumes': {'/openbao/file': {}}},
    }
    container = {
        'Id': 'c' * 64, 'Image': _IMAGE_ID,
        'Config': {
            'Image': _PROVIDER_IMAGE, 'Entrypoint': ['/entrypoint'], 'Cmd': ['server'], 'User': '100:100',
            'Labels': {'com.docker.compose.project': _TARGET, 'com.docker.compose.service': 'secret-store'},
            'Env': ['PATH=/bin', 'SKIP_CHOWN=1', 'BAO_PG_CONNECTION_URL=' + _STORAGE_URL + '&application_name=' + _TARGET],
        },
        'State': {'Running': True, 'Restarting': False},
        'Mounts': [
            {'Type': 'bind', 'Source': '/config', 'Destination': '/openbao/config', 'RW': False},
            {'Type': 'bind', 'Source': '/audit', 'Destination': '/openbao/audit', 'RW': True},
            {'Type': 'volume', 'Destination': '/openbao/file', 'RW': True},
        ],
        'HostConfig': {'Privileged': False, 'PortBindings': {}},
        'NetworkSettings': {'Networks': {_TARGET: {}}},
    }
    return container, image


@pytest.mark.parametrize('scenario', [
    'valid', 'image', 'target', 'oneoff', 'stopped', 'entrypoint', 'command', 'user',
    'dsn', 'marker', 'duplicate-env', 'config-override', 'writable-config', 'nested-mount',
    'foreign-config', 'audit', 'privileged', 'published-port', 'network', 'image-override',
])
def test_external_provider_configuration_binds_actual_container(scenario):
    container, image = _provider_fixture()
    config = container['Config']
    if scenario == 'image':
        container['Image'] = 'sha256:' + 'd' * 64
    elif scenario == 'target':
        config['Labels']['com.docker.compose.project'] = 'kaori-app-other'
    elif scenario == 'oneoff':
        config['Labels']['com.docker.compose.oneoff'] = 'True'
    elif scenario == 'stopped':
        container['State']['Running'] = False
    elif scenario == 'entrypoint':
        config['Entrypoint'] = ['/other']
    elif scenario == 'command':
        config['Cmd'] = ['server', '-dev']
    elif scenario == 'user':
        config['User'] = '0:0'
    elif scenario == 'dsn':
        config['Env'][-1] = 'BAO_PG_CONNECTION_URL=' + _STORAGE_URL.replace('baodb?', 'other?')
    elif scenario == 'marker':
        config['Env'][-1] = 'BAO_PG_CONNECTION_URL=' + _STORAGE_URL + '&application_name=other'
    elif scenario == 'duplicate-env':
        config['Env'].append('BAO_PG_CONNECTION_URL=' + _STORAGE_URL)
    elif scenario == 'config-override':
        config['Env'].append('BAO_LOCAL_CONFIG=synthetic-secret')
    elif scenario == 'writable-config':
        container['Mounts'][0]['RW'] = True
    elif scenario == 'nested-mount':
        container['Mounts'].append({'Destination': '/openbao/config/tls/postgres-ca.pem'})
    elif scenario == 'foreign-config':
        container['Mounts'][0]['Source'] = '/other'
    elif scenario == 'audit':
        container['Mounts'][1]['Source'] = '/other'
    elif scenario == 'privileged':
        container['HostConfig']['Privileged'] = True
    elif scenario == 'published-port':
        container['HostConfig']['PortBindings'] = {'8200/tcp': [{}]}
    elif scenario == 'network':
        container['NetworkSettings']['Networks']['other'] = {}
    elif scenario == 'image-override':
        image['Config']['Env'].append('BAO_PG_CONNECTION_URL=' + _STORAGE_URL)

    def qualify():
        return prepare.external_provider_configuration_guard(
            container, image, target=_TARGET, provider_image=_PROVIDER_IMAGE,
            provider_user='100:100', config_dir=Path('/config'), audit_dir=Path('/audit'),
            storage_url=_STORAGE_URL,
        )

    if scenario == 'valid':
        assert qualify() == {'target': _TARGET, 'container_id': 'c' * 64,
                             'image_id': _IMAGE_ID, 'provider_image': _PROVIDER_IMAGE}
    else:
        with pytest.raises(RuntimeError) as exc:
            qualify()
        assert 'synthetic' not in str(exc.value)
