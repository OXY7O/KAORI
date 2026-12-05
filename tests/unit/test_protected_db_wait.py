"""Protected database pre-start source contract (#5626)."""

import json

import pytest

from scripts.wait_for_db import _database_url


def test_protected_wait_uses_runtime_envelope(monkeypatch, tmp_path):
    path = tmp_path / 'db.json'
    path.write_text(
        json.dumps(
            {
                'version': 1,
                'material': {
                    'schema': 'kaori.secrets.kv2.postgresql_runtime_connection.v1',
                    'DATABASE_URL': 'postgresql+psycopg2://kaori_runtime:synthetic@db:5432/kaori',
                },
            }
        )
    )
    path.chmod(0o600)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('DATABASE_URL_SOURCE', 'protected-file')
    monkeypatch.setenv('DATABASE_OPENBAO_VERSION', '1')
    monkeypatch.setenv('DATABASE_MATERIAL_FILE', str(path))
    monkeypatch.delenv('DATABASE_URL', raising=False)
    assert _database_url() == 'postgresql://kaori_runtime:synthetic@db:5432/kaori'
    monkeypatch.setenv('DATABASE_URL', 'legacy')
    with pytest.raises(RuntimeError, match='unqualified'):
        _database_url()
    monkeypatch.delenv('DATABASE_URL')
    monkeypatch.setenv('DATABASE_OPENBAO_VERSION', '2')
    with pytest.raises(RuntimeError, match='unqualified'):
        _database_url()


def test_existing_wait_source_unchanged(monkeypatch):
    monkeypatch.setenv('DATABASE_URL_SOURCE', 'env')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://synthetic@db/kaori')
    assert _database_url() == 'postgresql://synthetic@db/kaori'
