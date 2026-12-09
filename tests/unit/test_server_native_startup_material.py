"""Synthetic native production startup material admission; no server mutation."""

import json

import pytest

from app.security.native_server_startup import native_startup_selected, read_native_startup_material


@pytest.fixture
def native_env(tmp_path):
    env = {'APP_ENV': 'production', 'KAORI_CONFIG_ENV_MODE': 'process', 'FLASK_SKIP_DOTENV': '1'}
    scopes = (
        (
            'SECRET_KEY_SOURCE',
            'FLASK',
            'FLASK_SIGNING_KEY_FILE',
            {'schema': 'kaori.secrets.kv2.flask_signing_key.v1', 'key': 'f' * 48},
        ),
        (
            'INTEGRATION_CREDENTIAL_KEY_SOURCE',
            'INTEGRATION',
            'INTEGRATION_KEYRING_FILE',
            {
                'schema': 'kaori.secrets.kv2.integration_credential_keyring.v1',
                'current': 'i' * 48,
                'previous': ['p' * 48],
            },
        ),
        (
            'RESOLVER_TOKEN_SIGNING_KEY_SOURCE',
            'RESOLVER',
            'RESOLVER_SIGNING_KEY_FILE',
            {'schema': 'kaori.secrets.kv2.resolver_token_signing_key.v1', 'key': 's' * 48},
        ),
        (
            'DATABASE_URL_SOURCE',
            'DATABASE',
            'DATABASE_MATERIAL_FILE',
            {
                'schema': 'kaori.secrets.kv2.postgresql_runtime_connection.v1',
                'DATABASE_URL': 'postgresql://kaori_runtime:synthetic@postgres:5432/kaori',
            },
        ),
        (
            'REDIS_CONNECTION_SOURCE',
            'REDIS',
            'REDIS_MATERIAL_FILE',
            {
                'schema': 'kaori.secrets.kv2.redis_client_connections.v1',
                'REDIS_URL': 'redis://:synthetic@redis:6379/0',
                'CELERY_BROKER_URL': 'redis://:synthetic@redis:6379/1',
                'RATELIMIT_STORAGE_URI': 'redis://:synthetic@redis:6379/2',
                'CELERY_RESULT_BACKEND': 'redis://:synthetic@redis:6379/3',
            },
        ),
    )
    for source, prefix, file_key, material in scopes:
        path = tmp_path / f'{prefix}.json'
        path.write_text(json.dumps({'version': 1, 'material': material}), encoding='utf-8')
        path.chmod(0o600)
        env.update({source: 'protected-file', f'{prefix}_OPENBAO_VERSION': '1', file_key: str(path)})
    return env


def test_five_scopes_qualified_without_mutating_env(native_env):
    original = native_env.copy()
    result = read_native_startup_material(native_env)
    assert native_env == original
    assert len(result.values) == 9
    assert 'synthetic' not in repr(result)


@pytest.mark.parametrize(
    'key,value',
    [
        ('DATABASE_URL_SOURCE', 'env'),
        ('REDIS_OPENBAO_VERSION', '2'),
        ('SECRET_KEY', 'legacy'),
        ('REPORT_S3_SECRET_ACCESS_KEY', 'legacy'),
        ('REDIS_PASSWORD', 'legacy'),
        ('POSTGRES_PASSWORD', 'legacy'),
        ('ADMIN_PASSWORD', 'legacy'),
        ('KAORI_CONFIG_ENV_MODE', 'dotenv'),
        ('APP_ENV', 'development'),
    ],
)
def test_mixed_or_incomplete_authority_denied(native_env, key, value):
    native_env[key] = value
    with pytest.raises(ValueError, match='Native production startup material is unqualified'):
        read_native_startup_material(native_env)


