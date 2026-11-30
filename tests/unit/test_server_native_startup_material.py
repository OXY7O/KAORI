"""Synthetic native production startup material admission; no server mutation."""
import json

import pytest

from scripts.validate_production_env import read_native_startup_material


@pytest.fixture
def native_env(tmp_path):
    env = {'APP_ENV': 'production', 'KAORI_CONFIG_ENV_MODE': 'process', 'FLASK_SKIP_DOTENV': '1'}
    scopes = (
        ('SECRET_KEY_SOURCE', 'FLASK', 'FLASK_SIGNING_KEY_FILE',
         {'schema': 'kaori.secrets.kv2.flask_signing_key.v1', 'key': 'f' * 48}),
        ('INTEGRATION_CREDENTIAL_KEY_SOURCE', 'INTEGRATION', 'INTEGRATION_KEYRING_FILE',
         {'schema': 'kaori.secrets.kv2.integration_credential_keyring.v1', 'current': 'i' * 48, 'previous': ['p' * 48]}),
        ('RESOLVER_TOKEN_SIGNING_KEY_SOURCE', 'RESOLVER', 'RESOLVER_SIGNING_KEY_FILE',
         {'schema': 'kaori.secrets.kv2.resolver_token_signing_key.v1', 'key': 's' * 48}),
        ('DATABASE_URL_SOURCE', 'DATABASE', 'DATABASE_MATERIAL_FILE',
         {'schema': 'kaori.secrets.kv2.postgresql_runtime_connection.v1',
          'DATABASE_URL': 'postgresql://kaori_runtime:synthetic@postgres:5432/kaori'}),
        ('REDIS_CONNECTION_SOURCE', 'REDIS', 'REDIS_MATERIAL_FILE',
         {'schema': 'kaori.secrets.kv2.redis_client_connections.v1',
          'REDIS_URL': 'redis://:synthetic@redis:6379/0', 'CELERY_BROKER_URL': 'redis://:synthetic@redis:6379/1',
          'RATELIMIT_STORAGE_URI': 'redis://:synthetic@redis:6379/2',
          'CELERY_RESULT_BACKEND': 'redis://:synthetic@redis:6379/3'}),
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


@pytest.mark.parametrize('key,value', [
    ('DATABASE_URL_SOURCE', 'env'), ('REDIS_OPENBAO_VERSION', '2'), ('SECRET_KEY', 'legacy'),
    ('REPORT_S3_SECRET_ACCESS_KEY', 'legacy'), ('REDIS_PASSWORD', 'legacy'),
    ('POSTGRES_PASSWORD', 'legacy'), ('ADMIN_PASSWORD', 'legacy'),
    ('KAORI_CONFIG_ENV_MODE', 'dotenv'), ('APP_ENV', 'development'),
])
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
