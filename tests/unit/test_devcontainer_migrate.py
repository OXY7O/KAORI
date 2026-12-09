"""Primary DevContainer migration adapter boundaries (#5747)."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.devcontainer import migrate


@pytest.mark.parametrize('server', ['wsl.localhost', 'wsl$'])
def test_current_distro_unc_path(tmp_path, server):
    file = tmp_path / 'protected.json'
    file.touch()
    unc = '\\\\' + server + '\\Ubuntu' + str(file).replace('/', '\\')
    assert migrate.normalize_bind(unc, 'ubuntu') == str(file)


@pytest.mark.parametrize(
    'value,distro',
    [
        (r'\\wsl.localhost\Debian\home\secret', 'Ubuntu'),
        (r'\\wsl.localhost\Ubuntu\home\..\secret', 'Ubuntu'),
        (r'\\wsl.localhost\Ubuntu\home\secret', ''),
        (r'\\server\share\secret', 'Ubuntu'),
        (r'\\wsl.localhost\Ubuntu\not-present-kaori-test', 'Ubuntu'),
    ],
)
def test_invalid_unc_denied(value, distro):
    with pytest.raises(migrate.MigrationError):
        migrate.normalize_bind(value, distro)


def test_environment_keeps_legacy_and_unrelated_values(tmp_path):
    file = tmp_path / 'protected.json'
    file.touch()
    key = migrate.BIND_KEYS[0]
    unc = r'\\wsl.localhost\Ubuntu' + str(file).replace('/', '\\')
    env = {'WSL_DISTRO_NAME': 'Ubuntu', 'COMPOSE_REMOVE_ORPHANS': 'true'}
    output = f'{key}={unc}\nUNRELATED=secret\n'
    legacy = migrate.compose_environment(output, env)
    assert key not in legacy
    native = migrate.compose_environment('KAORI_DEV_RUNTIME_MODE=openbao\n' + output, env)
    assert native[key] == str(file)
    assert 'UNRELATED' not in native
    assert native['COMPOSE_REMOVE_ORPHANS'] == 'false'
    assert env['COMPOSE_REMOVE_ORPHANS'] == 'true'


@pytest.fixture
def local_target(tmp_path, monkeypatch):
    for name in migrate.REQUIRED_CONFIG_FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.setattr(migrate, 'in_container', lambda: False)
    monkeypatch.delenv('DOCKER_HOST', raising=False)
    monkeypatch.delenv('DOCKER_TLS_VERIFY', raising=False)
    capture = Mock(side_effect=['unix:///var/run/docker.sock', '', '', 'db\nredis\n'])
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(migrate, 'capture', capture)
    monkeypatch.setattr(migrate.subprocess, 'run', run)
    return tmp_path, capture, run


@pytest.mark.parametrize('check', [True, False])
def test_existing_target_only(local_target, check):
    root, capture, run = local_target
    migrate.migrate(root, check=check)
    assert run.call_count == (1 if check else 2)
    for call in run.call_args_list:
        command = call.args[0]
        assert command[command.index('--project-name') + 1] == 'kaori-dev'
        assert all(str(root / name) in command for name in migrate.COMPOSE_FILES)
        assert ['run', '--rm', '--no-deps'] == command[command.index('run') : command.index('run') + 3]
        assert '--remove-orphans' not in command
    assert '--entrypoint' in run.call_args_list[0].args[0]
    if not check:
        assert run.call_args.args[0][-4:] == [
            'db-bootstrap',
            'sh',
            'scripts/devcontainer/bootstrap-db.sh',
            '--upgrade-only',
        ]


def test_missing_services_denies_migration(local_target):
    root, capture, run = local_target
    capture.side_effect = ['unix:///var/run/docker.sock', '', '', 'db\n']
    with pytest.raises(migrate.MigrationError, match='Start the existing'):
        migrate.migrate(root, check=False)
    run.assert_not_called()


def test_failed_preflight_denies_mutation(local_target):
    root, _, run = local_target
    run.return_value.returncode = 1
    with pytest.raises(migrate.MigrationError, match='preflight failed'):
        migrate.migrate(root, check=False)
    assert run.call_count == 1


def test_remote_context_denied(local_target):
    root, capture, run = local_target
    capture.side_effect = ['tcp://remote.invalid:2376']
    with pytest.raises(migrate.MigrationError, match='local Docker context'):
        migrate.migrate(root, check=False)
    run.assert_not_called()


def test_container_execution_denied_before_docker(local_target, monkeypatch):
    root, capture, run = local_target
    monkeypatch.setattr(migrate, 'in_container', lambda: True)
    with pytest.raises(migrate.MigrationError, match='Host execution required'):
        migrate.migrate(root, check=True)
    capture.assert_not_called()
    run.assert_not_called()


@pytest.mark.parametrize(
    'name',
    [
        'secrets/devcontainer/postgres-bootstrap.env',
        'secrets/devcontainer/postgres-migrate.env',
        'secrets/devcontainer/compose.runtime-overrides.yml',
    ],
)
def test_unreadable_config_denied_before_docker(local_target, monkeypatch, name):
    root, capture, run = local_target
    original = Path.open

    def deny(path, *args, **kwargs):
        if path == root / name:
            raise PermissionError('synthetic private detail')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', deny)
    with pytest.raises(migrate.MigrationError, match=name) as error:
        migrate.migrate(root, check=True)
    assert 'synthetic private detail' not in str(error.value)
    capture.assert_not_called()
    run.assert_not_called()


def test_missing_wsl_identity_names_key_without_value():
    key = migrate.BIND_KEYS[0]
    output = 'KAORI_DEV_RUNTIME_MODE=openbao\n' + key + '=//wsl.localhost/Ubuntu/private.json\n'
    with pytest.raises(migrate.MigrationError, match='WSL_DISTRO_NAME is missing') as error:
        migrate.compose_environment(output, {})
    assert key in str(error.value)
    assert 'private.json' not in str(error.value)


def test_compose_permission_error_is_sanitized(monkeypatch):
    run = Mock(return_value=Mock(returncode=1, stderr='permission denied: synthetic secret'))
    monkeypatch.setattr(migrate.subprocess, 'run', run)
    with pytest.raises(migrate.MigrationError, match='Permission denied') as error:
        migrate.capture(['docker'], {}, 'Cannot resolve local Compose environment.')
    assert 'synthetic secret' not in str(error.value)


@pytest.mark.parametrize(
    'endpoint,windows,allowed',
    [
        ('npipe:////./pipe/docker_engine', True, True),
        ('npipe:////./pipe/dockerDesktopLinuxEngine', True, True),
        ('npipe:////remote/pipe/docker_engine', True, False),
        ('npipe:////./pipe/unreviewed', True, False),
        ('tcp://127.0.0.1:2375', True, False),
        ('ssh://remote', True, False),
        ('unix:///var/run/docker.sock', True, False),
        ('npipe:////./pipe/docker_engine', False, False),
        ('unix:///var/run/docker.sock', False, True),
        ('unix://remote/socket', False, False),
    ],
)
def test_platform_docker_endpoint(endpoint, windows, allowed):
    assert migrate.local_docker_endpoint(endpoint, windows=windows) is allowed


def test_windows_preserves_unc_and_process_environment(monkeypatch):
    key = migrate.BIND_KEYS[0]
    value = r'\\wsl.localhost\Ubuntu\home\protected.json'
    env = {key: value, 'COMPOSE_REMOVE_ORPHANS': 'true'}
    normalize = Mock(side_effect=AssertionError('Windows must not convert UNC paths'))
    monkeypatch.setattr(migrate, 'normalize_bind', normalize)
    output = f'KAORI_DEV_RUNTIME_MODE=openbao\n{key}={value}\n'
    actual = migrate.compose_environment(output, env, windows=True)
    assert actual[key] == value
    assert actual['COMPOSE_REMOVE_ORPHANS'] == 'false'
    assert env['COMPOSE_REMOVE_ORPHANS'] == 'true'
    normalize.assert_not_called()


def test_windows_linux_engine_preflight(local_target, monkeypatch):
    root, capture, run = local_target
    monkeypatch.setattr(migrate, 'sys', Mock(platform='win32'))
    capture.side_effect = ['npipe:////./pipe/dockerDesktopLinuxEngine', 'linux', '', '', 'db\nredis\n']
    migrate.migrate(root, check=True)
    assert capture.call_args_list[1].args[0] == ['docker', 'info', '--format', '{{.OSType}}']
    assert run.call_count == 1
    assert '--entrypoint' in run.call_args.args[0]


def test_windows_container_engine_denied(local_target, monkeypatch):
    root, capture, run = local_target
    monkeypatch.setattr(migrate, 'sys', Mock(platform='win32'))
    capture.side_effect = ['npipe:////./pipe/docker_engine', 'windows']
    with pytest.raises(migrate.MigrationError, match='Linux containers'):
        migrate.migrate(root, check=False)
    run.assert_not_called()