@pytest.mark.parametrize('change', ['mode', 'unauthenticated', 'reused_key', 'placeholder'])
def test_native_material_negative_cases(native_env, change):
    from pathlib import Path

    if change == 'mode':
        Path(native_env['DATABASE_MATERIAL_FILE']).chmod(0o644)
    else:
        key = 'REDIS_MATERIAL_FILE' if change == 'unauthenticated' else 'RESOLVER_SIGNING_KEY_FILE'
        path = Path(native_env[key])
        document = json.loads(path.read_text())
        if change == 'unauthenticated':
            document['material']['REDIS_URL'] = 'redis://redis:6379/0'
        else:
            document['material']['key'] = 'f' * 48 if change == 'reused_key' else 'change-me' * 6
        path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match='Native production startup material is unqualified'):
        read_native_startup_material(native_env)


def test_partial_selection_requires_complete_native_contract(native_env):
    assert native_startup_selected(native_env)
    assert not native_startup_selected({'APP_ENV': 'production'})
    assert native_startup_selected({'DATABASE_URL_SOURCE': 'protected-file'})
    with pytest.raises(ValueError):
        read_native_startup_material({'APP_ENV': 'production', 'DATABASE_URL_SOURCE': 'protected-file'})


def test_native_db_wait_reads_protected_dsn(native_env, monkeypatch):
    from scripts.wait_for_db import _database_url

    for name, value in native_env.items():
        monkeypatch.setenv(name, value)
    for name in read_native_startup_material(native_env).values:
        monkeypatch.delenv(name, raising=False)
    for name in (
        'REDIS_PASSWORD',
        'ADMIN_PASSWORD',
        'POSTGRES_PASSWORD',
        'KAORI_RUNTIME_PASSWORD',
        'KAORI_MIGRATOR_PASSWORD',
        'KAORI_DB_MIGRATION_URL',
        'BAO_PG_CONNECTION_URL',
        'REPORT_S3_ACCESS_KEY_ID',
        'REPORT_S3_SECRET_ACCESS_KEY',
        'ARCHIVE_S3_ACCESS_KEY_ID',
        'ARCHIVE_S3_SECRET_ACCESS_KEY',
        'KAORI_LDAP_BIND_PASSWORD',
        'KAORI_GOOGLE_CLIENT_SECRET',
        'KAORI_GITHUB_CLIENT_SECRET',
    ):
        monkeypatch.delenv(name, raising=False)
    assert _database_url() == read_native_startup_material(native_env).values['DATABASE_URL']
    monkeypatch.setenv('DATABASE_URL', 'postgresql://legacy:legacy@other/other')
    with pytest.raises(RuntimeError):
        _database_url()


@pytest.mark.parametrize('driver', ['postgresql', 'postgresql+psycopg2'])
def test_native_db_wait_consumes_only_admitted_snapshot(native_env, monkeypatch, driver):
    from pathlib import Path
    from unittest.mock import Mock

    from app.security import native_server_startup
    from scripts.wait_for_db import _database_url

    # Full Admission supplies a legacy test-database URL to the test process.
    # This case tests protected-only startup; the mixed-source case is tested separately.
    monkeypatch.delenv('DATABASE_URL', raising=False)
    for name, value in native_env.items():
        monkeypatch.setenv(name, value)
    path = Path(native_env['DATABASE_MATERIAL_FILE'])
    envelope = json.loads(path.read_text())
    envelope['material']['DATABASE_URL'] = f'{driver}://kaori_runtime:synthetic@postgres:5432/kaori'
    path.write_text(json.dumps(envelope))
    qualified = read_native_startup_material(native_env)

    def replace_after_admission(_env):
        envelope['material']['DATABASE_URL'] = 'postgresql://kaori_runtime:replace-me@postgres:5432/kaori'
        path.write_text(json.dumps(envelope))
        return qualified

    admission = Mock(side_effect=replace_after_admission)
    monkeypatch.setattr(native_server_startup, 'read_native_startup_material', admission)
    assert _database_url() == 'postgresql://kaori_runtime:synthetic@postgres:5432/kaori'
    admission.assert_called_once()


