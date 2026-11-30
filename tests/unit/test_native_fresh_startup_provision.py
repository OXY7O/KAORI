"""Native-first generation contracts without a live provider or primary DB."""
from pathlib import Path

import pytest

from scripts.devcontainer import provision_native_startup as native


def test_new_payloads_use_only_restricted_role_and_new_keys(tmp_path, monkeypatch):
    source = tmp_path / 'postgres-runtime.input'
    source.write_text('KAORI_RUNTIME_PASSWORD=' + 'p' * 36 + '\n', encoding='utf-8')
    source.chmod(0o600)
    monkeypatch.setattr(native, 'DB_ROOT', source)
    monkeypatch.setenv('SECRET_KEY', 'old-env-key-must-not-be-used')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://wrong:wrong@other/other')
    first = native._fresh_payloads()
    second = native._fresh_payloads()
    assert set(first) == {'flask-signing', 'integration-keyring', 'resolver-signing', 'postgresql-runtime'}
    for path, qualify, payload in first.values():
        assert path.startswith('kaori-config/data/')
        qualify(payload)
    for scope in ('flask-signing', 'integration-keyring', 'resolver-signing'):
        assert first[scope][2] != second[scope][2]
    assert first['integration-keyring'][2]['previous'] == []
    assert first['postgresql-runtime'][2]['DATABASE_URL'].endswith('@db:5432/kaori')
    assert 'old-env-key-must-not-be-used' not in str(first)


@pytest.mark.parametrize('mode', [0o644, 0o640, 0o400])
def test_provision_denies_noncanonical_input_mode(tmp_path, monkeypatch, mode):
    source = tmp_path / 'postgres-runtime.input'
    source.write_text('KAORI_RUNTIME_PASSWORD=' + 'p' * 36 + '\n', encoding='utf-8')
    source.chmod(mode)
    monkeypatch.setattr(native, 'DB_ROOT', source)
    with pytest.raises(RuntimeError):
        native._fresh_payloads()


def test_initial_policy_never_updates_or_deletes():
    path = 'kaori-config/data/application/flask-signing-key'
    publish = native._policy(path, write=True)
    read = native._policy(path, write=False)
    assert '"create", "read"' in publish
    assert 'update' not in publish and 'delete' not in publish and '*' not in publish
    assert 'create' not in read and 'update' not in read and '*' not in read


def test_fresh_overlay_has_no_existing_identity_or_storage_selectors():
    overlay = (Path(__file__).resolve().parents[2] / '.devcontainer/compose.fresh-native.yml').read_text()
    assert 'REPORT_STORAGE_BACKEND: local' in overlay
    assert 'ARCHIVE_STORAGE_BACKEND: local' in overlay
    assert 'KAORI_IDP_1_' not in overlay
    assert 'REPORT_OPENBAO_PROVIDER_ID' not in overlay
    assert 'ARCHIVE_OPENBAO_PROVIDER_ID' not in overlay
    assert 'DATABASE_URL_SOURCE: protected-file' in overlay
    assert 'ADMIN_PASSWORD: ""' in overlay
    assert 'postgres-bootstrap.env' not in overlay
