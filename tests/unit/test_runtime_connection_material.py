"""Synthetic protected runtime connection configuration regressions (#5620)."""

import json
import os
import subprocess
import sys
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


_EXTERNAL_SYSTEM_ID = '7450000000000000001'
_EXTERNAL_IDENTITY = ('db.example.invalid', 5432, 'appdb', 'app_login', '/run/kaori/trust/db-ca.pem')
_EXTERNAL_URL = (
    'postgresql://app_login:synthetic%40password@db.example.invalid:5432/appdb'
    '?sslmode=verify-full&sslrootcert=/run/kaori/trust/db-ca.pem'
)


def test_external_candidate_has_distinct_schema_and_strict_tls():
    payload = material.external_database_payload(_EXTERNAL_URL, expected_system_id=_EXTERNAL_SYSTEM_ID)
    raw = material.qualify_external_database_payload(
        payload,
        expected_system_id=_EXTERNAL_SYSTEM_ID,
        expected_identity=_EXTERNAL_IDENTITY,
    )
    assert raw == _EXTERNAL_URL + '&gssencmode=disable&ssl_min_protocol_version=TLSv1.2'
    assert set(payload) == {'schema', 'DATABASE_URL', 'system_identifier'}
    with pytest.raises(material.RuntimeConnectionMaterialError):
        material.qualify_database_payload(payload)
    with pytest.raises(material.RuntimeConnectionMaterialError):
        material.qualify_external_database_payload(
            _database_payload(),
            expected_system_id=_EXTERNAL_SYSTEM_ID,
            expected_identity=_EXTERNAL_IDENTITY,
        )


@pytest.mark.parametrize(
    'scenario',
    [
        'system',
        'schema',
        'tls',
        'gss',
        'min-tls',
        'extra',
        'missing',
        'host',
        'port',
        'database',
        'login',
        'ca',
    ],
)
def test_external_candidate_refuses_changed_authority(scenario):
    payload = material.external_database_payload(_EXTERNAL_URL, expected_system_id=_EXTERNAL_SYSTEM_ID)
    if scenario == 'system':
        payload['system_identifier'] = '7450000000000000002'
    elif scenario == 'schema':
        payload['schema'] = material.DATABASE_SCHEMA
    elif scenario == 'tls':
        payload['DATABASE_URL'] = payload['DATABASE_URL'].replace('verify-full', 'require')
    elif scenario == 'gss':
        payload['DATABASE_URL'] = payload['DATABASE_URL'].replace('gssencmode=disable', 'gssencmode=prefer')
    elif scenario == 'min-tls':
        payload['DATABASE_URL'] = payload['DATABASE_URL'].replace('TLSv1.2', 'TLSv1.1')
    elif scenario == 'extra':
        payload['migration'] = 'private-test-value'
    elif scenario in ('host', 'port', 'database', 'login', 'ca'):
        old, new = {
            'host': ('db.example.invalid', 'other.example.invalid'),
            'port': (':5432/', ':6432/'),
            'database': ('/appdb?', '/otherdb?'),
            'login': ('app_login:', 'ddl_login:'),
            'ca': ('db-ca.pem', 'other-ca.pem'),
        }[scenario]
        payload['DATABASE_URL'] = payload['DATABASE_URL'].replace(old, new)
    else:
        del payload['system_identifier']
    with pytest.raises(material.RuntimeConnectionMaterialError) as exc:
        material.qualify_external_database_payload(
            payload,
            expected_system_id=_EXTERNAL_SYSTEM_ID,
            expected_identity=_EXTERNAL_IDENTITY,
        )
    assert 'synthetic' not in str(exc.value) and 'private-test-value' not in str(exc.value)


def test_external_candidate_cannot_activate_current_runtime(tmp_path: Path):
    app = _app(tmp_path)
    payload = material.external_database_payload(_EXTERNAL_URL, expected_system_id=_EXTERNAL_SYSTEM_ID)
    app.config['DATABASE_MATERIAL_FILE'] = _write(tmp_path / 'external.json', payload)
    before = dict(app.config)
    with pytest.raises(material.RuntimeConnectionMaterialError):
        material.init_runtime_connections(app)
    assert dict(app.config) == before