@pytest.mark.parametrize('driver', ['postgresql', 'postgresql+psycopg2', 'postgresql+psycopg'])
def test_production_validator_accepts_admitted_native_dsn(native_env, monkeypatch, capsys, driver):
    from pathlib import Path

    from scripts.validate_production_env import main

    path = Path(__file__).resolve().parents[2] / 'deploy/env/app.env.example'
    for line in path.read_text().splitlines():
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            monkeypatch.setenv(key, value)
    for key, value in native_env.items():
        monkeypatch.setenv(key, value)
    for key in read_native_startup_material(native_env).values:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('KAORI_IMAGE', 'registry.invalid/kaori:v0.3.0')
    monkeypatch.setenv('TRUSTED_HOSTS', 'kaori.invalid')
    monkeypatch.setenv('KAORI_PUBLIC_BASE_URL', 'https://kaori.invalid')
    database_file = Path(native_env['DATABASE_MATERIAL_FILE'])
    envelope = json.loads(database_file.read_text())
    envelope['material']['DATABASE_URL'] = f'{driver}://kaori_runtime:synthetic@postgres:5432/kaori'
    database_file.write_text(json.dumps(envelope))
    assert main() == 0
    output = capsys.readouterr()
    assert 'Application configuration verified.' in output.out.splitlines()
    assert 'Application configuration validation failed' not in output.out + output.err
    assert 'ERROR:' not in output.err
    assert 'synthetic' not in output.out + output.err


def _native_connection_app(native_env, monkeypatch):
    from flask import Flask

    app = Flask(__name__)
    for name, value in native_env.items():
        monkeypatch.setenv(name, value)
    app.config.update(native_env)
    app.config.update(
        SQLALCHEMY_DATABASE_URI='',
        CELERY={'broker_url': '', 'result_backend': '', 'task_default_queue': 'existing'},
    )
    return app


def test_native_connection_publication_uses_admitted_snapshot(native_env, monkeypatch):
    from unittest.mock import Mock

    from app.security import native_server_startup, runtime_connection_material

    app = _native_connection_app(native_env, monkeypatch)
    qualified = read_native_startup_material(native_env)
    admission = Mock(return_value=qualified)
    reread = Mock(side_effect=AssertionError('unexpected second envelope read'))
    monkeypatch.setattr(native_server_startup, 'read_native_startup_material', admission)
    monkeypatch.setattr(runtime_connection_material, '_read', reread)
    original_celery = app.config['CELERY']
    runtime_connection_material.init_runtime_connections(app)
    assert app.config['SQLALCHEMY_DATABASE_URI'] == qualified.values['DATABASE_URL']
    for name in runtime_connection_material.REDIS_KEYS:
        assert app.config[name] == qualified.values[name]
    assert app.config['CELERY'] == {
        'broker_url': qualified.values['CELERY_BROKER_URL'],
        'result_backend': qualified.values['CELERY_RESULT_BACKEND'],
        'task_default_queue': 'existing',
    }
    assert original_celery['broker_url'] == ''
    admission.assert_called_once()
    reread.assert_not_called()


@pytest.mark.parametrize(
    'name',
    [
        'DATABASE_URL_SOURCE',
        'DATABASE_OPENBAO_VERSION',
        'DATABASE_MATERIAL_FILE',
        'REDIS_CONNECTION_SOURCE',
        'REDIS_OPENBAO_VERSION',
        'REDIS_MATERIAL_FILE',
    ],
)
def test_native_connection_selector_drift_denies_publication(native_env, monkeypatch, name):
    from app.security import runtime_connection_material

    app = _native_connection_app(native_env, monkeypatch)
    app.config[name] = 'different'
    before = dict(app.config)
    with pytest.raises(runtime_connection_material.RuntimeConnectionMaterialError, match='unqualified'):
        runtime_connection_material.init_runtime_connections(app)
    assert dict(app.config) == before


