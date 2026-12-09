"""Resolver signing key relocation keeps existing effective HMAC material (#5613)."""

import hashlib
import hmac
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from flask import Flask

from app.common.resolver_contracts import ResolverError
from app.integrations.resolver_bootstrap import init_resolver_registry
from app.security import resolver_signing_key as credentials

_KEY = 'synthetic-only-signing-key-for-test-0001'


def _envelope() -> dict[str, object]:
    return {'version': 1, 'material': {'schema': credentials.SCHEMA, 'key': _KEY}}


def _write(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload), encoding='utf-8')
    path.chmod(0o600)


def _config(path: Path) -> dict[str, object]:
    return {
        'RESOLVER_TOKEN_SIGNING_KEY_SOURCE': 'protected-file',
        'RESOLVER_OPENBAO_VERSION': '1',
        'RESOLVER_SIGNING_KEY_FILE': str(path),
    }


def test_existing_env_and_disabled_actions_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    read = Mock(side_effect=AssertionError('unexpected protected file read'))
    monkeypatch.setattr(credentials, 'read_protected_signing_key', read)
    assert credentials.select_startup_signing_key({'RESOLVER_TOKEN_SIGNING_KEY': _KEY}) == _KEY
    app = Flask(__name__)
    init_resolver_registry(app)
    read.assert_not_called()


def test_protected_delivery_preserves_exact_hmac_and_startup_config(tmp_path: Path) -> None:
    path = tmp_path / 'key.json'
    _write(path, _envelope())
    material = credentials.read_protected_signing_key(str(path), version=1)
    assert material.key == _KEY
    assert _KEY not in repr(material)
    encoded = b'synthetic-token-payload'
    assert hmac.compare_digest(
        hmac.new(material.key.encode(), encoded, hashlib.sha256).digest(),
        hmac.new(_KEY.encode(), encoded, hashlib.sha256).digest(),
    )
    app = Flask(__name__)
    app.config.update(_config(path))
    init_resolver_registry(app)
    assert app.config['RESOLVER_TOKEN_SIGNING_KEY'] == _KEY


@pytest.mark.parametrize('source', ['unknown', 'openbao', ''])
def test_unknown_source_never_falls_back(source: str) -> None:
    with pytest.raises(credentials.ResolverSigningKeyError):
        credentials.select_startup_signing_key(
            {
                'RESOLVER_TOKEN_SIGNING_KEY_SOURCE': source,
                'RESOLVER_TOKEN_SIGNING_KEY': _KEY,
            }
        )


def test_mixed_source_denied_before_file_read(tmp_path: Path) -> None:
    with pytest.raises(credentials.ResolverSigningKeyError):
        credentials.select_startup_signing_key(
            {
                **_config(tmp_path / 'missing.json'),
                'RESOLVER_TOKEN_SIGNING_KEY': _KEY,
            }
        )


@pytest.mark.parametrize('version', ['0', '2', True, '-1', '', '12345678901'])
def test_invalid_or_mismatched_version_denied(tmp_path: Path, version: object) -> None:
    path = tmp_path / 'key.json'
    _write(path, _envelope())
    with pytest.raises(credentials.ResolverSigningKeyError):
        credentials.select_startup_signing_key({**_config(path), 'RESOLVER_OPENBAO_VERSION': version})


@pytest.mark.parametrize('key', ['', 'short', ' ' + _KEY, _KEY + '\n', 'x' * 4097, None])
def test_unqualified_payload_denied(key: object) -> None:
    with pytest.raises(credentials.ResolverSigningKeyError):
        credentials.qualify_signing_payload({'schema': credentials.SCHEMA, 'key': key})


def test_unsafe_file_and_symlink_denied(tmp_path: Path) -> None:
    path = tmp_path / 'key.json'
    _write(path, _envelope())
    link = tmp_path / 'link.json'
    link.symlink_to(path)
    with pytest.raises(credentials.ResolverSigningKeyError):
        credentials.select_startup_signing_key(_config(link))
    path.chmod(0o644)
    with pytest.raises(credentials.ResolverSigningKeyError):
        credentials.select_startup_signing_key(_config(path))


def test_duplicate_fields_and_wrong_schema_denied(tmp_path: Path) -> None:
    path = tmp_path / 'key.json'
    path.write_text('{"version":1,"version":1,"material":{}}', encoding='utf-8')
    path.chmod(0o600)
    with pytest.raises(credentials.ResolverSigningKeyError):
        credentials.select_startup_signing_key(_config(path))
    _write(path, {'version': 1, 'material': {'schema': 'wrong', 'key': _KEY}})
    with pytest.raises(credentials.ResolverSigningKeyError):
        credentials.select_startup_signing_key(_config(path))


def test_bootstrap_translates_protected_material_failure_before_registry_registration(tmp_path: Path) -> None:
    app = Flask(__name__)
    app.config.update(_config(tmp_path / 'missing.json'))
    with pytest.raises(ResolverError, match='Resolver signing key source or protected delivery is unqualified'):
        init_resolver_registry(app)
    assert 'kaori_resolver_registry' not in app.extensions
    assert 'kaori_resolver_registry_fingerprint' not in app.extensions
    assert not app.config.get('RESOLVER_TOKEN_SIGNING_KEY')
