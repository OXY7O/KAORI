"""Source and synthetic server material checks; no provider or Docker writes."""
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from scripts.devcontainer import provision_native_startup as startup

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def independent_inputs(tmp_path, monkeypatch):
    database = tmp_path / 'database'
    redis = tmp_path / 'redis'
    database.write_text('KAORI_RUNTIME_PASSWORD=' + 'd' * 48 + '\n')
    redis.write_text('REDIS_PASSWORD=' + 'r' * 48 + '\n')
    for path in (database, redis):
        path.chmod(0o600)
    monkeypatch.setattr(startup, 'DB_ROOT', database)
    monkeypatch.setattr(startup, 'REDIS_ROOT', redis)
    return database, redis


def test_local_four_scopes_and_server_five_scopes(independent_inputs):
    local = startup._fresh_payloads()
    server = startup._fresh_payloads(server=True)
    assert len(local) == 4
    assert set(server) == set(local) | {'redis-clients'}
    assert urlsplit(local['postgresql-runtime'][2]['DATABASE_URL']).hostname == 'db'
    assert urlsplit(server['postgresql-runtime'][2]['DATABASE_URL']).hostname == 'postgres'
    for _, qualify, payload in server.values():
        qualify(payload)


@pytest.mark.parametrize('key', list(startup.SERVER_REDIS_INDICES))
def test_redis_rejects_wrong_independent_auth_and_index(independent_inputs, key):
    payload = startup._fresh_payloads(server=True)['redis-clients'][2]
    payload[key] = 'redis://:' + 'z' * 48 + '@redis:6379/9'
    with pytest.raises(RuntimeError):
        startup._server_redis(payload)


def test_server_rejects_reused_or_duplicate_roots(independent_inputs):
    database, redis = independent_inputs
    redis.write_text('REDIS_PASSWORD=' + 'd' * 48 + '\n')
    with pytest.raises(RuntimeError):
        startup._fresh_payloads(server=True)
    redis.write_text('REDIS_PASSWORD=' + 'r' * 48 + '\n')
    database.write_text(database.read_text() * 2)
    with pytest.raises(RuntimeError):
        startup._fresh_payloads(server=True)


@pytest.mark.parametrize('project', ['kaori-production', 'kaori-dev', '', '../foreign'])
def test_server_operator_rejects_nonisolated_namespace(monkeypatch, project):
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', project)
    with pytest.raises(RuntimeError):
        startup._server_target()


def test_server_recovery_requires_all_five_exact_versions():
    refs = [f'{scope}_OPENBAO_VERSION=1' for scope in ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE')]
    assert len(startup._recovery_versions(refs)) == 4
    with pytest.raises(RuntimeError):
        startup._recovery_versions(refs, server=True)
    assert startup._recovery_versions([*refs, 'REDIS_OPENBAO_VERSION=1'], server=True)['redis-clients'] == 1


def test_operator_jobs_have_no_shared_env_and_compare_readonly():
    overlay = ROOT / 'deploy/server/secret-store/compose.native-operator.yml'
    services = yaml.safe_load(overlay.read_text())['services']
    assert set(services) == {'native-startup-provision', 'native-startup-recover', 'native-startup-compare'}
    for name, service in services.items():
        assert service['profiles'] == ['operator-bootstrap']
        assert 'env_file' not in service
        assert service['read_only'] is True
        mounts = {mount['target']: mount for mount in service['volumes']}
        assert mounts['/run/kaori/operator-ca.crt']['read_only'] is True
        assert mounts['/run/kaori/redis-auth.input']['read_only'] is True
        assert ('/run/kaori/postgres-runtime.input' in mounts) == (name == 'native-startup-provision')
        assert mounts['/run/kaori/native-startup'].get('read_only', False) == (name == 'native-startup-compare')
    assert 'compose.native-operator.yml' not in (ROOT / 'deploy/server/deploy.sh').read_text()