@pytest.mark.parametrize('scope', ['DATABASE', 'REDIS'])
def test_native_connection_valid_alternate_envelope_denied(native_env, monkeypatch, tmp_path, scope):
    import shutil
    from pathlib import Path

    from app.security import runtime_connection_material

    app = _native_connection_app(native_env, monkeypatch)
    name = f'{scope}_MATERIAL_FILE'
    alternate = tmp_path / 'alternate.json'
    shutil.copyfile(Path(native_env[name]), alternate)
    alternate.chmod(0o600)
    app.config[name] = str(alternate)
    before = dict(app.config)
    with pytest.raises(runtime_connection_material.RuntimeConnectionMaterialError, match='unqualified'):
        runtime_connection_material.init_runtime_connections(app)
    assert dict(app.config) == before


def test_external_material_only_admitted_by_explicit_migration_context(native_env):
    from pathlib import Path

    from app.security.runtime_connection_material import (
        external_database_identity,
        external_database_payload,
        parse_external_database_url,
    )

    url = 'postgresql://app_login:synthetic@db.invalid/appdb?sslmode=verify-full&sslrootcert=/ca.pem'
    system_id = '7450000000000000001'
    identity = external_database_identity(parse_external_database_url(url))
    material = external_database_payload(url, expected_system_id=system_id)
    Path(native_env['DATABASE_MATERIAL_FILE']).write_text(json.dumps({'version': 1, 'material': material}))
    with pytest.raises(ValueError):
        read_native_startup_material(native_env)
    result = read_native_startup_material(native_env, external_migration=(system_id, identity))
    assert result.values['DATABASE_URL'] == material['DATABASE_URL']
    with pytest.raises(ValueError):
        read_native_startup_material(native_env, external_migration=('7450000000000000002', identity))


def test_external_normal_runtime_requires_exact_authority_and_never_uses_other_credentials(monkeypatch):
    from scripts import server_database_boundary as boundary

    cluster = '12345678-1234-4234-9234-123456789abc'
    source = 'a' * 40
    identity = ('db.invalid', 5432, 'appdb', 'runtime_login', '/openbao/config/tls/postgres-ca.pem')
    url = 'postgresql://runtime_login:synthetic@db.invalid/appdb'
    calls = []

    def operator(actual_cluster, actual_source):
        assert (actual_cluster, actual_source) == (cluster, source)
        return url, {'system_id': '7450000000000000001', 'runtime_identity': identity, 'storage_database': 'secretdb'}

    def connect(actual_url, **kwargs):
        calls.append((actual_url, kwargs))
        return object()

    monkeypatch.setattr(boundary, '_external_runtime_operator', operator)
    monkeypatch.setattr(boundary, 'external_runtime_connection', connect)
    monkeypatch.setenv('APP_BUILD_SHA', source)
    monkeypatch.setenv('KAORI_EXTERNAL_RUNTIME_CLUSTER_ID', cluster)
    monkeypatch.delenv('KAORI_POSTGRES_DEPLOYMENT_PROFILE', raising=False)
    with pytest.raises(RuntimeError):
        boundary.external_normal_runtime_connect(url)
    monkeypatch.setenv('KAORI_POSTGRES_DEPLOYMENT_PROFILE', 'external')
    with pytest.raises(RuntimeError):
        boundary.external_normal_runtime_connect(url + '?different=1')
    monkeypatch.setenv('KAORI_EXTERNAL_RUNTIME_CLUSTER_ID', 'wrong')
    with pytest.raises(RuntimeError):
        boundary.external_normal_runtime_connect(url)
    assert not calls
    monkeypatch.setenv('KAORI_EXTERNAL_RUNTIME_CLUSTER_ID', cluster)
    boundary.external_normal_runtime_connect(url)
    assert calls == [
        (url, {'system_id': '7450000000000000001', 'runtime_identity': identity, 'storage_database': 'secretdb'})
    ]
