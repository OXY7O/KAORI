"""Native DB role-job delivery does not replace privileged role admission."""
import json

import pytest

from scripts.server_database_boundary import ensure_same_target, runtime_database_url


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
