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
    assert 'REPORT_STORAGE_BACKEND:' not in overlay
    assert 'ARCHIVE_STORAGE_BACKEND:' not in overlay
    assert 'REPORT_LOCAL_STORAGE_DIR:' not in overlay
    assert 'ARCHIVE_LOCAL_STORAGE_DIR:' not in overlay
    assert 'KAORI_IDP_1_' not in overlay
    assert 'REPORT_OPENBAO_PROVIDER_ID' not in overlay
    assert 'ARCHIVE_OPENBAO_PROVIDER_ID' not in overlay
    assert 'DATABASE_URL_SOURCE: protected-file' in overlay
    assert 'ADMIN_PASSWORD: ""' in overlay
    normal_runtime = overlay.split('  native-startup-provision:', 1)[0]
    assert 'postgres-bootstrap.env' not in normal_runtime


def test_initializer_native_virgin_does_not_write_app_credentials(tmp_path, monkeypatch):
    import importlib.util
    import shutil

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location('native_initializer', root / '.devcontainer/prepare-postgres-env.py')
    assert spec and spec.loader
    initializer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(initializer)
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    shutil.copyfile(root / '.env.example', workspace / '.env.example')
    pgdata = tmp_path / 'pgdata'
    pgdata.mkdir()
    directory = workspace / 'secrets/devcontainer'
    for name, path in {
        'ROOT': workspace, 'PG_DATA': pgdata, 'APP_ENV': workspace / '.env',
        'SECRET_DIR': directory, 'ADMIN_ENV': directory / 'postgres-bootstrap.env',
        'MIGRATOR_ENV': directory / 'postgres-migrate.env',
        'BACKUP_ENV': directory / 'application-env-before-three-role.bak',
        'HOST_OVERRIDES': directory / 'compose.host-overrides.yml',
        'RUNTIME_OVERRIDES': directory / 'compose.runtime-overrides.yml',
    }.items():
        monkeypatch.setattr(initializer, name, path)
    monkeypatch.setenv('KAORI_DEV_DOCKER_INIT', '1')
    monkeypatch.setenv('KAORI_DEV_FRESH_NATIVE', '1')
    initializer.main()
    values = initializer.env_values((workspace / '.env').read_text())
    assert values['KAORI_DEV_RUNTIME_MODE'] == 'openbao'
    assert all(values[f'{scope}_OPENBAO_VERSION'] == '1' for scope in ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE'))
    assert not {'SECRET_KEY', 'INTEGRATION_CREDENTIAL_KEY', 'DATABASE_URL', 'RESOLVER_TOKEN_SIGNING_KEY', 'ADMIN_PASSWORD'} & values.keys()
    assert (directory / 'postgres-bootstrap.env').is_file()
    assert (directory / 'postgres-migrate.env').is_file()
    assert not (directory / 'application-env-before-three-role.bak').exists()
    with pytest.raises(SystemExit):
        initializer.main()


def test_root_example_has_no_application_secret_assignment_placeholders():
    import re

    template = (Path(__file__).resolve().parents[2] / '.env.example').read_text()
    keys = {
        'SECRET_KEY', 'INTEGRATION_CREDENTIAL_KEY', 'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
        'RESOLVER_TOKEN_SIGNING_KEY', 'DATABASE_URL', 'ADMIN_PASSWORD',
        'REPORT_S3_ACCESS_KEY_ID', 'REPORT_S3_SECRET_ACCESS_KEY',
        'ARCHIVE_S3_ACCESS_KEY_ID', 'ARCHIVE_S3_SECRET_ACCESS_KEY',
        'KAORI_LDAP_BIND_PASSWORD', 'KAORI_GOOGLE_CLIENT_SECRET', 'KAORI_GITHUB_CLIENT_SECRET',
    }
    assert not keys.intersection(re.findall(r'^\s*#?\s*([A-Z][A-Z0-9_]*)\s*=', template, re.M))


@pytest.mark.parametrize('references', [
    [], ['FLASK_OPENBAO_VERSION=1'] * 4,
    ['FLASK_OPENBAO_VERSION=01', 'INTEGRATION_OPENBAO_VERSION=2',
     'RESOLVER_OPENBAO_VERSION=3', 'DATABASE_OPENBAO_VERSION=4'],
    ['FLASK_OPENBAO_VERSION=1', 'INTEGRATION_OPENBAO_VERSION=2',
     'RESOLVER_OPENBAO_VERSION=3', 'DATABASE_OPENBAO_VERSION=2147483648'],
])
def test_recovery_version_references_fail_closed(references):
    with pytest.raises((RuntimeError, ValueError)):
        native._recovery_versions(references)


def test_recovery_version_references_preserve_exact_scopes():
    assert native._recovery_versions([
        'FLASK_OPENBAO_VERSION=2', 'INTEGRATION_OPENBAO_VERSION=3',
        'RESOLVER_OPENBAO_VERSION=4', 'DATABASE_OPENBAO_VERSION=5',
    ]) == {'flask-signing': 2, 'integration-keyring': 3, 'resolver-signing': 4, 'postgresql-runtime': 5}


def test_recovery_material_does_not_republish_or_mount_bootstrap_input():
    root = Path(__file__).resolve().parents[2]
    source = (root / 'scripts/devcontainer/provision_native_startup.py').read_text()
    recovery = source.split('def recover(', 1)[1].split('def main(', 1)[0]
    assert 'read_exact_material' in recovery
    assert 'runtime_token' in recovery
    assert '_policy(path, write=False)' in recovery
    assert 'revoke-accessor' in recovery
    assert '_fresh_payloads' not in recovery
    assert '_create_exact_policy' not in recovery
    assert "'cas'" not in recovery
    overlay = (root / '.devcontainer/compose.fresh-native.yml').read_text()
    service = overlay.split('  native-startup-recover:', 1)[1]
    assert 'postgres-runtime.input' not in service
    assert 'create_host_path: false' in service


@pytest.mark.parametrize('url', [
    'postgresql://kaori_runtime:' + 'p' * 36 + '@external:5432/kaori',
    'postgresql://kaori_runtime:' + 'p' * 36 + '@db:5433/kaori',
    'postgresql://kaori_runtime:' + 'p' * 36 + '@db:5432/other',
    'postgresql://kaori_runtime:short@db:5432/kaori',
])
def test_reconciliation_denies_nonlocal_or_unqualified_database_material(url):
    with pytest.raises(RuntimeError):
        native._local_recovery_password({'schema': native.DATABASE_SCHEMA, 'DATABASE_URL': url})


def test_reconciliation_uses_only_original_local_runtime_password():
    password = 'p' * 36
    assert native._local_recovery_password({
        'schema': native.DATABASE_SCHEMA,
        'DATABASE_URL': f'postgresql://kaori_runtime:{password}@db:5432/kaori',
    }) == password
    root = Path(__file__).resolve().parents[2]
    overlay = (root / '.devcontainer/compose.fresh-native.yml').read_text()
    recovery = overlay.split('  native-runtime-reconcile:', 1)[1]
    assert 'postgres-bootstrap.env' in recovery
    assert 'postgres-migrate.env' not in recovery
    assert '/postgresql-runtime.json' in recovery
    assert 'read_only: true' in recovery


def test_checkpoint_workload_compare_has_no_root_issuance():
    root = Path(__file__).resolve().parents[2]
    source = (root / 'scripts/devcontainer/provision_native_startup.py').read_text()
    compare = source.split('def compare_native(', 1)[1].split('def _local_recovery_password(', 1)[0]
    assert 'acquire_checkpoint_token' in compare
    assert 'read_exact_material' in compare
    assert 'read_protected_material' in compare
    assert 'auth/token/create' not in compare
    assert 'getpass' not in compare
    assert 'bootstrap._write' not in compare
