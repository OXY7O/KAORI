"""Native DB role-job delivery does not replace privileged role admission."""
import json

import pytest

from scripts.server_database_boundary import ensure_same_target, external_connection, external_profile, runtime_database_url


def test_native_role_job_uses_exact_protected_runtime_url(tmp_path, monkeypatch):
    url = 'postgresql://kaori_runtime:synthetic@postgres:5432/kaori'
    path = tmp_path / 'db.json'
    path.write_text(json.dumps({'version': 1, 'material': {
        'schema': 'kaori.secrets.kv2.postgresql_runtime_connection.v1', 'DATABASE_URL': url,
    }}))
    path.chmod(0o600)
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_CONFIG_ENV_MODE', 'process')
    monkeypatch.setenv('DATABASE_URL_SOURCE', 'protected-file')
    monkeypatch.setenv('DATABASE_OPENBAO_VERSION', '1')
    monkeypatch.setenv('DATABASE_MATERIAL_FILE', str(path))
    monkeypatch.delenv('DATABASE_URL', raising=False)
    assert runtime_database_url() == url
    ensure_same_target(url, 'postgresql://kaori_migrator:synthetic@postgres:5432/kaori')
    with pytest.raises(RuntimeError):
        ensure_same_target(url, 'postgresql://kaori_migrator:synthetic@other:5432/kaori')
    monkeypatch.setenv('DATABASE_URL', url)
    with pytest.raises(RuntimeError, match='Mixed'):
        runtime_database_url()
    monkeypatch.delenv('DATABASE_URL')
    monkeypatch.setenv('DATABASE_OPENBAO_VERSION', '2')
    with pytest.raises(RuntimeError, match='unqualified'):
        runtime_database_url()


def _external_url(role, database, password, *, host='db.example.invalid', query=None):
    if query is None:
        query = 'sslmode=verify-full&sslrootcert=/run/kaori/trust/db-ca.pem'
    return f'postgresql://{role}:{password}@{host}:5432/{database}?{query}'


def test_external_profile_supports_dba_names_and_independent_credentials():
    runtime, migrator, storage = external_profile(
        _external_url('app_login', 'appdb', 'runtime-test'),
        _external_url('ddl_login', 'appdb', 'migrate-test'),
        _external_url('bao_login', 'baodb', 'storage-test'),
    )
    assert [value['user'] for value in (runtime, migrator, storage)] == ['app_login', 'ddl_login', 'bao_login']
    assert [value['dbname'] for value in (runtime, migrator, storage)] == ['appdb', 'appdb', 'baodb']
    assert all(value['sslmode'] == 'verify-full' for value in (runtime, migrator, storage))


@pytest.mark.parametrize('query', [
    'sslmode=require&sslrootcert=/ca.pem',
    'sslmode=verify-ca&sslrootcert=/ca.pem',
    'sslmode=verify-full&sslrootcert=ca.pem',
    'sslmode=verify-full&sslrootcert=/ca.pem&sslmode=disable',
    'sslmode=verify-full&sslrootcert=/ca.pem&hostaddr=192.0.2.1',
    'sslmode=verify-full&sslrootcert=/ca.pem&options=-c%20role%3Dpostgres',
    'sslmode=verify-full',
])
def test_external_connection_rejects_unsafe_tls_or_overrides(query):
    with pytest.raises(RuntimeError, match='connection profile is unqualified') as exc:
        external_connection(_external_url('app_login', 'appdb', 'private-test-value', query=query))
    assert 'private-test-value' not in str(exc.value)


@pytest.mark.parametrize('scenario', ['endpoint', 'app-database', 'storage-database', 'login', 'password'])
def test_external_profile_rejects_overlapping_or_mismatched_authority(scenario):
    runtime = _external_url('app_login', 'appdb', 'runtime-test')
    migrator = _external_url('ddl_login', 'appdb', 'migrate-test')
    storage = _external_url('bao_login', 'baodb', 'storage-test')
    if scenario == 'endpoint':
        storage = _external_url('bao_login', 'baodb', 'storage-test', host='other.example.invalid')
    elif scenario == 'app-database':
        migrator = _external_url('ddl_login', 'otherdb', 'migrate-test')
    elif scenario == 'storage-database':
        storage = _external_url('bao_login', 'appdb', 'storage-test')
    elif scenario == 'login':
        storage = _external_url('app_login', 'baodb', 'storage-test')
    elif scenario == 'password':
        storage = _external_url('bao_login', 'baodb', 'runtime-test')
    with pytest.raises(RuntimeError, match='separation is unqualified'):
        external_profile(runtime, migrator, storage)
