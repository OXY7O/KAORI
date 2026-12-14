"""Source-level OpenBao 2.7.3 candidate entrypoint contract (#5202)."""

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def test_secret_store_candidate_overrides_dev_command_and_preserves_private_mounts() -> None:
    path = ROOT / 'deploy/server/secret-store/compose.secret-store.yml'
    service = yaml.safe_load(path.read_text(encoding='utf-8'))['services']['secret-store']
    assert service['profiles'] == ['operator-bootstrap']
    assert service['command'] == ['server']
    assert service['environment'] == {'SKIP_CHOWN': '1'}
    assert 'entrypoint' not in service
    assert 'user' not in service
    assert 'ports' not in service
    assert service['cap_drop'] == ['ALL']
    assert 'no-new-privileges:true' in service['security_opt']
    mounts = {item['target']: item for item in service['volumes']}
    assert mounts['/openbao/config']['read_only'] is True
    assert mounts['/openbao/config']['bind']['create_host_path'] is False
    assert mounts['/openbao/audit']['bind']['create_host_path'] is False


def test_devcontainer_secret_store_matches_server_private_profile() -> None:
    server = yaml.safe_load((ROOT / 'deploy/server/secret-store/compose.secret-store.yml').read_text(encoding='utf-8'))[
        'services'
    ]['secret-store']
    dev = yaml.safe_load((ROOT / '.devcontainer/compose.secret-store.yml').read_text(encoding='utf-8'))['services'][
        'secret-store'
    ]
    assert dev == {**server, 'depends_on': {'db': {'condition': 'service_healthy'}}, 'networks': ['default']}
    assert 'ports' not in dev
    assert 'env_file' in dev and len(dev['env_file']) == 1


def test_canonical_native_overlay_preserves_scoped_consumers() -> None:
    services = yaml.safe_load((ROOT / '.devcontainer/compose.openbao.yml').read_text(encoding='utf-8'))['services']
    # The native lifecycle owns workers; the VS Code projection owns only workspace.
    consumers = {
        'workspace',
        'inventory-worker',
        'registry-security-worker',
        'maintenance-worker',
        'runtime-worker',
        'validation-worker',
        'analytics-worker',
        'reports-worker',
        'forecasting-worker',
        'resolver-execution-worker',
        'resolver-maintenance-worker',
        'beat',
    }
    assert set(services) == consumers | {'db-first-run', 'db-bootstrap'}
    report_sources = set()
    for name in consumers:
        service = services[name]
        env = service['environment']
        mounts = {mount['target']: mount for mount in service['volumes']}
        assert env['KAORI_CONFIG_ENV_MODE'] == 'process'
        assert env['FLASK_SKIP_DOTENV'] == '1'
        assert env['DATABASE_URL_SOURCE'] == 'protected-file'
        assert env['DATABASE_URL'] == env['SECRET_KEY'] == ''
        assert {
            f'/run/kaori/startup/{scope}.json'
            for scope in ('flask-signing', 'integration-keyring', 'resolver-signing', 'postgresql-runtime')
        } <= set(mounts)
        for mount in mounts.values():
            assert mount['type'] == 'bind'
            assert mount['read_only'] is True
            assert mount['bind']['create_host_path'] is False
        report = '/run/kaori/report-openbao/secret-id'
        archive = '/run/kaori/archive-openbao/secret-id'
        ldap = '/run/kaori/identity-openbao/1/secret-id'
        assert (report in mounts) == (name in {'workspace', 'reports-worker', 'maintenance-worker'})
        assert (archive in mounts) == (name in {'workspace', 'maintenance-worker'})
        assert (ldap in mounts) == (name == 'workspace')
        if report in mounts:
            report_sources.add(mounts[report]['source'])
    assert len(report_sources) == 3


def test_devcontainer_debugger_preserves_compose_runtime_environment() -> None:
    settings = json.loads((ROOT / '.vscode/settings.json').read_text(encoding='utf-8'))
    assert settings['python.envFile'] == '${workspaceFolder}/.vscode/compose-debug.env'
    assert settings['python.terminal.useEnvFile'] is False
    assert settings['terminal.integrated.inheritEnv'] is True
    config = json.loads((ROOT / '.vscode/launch.json').read_text(encoding='utf-8'))
    profiles = {launch['name']: launch for launch in config['configurations']}
    assert len(config['configurations']) == len(profiles) == 3
    assert set(profiles) == {
        'KAORI: Flask Debug',
        'KAORI: Flask Auto Reload',
        'KAORI: Flask Automation Review',
    }
    review_flags = {
        'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW': '1',
        'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW': '1',
    }
    debug = profiles['KAORI: Flask Debug']
    auto_reload = profiles['KAORI: Flask Auto Reload']
    assert not review_flags.keys() & debug['env'].keys()
    assert not review_flags.keys() & auto_reload['env'].keys()
    assert profiles['KAORI: Flask Automation Review'] == {
        **debug,
        'name': 'KAORI: Flask Automation Review',
        'env': {**debug['env'], **review_flags},
    }
    for launch in config['configurations']:
        assert launch['envFile'] == '${workspaceFolder}/.vscode/compose-debug.env'
        assert launch['env']['FLASK_SKIP_DOTENV'] == '1'
        assert not any(key.startswith(('REPORT_', 'ARCHIVE_')) for key in launch['env'])
    assert '!.vscode/compose-debug.env' in (ROOT / '.gitignore').read_text(encoding='utf-8').splitlines()
    env_file = ROOT / '.vscode/compose-debug.env'
    assert all(not line.strip() or line.lstrip().startswith('#') for line in env_file.read_text().splitlines())


def test_default_devcontainer_reuses_generated_workspace_projection() -> None:
    spec = json.loads((ROOT / '.devcontainer/devcontainer.json').read_text(encoding='utf-8'))
    assert spec['dockerComposeFile'] == ['../secrets/devcontainer/compose.vscode-workspace.json']
    assert spec['service'] == 'workspace'
    assert spec['runServices'] == ['workspace']
    assert spec['initializeCommand'] == ['python', '${localWorkspaceFolder}/.devcontainer/initialize-portable.py']
    assert spec['shutdownAction'] == 'none'
    assert spec['waitFor'] == 'postStartCommand'
    assert 'db-bootstrap' not in spec['runServices']
    assert 'secret-store' not in spec['runServices']
    assert not (ROOT / '.devcontainer/compose.report-openbao.yml').exists()
    assert not (ROOT / '.devcontainer/report-openbao/devcontainer.json').exists()
