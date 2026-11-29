"""Synthetic scoped startup publication and pre-delivery tests (#5622)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.security import startup_credential_delivery as delivery
from app.security.protected_startup_material import read_protected_material

_KEY = 'synthetic-flask-key-for-local-test-only'


@pytest.fixture
def native(monkeypatch: pytest.MonkeyPatch):
    client = Mock()
    monkeypatch.setattr(delivery, 'registered_target', Mock(return_value=SimpleNamespace(
        endpoint='https://secret-store:8200', auth_mount='approle', cluster_id='synthetic-cluster'
    )))
    monkeypatch.setattr(delivery, 'OpenBaoClient', Mock(return_value=client))
    monkeypatch.setattr(delivery, '_check_token', Mock())
    monkeypatch.setattr(delivery, '_require_current_cluster', Mock())
    monkeypatch.setattr(delivery, 'read_exact_material', Mock(return_value={
        'schema': delivery.flask_signing_key.SCHEMA, 'key': _KEY
    }))
    return client


def _app() -> Flask:
    app = Flask(__name__)
    app.config.update(APP_ENV='development', SECRET_KEY=_KEY)
    return app


def _operate(action: str, version: int = 1):
    return delivery.operate('flask-signing', action=action, provider_id=12, version=version, token='synthetic-token')


def test_create_only_publication(native) -> None:
    native._request.side_effect = [(404, {}), (200, {'data': {'version': 1}})]
    with _app().app_context():
        assert _operate('publish') is None
    request = native._request.call_args_list[1]
    assert request.kwargs['payload']['options'] == {'cas': 0}
    assert request.args[0] == '/v1/' + delivery.SCOPES['flask-signing'].data_path


@pytest.mark.parametrize('action', ['publish', 'compare'])
def test_existing_entry_never_overwritten(native, action: str) -> None:
    native._request.return_value = (200, {})
    with _app().app_context():
        assert _operate(action) is None
    assert native._request.call_count == 1


@pytest.mark.parametrize('action,version', [('compare', 1), ('stage', 1), ('publish', 2)])
def test_missing_entry_denied(native, action: str, version: int) -> None:
    native._request.return_value = (404, {})
    with _app().app_context(), pytest.raises(delivery.SecretProviderError):
        _operate(action, version)
    assert native._request.call_count == 1


def test_mismatch_denies_delivery(native, monkeypatch: pytest.MonkeyPatch) -> None:
    native._request.return_value = (200, {})
    monkeypatch.setattr(delivery, 'read_exact_material', Mock(return_value={
        'schema': delivery.flask_signing_key.SCHEMA, 'key': 'different-synthetic-key'
    }))
    stage = Mock()
    monkeypatch.setattr(delivery, '_stage', stage)
    with _app().app_context(), pytest.raises(delivery.SecretProviderError):
        _operate('stage')
    stage.assert_not_called()


def test_stage_protected_file(native, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    native._request.return_value = (200, {})
    target = tmp_path / 'private'
    target.mkdir(mode=0o700)
    monkeypatch.setattr(delivery.tempfile, 'mkdtemp', Mock(return_value=str(target)))
    with _app().app_context():
        path = _operate('stage')
    assert path is not None
    assert path.parent == target
    assert path.stat().st_mode & 0o777 == 0o600
    assert read_protected_material(str(path), version=1) == {
        'schema': delivery.flask_signing_key.SCHEMA, 'key': _KEY
    }
    assert native._request.call_count == 1


def test_wrong_policy_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Mock()
    monkeypatch.setattr(delivery, '_verify_inspection_authority', Mock())
    client._request.return_value = (200, {'data': {'policies': ['other'], 'identity_policies': []}})
    with pytest.raises(delivery.SecretProviderError):
        delivery._check_token(client, 'synthetic-token', 'kaori-startup-flask-signing-compare')


def test_selected_source_and_production_deny(native) -> None:
    app = _app()
    for changes in ({'SECRET_KEY_SOURCE': 'protected-file'}, {'APP_ENV': 'production'}):
        app.config.update(APP_ENV='development', SECRET_KEY_SOURCE='env')
        app.config.update(changes)
        with app.app_context(), pytest.raises(delivery.SecretProviderError):
            _operate('publish')
    native._request.assert_not_called()


def test_keyring_effective_order_preserved() -> None:
    config = {
        'APP_ENV': 'development',
        'INTEGRATION_CREDENTIAL_KEY': ' current ',
        'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS': ' old,current,older,old ',
    }
    assert delivery.legacy_payload('integration-keyring', config) == {
        'schema': delivery.integration_keyring_material.SCHEMA,
        'current': 'current',
        'previous': ['old', 'older'],
    }


def test_redis_nested_drift_denied() -> None:
    with pytest.raises(delivery.SecretProviderError):
        delivery.legacy_payload('redis-clients', {
            'APP_ENV': 'development',
            'CELERY': {'broker_url': 'redis://redis:6379/0'},
            'CELERY_BROKER_URL': 'redis://redis:6379/1',
        })