def test_testing_profile_does_not_inherit_native_runtime_material(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        'DATABASE_URL_SOURCE',
        'REDIS_CONNECTION_SOURCE',
        'SECRET_KEY_SOURCE',
        'INTEGRATION_CREDENTIAL_KEY_SOURCE',
        'RESOLVER_TOKEN_SIGNING_KEY_SOURCE',
    ):
        monkeypatch.setenv(key, 'protected-file')
    for key in (
        'DATABASE_MATERIAL_FILE',
        'REDIS_MATERIAL_FILE',
        'FLASK_SIGNING_KEY_FILE',
        'INTEGRATION_KEYRING_FILE',
        'RESOLVER_SIGNING_KEY_FILE',
    ):
        monkeypatch.setenv(key, '/nonexistent/deployment-material')
    for key in (
        'TEST_REDIS_URL',
        'TEST_CELERY_BROKER_URL',
        'TEST_CELERY_RESULT_BACKEND',
        'TEST_RATELIMIT_STORAGE_URI',
        'TEST_INTEGRATION_CREDENTIAL_KEY',
        'TEST_INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
        'TEST_RESOLVER_TOKEN_SIGNING_KEY',
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('TEST_DATABASE_URL', 'postgresql://postgres:postgres@localhost/kaori_test')
    monkeypatch.setenv('REDIS_URL', 'redis://deployment.invalid/0')
    monkeypatch.setenv('INTEGRATION_CREDENTIAL_KEY', 'deployment-only')
    result = subprocess.run(
        [
            sys.executable,
            '-c',
            """
from flask import Flask
from app.config.default import Config
from app.config.testing import TestingConfig
from app.security.credentials import init_integration_keyring
from app.security.runtime_connection_material import init_runtime_connections
from app.security.resolver_signing_key import select_startup_signing_key

app = Flask(__name__)
app.config.from_object(TestingConfig)
init_integration_keyring(app)
init_runtime_connections(app)
assert app.config['SQLALCHEMY_DATABASE_URI'].endswith('/kaori_test')
assert app.config['REDIS_URL'] is None
assert app.config['CELERY']['broker_url'] == 'memory://'
assert app.config['CELERY']['result_backend'] == 'cache+memory://'
assert app.config['RATELIMIT_STORAGE_URI'] == 'memory://'
assert app.config['INTEGRATION_CREDENTIAL_KEY'] == 'synthetic-test-integration-key'
assert select_startup_signing_key(app.config) == ''
assert Config.DATABASE_URL_SOURCE == 'protected-file'
assert Config.REDIS_CONNECTION_SOURCE == 'protected-file'
assert Config.INTEGRATION_CREDENTIAL_KEY_SOURCE == 'protected-file'
assert Config.RESOLVER_TOKEN_SIGNING_KEY_SOURCE == 'protected-file'
""",
        ],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr



@pytest.mark.parametrize('case', ['valid', 'bad_path', 'cookie_key', 'bad_key', 'fallback'])
def test_protected_web_budget_overlap(tmp_path: Path, monkeypatch, case: str):
    app = _app(tmp_path)
    known_path = '/run/kaori/startup/login-budget-overlap.json'
    raw = {'schema': 'kaori.login_budget.overlap.v1', 'budget_key': 'aa' * 32}
    app.config.update(AUTH_LOGIN_BUDGET_MATERIAL_FILE=known_path,
                      RATELIMIT_ENABLED=True, SECRET_KEY=b'b' * 32)
    if case == 'bad_path':
        app.config['AUTH_LOGIN_BUDGET_MATERIAL_FILE'] = '/tmp/not-qualified'
    elif case == 'cookie_key':
        app.config['SECRET_KEY'] = b'\xaa' * 32
    elif case == 'bad_key':
        raw['budget_key'] = 'not-a-key'
    elif case == 'fallback':
        app.config['RATELIMIT_IN_MEMORY_FALLBACK_ENABLED'] = True
    read = material.read_protected_material
    local_path = _write(tmp_path / 'overlap.json', raw)
    monkeypatch.setattr(material, 'read_protected_material', lambda path, *, version: read(
        local_path if path == known_path else path, version=version,
    ))
    if case == 'valid':
        material.init_runtime_connections(app)
        assert app.config['AUTH_LOGIN_BUDGET_PHASE'] == 'overlap'
        assert app.config['AUTH_LOGIN_BUDGET_KEY'] == bytes.fromhex('aa' * 32)
        assert app.config['SECRET_KEY'] == b'b' * 32
    else:
        with pytest.raises(material.RuntimeConnectionMaterialError):
            material.init_runtime_connections(app)
        assert 'AUTH_LOGIN_BUDGET_KEY' not in app.config


def test_native_installer_generates_scoped_acl_and_matching_overlap_envelope(tmp_path):
    import hashlib
    import hmac

    project = tmp_path / 'project'
    redis = project / 'redis'
    startup = project / 'startup'
    redis.mkdir(mode=0o700, parents=True)
    startup.mkdir(mode=0o700)
    env = redis / 'redis.env'
    env.touch(mode=0o600)
    budget, password = 'ab' * 32, 'cd' * 32
    source = redis / 'inventory-authentication-budget.json'
    source.write_text(json.dumps({
        'schema': 'kaori.login_budget.redis_acl.v1', 'budget_key': budget, 'password': password,
    }))
    source.chmod(0o600)
    installer = (Path(__file__).resolve().parents[2] / 'scripts/devcontainer/fresh-common.sh').read_text()
    code = installer.split("<<'PY' || abort 'Redis service material delivery failed'\n", 1)[1].split('\nPY\n', 1)[0]
    # The shell owns the final Redis UID handoff; exercise its actual private
    # material generation before that step, without touching any Docker target.
    result = subprocess.run(
        [sys.executable, '-I', '-c', code, str(project), 'fresh'],
        capture_output=True, text=True, check=False, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    lock = (redis / 'users.acl').read_text().splitlines()[1]
    assert 'user kaori_inventory_authentication_budget on #' + hashlib.sha256(password.encode()).hexdigest() in lock
    for kind in ('identity', 'origin-identity'):
        prefix = f'kaori:login-{kind}:'
        namespace = hmac.digest(bytes.fromhex(budget), (prefix + 'namespace:v1').encode(), 'sha256').hex()[:24]
        assert f'~{prefix}v1:{namespace}:[0-3]' + '[0-9a-f]' * 4 in lock
    assert ' ~* ' not in lock and ' +@all' not in lock and ' +select|2 ' in lock
    overlap = startup / 'login-budget-overlap.json'
    assert overlap.stat().st_mode & 0o777 == 0o600
    assert json.loads(overlap.read_text()) == {
        'version': 1, 'material': {'schema': 'kaori.login_budget.overlap.v1', 'budget_key': budget},
    }
