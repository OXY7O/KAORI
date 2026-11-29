"""Synthetic protected runtime connection configuration regressions (#5620)."""

import json
from pathlib import Path

import pytest
from flask import Flask

from app.security import runtime_connection_material as material

_DATABASE_URL = 'postgresql://kaori_runtime:synthetic%40password@db:5432/kaori'
_REDIS = {
    'REDIS_URL': 'redis://:synthetic@redis:6379/0',
    'CELERY_BROKER_URL': 'redis://:synthetic@redis:6379/1',
    'CELERY_RESULT_BACKEND': 'redis://:synthetic@redis:6379/3',
    'RATELIMIT_STORAGE_URI': 'redis://:synthetic@redis:6379/2',
}


def _database_payload() -> dict[str, object]:
    return {'schema': material.DATABASE_SCHEMA, 'DATABASE_URL': _DATABASE_URL}


def _redis_payload() -> dict[str, object]:
    return {'schema': material.REDIS_SCHEMA, **_REDIS}


def _write(path: Path, payload: object) -> str:
    path.write_text(json.dumps({'version': 1, 'material': payload}), encoding='utf-8')
    path.chmod(0o600)
    return str(path)


def _app(tmp_path: Path) -> Flask:
    app = Flask(__name__)
    app.config.update(
        APP_ENV='development',
        DATABASE_URL_SOURCE='protected-file',
        DATABASE_OPENBAO_VERSION='1',
        DATABASE_MATERIAL_FILE=_write(tmp_path / 'db.json', _database_payload()),
        REDIS_CONNECTION_SOURCE='protected-file',
        REDIS_OPENBAO_VERSION='1',
        REDIS_MATERIAL_FILE=_write(tmp_path / 'redis.json', _redis_payload()),
        SQLALCHEMY_DATABASE_URI='',
        CELERY={'broker_url': '', 'result_backend': '', 'task_default_queue': 'existing'},
    )
    return app


def test_selected_connections_preserve_effective_values(tmp_path: Path) -> None:
    app = _app(tmp_path)
    original_celery = app.config['CELERY']
    material.init_runtime_connections(app)
    assert app.config['SQLALCHEMY_DATABASE_URI'] == _DATABASE_URL
    for key, value in _REDIS.items():
        assert app.config[key] == value
    assert app.config['CELERY'] == {
        'broker_url': _REDIS['CELERY_BROKER_URL'],
        'result_backend': _REDIS['CELERY_RESULT_BACKEND'],
        'task_default_queue': 'existing',
    }
    assert original_celery['broker_url'] == ''


def test_default_env_retains_existing_config() -> None:
    app = Flask(__name__)
    app.config.update(SQLALCHEMY_DATABASE_URI=_DATABASE_URL, CELERY={'broker_url': 'existing'})
    before = dict(app.config)
    material.init_runtime_connections(app)
    assert dict(app.config) == before


@pytest.mark.parametrize(
    'url',
    [
        'postgresql://kaori_migrator:synthetic@db/kaori',
        'postgresql://postgres:synthetic@db/kaori',
        'postgresql://kaori_runtime@db/kaori',
        'postgresql://kaori_runtime:synthetic@db/kaori?user=postgres',
        'sqlite:///synthetic.db',
        'not-a-url',
    ],
)
def test_database_scope_denies_privileged_or_invalid_urls(url: str) -> None:
    with pytest.raises(material.RuntimeConnectionMaterialError, match='unqualified'):
        material.qualify_database_payload({**_database_payload(), 'DATABASE_URL': url})


@pytest.mark.parametrize('url', ['http://redis:6379/0', 'redis://redis:6379', 'redis://redis:6379/0?db=1'])
def test_invalid_redis_urls_denied(url: str) -> None:
    with pytest.raises(material.RuntimeConnectionMaterialError):
        material.qualify_redis_payload({**_redis_payload(), 'CELERY_BROKER_URL': url})


def test_effective_nonsecret_redis_options_preserved() -> None:
    values = material.qualify_redis_payload(
        {
            **_redis_payload(),
            'REDIS_URL': None,
            'CELERY_BROKER_URL': 'redis://redis:6379/1',
            'RATELIMIT_STORAGE_URI': 'memory://',
        }
    )
    assert values['REDIS_URL'] is None
    assert values['RATELIMIT_STORAGE_URI'] == 'memory://'


@pytest.mark.parametrize(
    'changes',
    [
        {'APP_ENV': 'production'},
        {'TESTING': True},
        {'DATABASE_URL_SOURCE': 'unknown'},
        {'SQLALCHEMY_DATABASE_URI': _DATABASE_URL},
        {'REDIS_URL': _REDIS['REDIS_URL']},
        {'CELERY': {'broker_url': _REDIS['CELERY_BROKER_URL']}},
        {'REDIS_OPENBAO_VERSION': '2'},
    ],
)
def test_invalid_sources_do_not_partially_publish(tmp_path: Path, changes: dict[str, object]) -> None:
    app = _app(tmp_path)
    app.config.update(changes)
    before = dict(app.config)
    with pytest.raises(material.RuntimeConnectionMaterialError):
        material.init_runtime_connections(app)
    assert dict(app.config) == before


def test_exact_equivalence_rejects_changed_db_index_and_missing_value() -> None:
    material.require_equivalent(_DATABASE_URL, _DATABASE_URL)
    with pytest.raises(material.RuntimeConnectionMaterialError):
        material.require_equivalent(_REDIS['CELERY_BROKER_URL'], _REDIS['CELERY_RESULT_BACKEND'])
    with pytest.raises(material.RuntimeConnectionMaterialError):
        material.require_equivalent(None, _DATABASE_URL)
