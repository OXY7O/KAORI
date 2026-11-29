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


def test_report_openbao_opt_in_mounts_only_actual_report_consumers() -> None:
    path = ROOT / '.devcontainer/compose.report-openbao.yml'
    services = yaml.safe_load(path.read_text(encoding='utf-8'))['services']
    assert set(services) == {'workspace', 'reports-worker', 'maintenance-worker'}
    sources = set()
    environments = []
    for service in services.values():
        assert set(service) == {'environment', 'volumes'}
        environment = service['environment']
        environments.append(environment)
        assert environment['REPORT_S3_CREDENTIAL_SOURCE'] == 'openbao'
        assert environment['REPORT_S3_ACCESS_KEY_ID'] == environment['REPORT_S3_SECRET_ACCESS_KEY'] == ''
        assert environment['REPORT_OPENBAO_SECRET_ID_FILE'] == '/run/kaori/report-openbao/secret-id'
        assert environment['INTEGRATION_OPENBAO_CA_BUNDLE'] == '/run/kaori/report-openbao/ca.crt'
        assert not any(key.startswith('ARCHIVE_') for key in environment)
        mounts = {mount['target']: mount for mount in service['volumes']}
        assert set(mounts) == {'/run/kaori/report-openbao/ca.crt', '/run/kaori/report-openbao/secret-id'}
        for mount in mounts.values():
            assert mount['type'] == 'bind'
            assert mount['read_only'] is True
            assert mount['bind']['create_host_path'] is False
        sources.add(mounts['/run/kaori/report-openbao/secret-id']['source'])
    assert len(sources) == 3
    assert environments[0] == environments[1] == environments[2]
    assert 'compose.report-openbao.yml' not in (ROOT / '.devcontainer/devcontainer.json').read_text(encoding='utf-8')


def test_devcontainer_debugger_preserves_compose_runtime_environment() -> None:
    settings = json.loads((ROOT / '.vscode/settings.json').read_text(encoding='utf-8'))
    assert settings['python.envFile'] == '${workspaceFolder}/.vscode/compose-debug.env'
    assert settings['python.terminal.useEnvFile'] is False
    assert settings['terminal.integrated.inheritEnv'] is True
    config = json.loads((ROOT / '.vscode/launch.json').read_text(encoding='utf-8'))
    assert {launch['name'] for launch in config['configurations']} == {
        'KAORI: Flask Debug',
        'KAORI: Flask Auto Reload',
    }
    for launch in config['configurations']:
        assert launch['envFile'] == '${workspaceFolder}/.vscode/compose-debug.env'
        assert launch['env']['FLASK_SKIP_DOTENV'] == '1'
        assert not any(key.startswith(('REPORT_', 'ARCHIVE_')) for key in launch['env'])
    assert '!.vscode/compose-debug.env' in (ROOT / '.gitignore').read_text(encoding='utf-8').splitlines()
    env_file = ROOT / '.vscode/compose-debug.env'
    assert all(not line.strip() or line.lstrip().startswith('#') for line in env_file.read_text().splitlines())


def test_report_openbao_devcontainer_reuses_canonical_startup() -> None:
    default_path = ROOT / '.devcontainer/devcontainer.json'
    opt_in_path = ROOT / '.devcontainer/report-openbao/devcontainer.json'
    default = json.loads(default_path.read_text(encoding='utf-8'))
    opt_in = json.loads(opt_in_path.read_text(encoding='utf-8'))
    assert opt_in.pop('name') == 'KAORI Development (Report OpenBao)'
    default.pop('name')
    default_files = [(default_path.parent / path).resolve() for path in default.pop('dockerComposeFile')]
    opt_in_files = [(opt_in_path.parent / path).resolve() for path in opt_in.pop('dockerComposeFile')]
    assert opt_in_files == [*default_files, ROOT / '.devcontainer/compose.report-openbao.yml']
    assert opt_in == default
