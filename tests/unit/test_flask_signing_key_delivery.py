"""Synthetic Flask signing compatibility without changing session policy (#5617)."""

import json
from pathlib import Path

import pytest
from flask import Flask, session
from flask_login.utils import decode_cookie, encode_cookie
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.security import flask_signing_key as credentials

_KEY = ' synthetic-only-flask-signing-key-0001 '


def _config(path: Path) -> dict[str, object]:
    return {
        'SECRET_KEY_SOURCE': 'protected-file',
        'FLASK_OPENBAO_VERSION': '1',
        'FLASK_SIGNING_KEY_FILE': str(path),
    }


def _write(path: Path, *, key: object = _KEY, version: int = 1) -> None:
    path.write_text(
        json.dumps({'version': version, 'material': {'schema': credentials.SCHEMA, 'key': key}}),
        encoding='utf-8',
    )
    path.chmod(0o600)


def _app(key: object) -> Flask:
    app = Flask(__name__)
    app.config['SECRET_KEY'] = key

    @app.get('/set')
    def set_session():
        session['synthetic'] = 'retained'
        return 'ok'

    @app.get('/read')
    def read_session():
        return session.get('synthetic', 'absent')

    return app


def test_existing_session_and_remember_signature_compatible(tmp_path: Path) -> None:
    path = tmp_path / 'key.json'
    _write(path)
    legacy = _app(_KEY)
    relocated = _app(credentials.select_startup_signing_key(_config(path)))
    assert relocated.config['SECRET_KEY'] == _KEY
    with legacy.test_client() as client:
        client.get('/set')
        cookie = client.get_cookie('session')
        assert cookie is not None
    with relocated.test_client() as client:
        client.set_cookie('session', cookie.value)
        assert client.get('/read').get_data(as_text=True) == 'retained'
    with legacy.app_context():
        remember = encode_cookie('17:4')
    with relocated.app_context():
        assert decode_cookie(remember) == '17:4'
    wrong = _app('synthetic-different-signing-key-0001')
    with wrong.test_client() as client:
        client.set_cookie('session', cookie.value)
        assert client.get('/read').get_data(as_text=True) == 'absent'
    with wrong.app_context():
        assert decode_cookie(remember) is None


def test_signed_token_compatibility(tmp_path: Path) -> None:
    path = tmp_path / 'key.json'
    _write(path)
    old = URLSafeTimedSerializer(_KEY, salt='synthetic-proof')
    selected = credentials.select_startup_signing_key(_config(path))
    assert isinstance(selected, str)
    new = URLSafeTimedSerializer(selected, salt='synthetic-proof')
    token = old.dumps({'synthetic': 'proof'})
    assert new.loads(token, max_age=60) == {'synthetic': 'proof'}
    with pytest.raises(BadSignature):
        URLSafeTimedSerializer('different', salt='synthetic-proof').loads(token, max_age=60)


def test_legacy_default_is_not_transformed() -> None:
    assert credentials.select_startup_signing_key({'SECRET_KEY': _KEY}) == _KEY
    assert credentials.select_startup_signing_key({'SECRET_KEY': None}) is None


@pytest.mark.parametrize('source', ['', 'unknown', 'openbao'])
def test_unknown_source_denied(source: str) -> None:
    with pytest.raises(credentials.FlaskSigningKeyError):
        credentials.select_startup_signing_key({'SECRET_KEY_SOURCE': source, 'SECRET_KEY': _KEY})


@pytest.mark.parametrize('key', [None, '', 'change-me', ' ' * 32, 'x' * 4097, 'x' * 32 + '\n'])
def test_invalid_payload_denied(key: object, tmp_path: Path) -> None:
    path = tmp_path / 'key.json'
    _write(path, key=key)
    with pytest.raises(credentials.FlaskSigningKeyError):
        credentials.select_startup_signing_key(_config(path))


def test_mixed_source_and_version_mismatch_denied(tmp_path: Path) -> None:
    path = tmp_path / 'key.json'
    _write(path, version=2)
    with pytest.raises(credentials.FlaskSigningKeyError):
        credentials.select_startup_signing_key(_config(path))
    _write(path)
    with pytest.raises(credentials.FlaskSigningKeyError):
        credentials.select_startup_signing_key({**_config(path), 'SECRET_KEY': _KEY})


def test_unsafe_file_denied(tmp_path: Path) -> None:
    path = tmp_path / 'key.json'
    _write(path)
    path.chmod(0o644)
    with pytest.raises(credentials.FlaskSigningKeyError):
        credentials.select_startup_signing_key(_config(path))


def test_testing_profile_uses_explicit_test_key_not_deployment_file(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config.default import Config
    from app.config.testing import TestingConfig

    monkeypatch.setattr(Config, 'SECRET_KEY_SOURCE', 'protected-file')
    monkeypatch.setattr(Config, 'FLASK_OPENBAO_VERSION', '1')
    monkeypatch.setattr(Config, 'FLASK_SIGNING_KEY_FILE', '/nonexistent/deployment-signing-key')
    app = Flask(__name__)
    app.config.from_object(TestingConfig)
    assert app.config['SECRET_KEY_SOURCE'] == 'env'
    assert app.config['FLASK_OPENBAO_VERSION'] is None
    assert app.config['FLASK_SIGNING_KEY_FILE'] is None
    assert credentials.select_startup_signing_key(app.config) == TestingConfig.SECRET_KEY
    assert Config.SECRET_KEY_SOURCE == 'protected-file'
