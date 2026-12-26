"""Native-first generation contracts without a live provider or primary DB."""

from pathlib import Path

import pytest

from scripts.devcontainer import provision_native_startup as native


def test_new_payloads_use_only_restricted_role_and_new_keys(tmp_path, monkeypatch):
    source = tmp_path / 'postgres-runtime.input'
    source.write_text('KAORI_RUNTIME_PASSWORD=' + 'p' * 36 + '\n', encoding='utf-8')
    source.chmod(0o600)
    monkeypatch.setattr(native, 'DB_ROOT', source)
    redis = tmp_path / 'redis-auth.input'
    redis.write_text('REDIS_PASSWORD=' + 'r' * 36 + '\n', encoding='utf-8')
    redis.chmod(0o600)
    monkeypatch.setattr(native, 'REDIS_ROOT', redis)
    monkeypatch.setenv('SECRET_KEY', 'old-env-key-must-not-be-used')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://wrong:wrong@other/other')
    first = native._fresh_payloads()
    second = native._fresh_payloads()
    assert set(first) == {
        'flask-signing',
        'integration-keyring',
        'resolver-signing',
        'postgresql-runtime',
        'redis-clients',
    }
    for path, qualify, payload in first.values():
        assert path.startswith('kaori-config/data/')
        qualify(payload)
    for scope in ('flask-signing', 'integration-keyring', 'resolver-signing'):
        assert first[scope][2] != second[scope][2]
    assert first['integration-keyring'][2]['previous'] == []
    assert first['postgresql-runtime'][2]['DATABASE_URL'].endswith('@db:5432/kaori')
    assert first['redis-clients'][2]['CELERY_BROKER_URL'] == 'redis://:' + 'r' * 36 + '@redis:6379/1'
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
    normal_runtime = overlay.split('  workspace:', 1)[1].split('  db-first-run:', 1)[0]
    assert 'postgres-bootstrap.env' not in normal_runtime
    assert 'postgres-migrate.env' not in normal_runtime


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
    private_db = tmp_path / 'postgres-credentials'
    private_db.mkdir(mode=0o700)
    for name, path in {
        'ROOT': workspace,
        'PG_DATA': pgdata,
        'APP_ENV': workspace / '.env',
        'NATIVE_DB_DIR': private_db,
        'SECRET_DIR': directory,
        'ADMIN_ENV': directory / 'postgres-bootstrap.env',
        'MIGRATOR_ENV': directory / 'postgres-migrate.env',
        'HOST_OVERRIDES': directory / 'compose.host-overrides.yml',
        'RUNTIME_OVERRIDES': directory / 'compose.runtime-overrides.yml',
    }.items():
        monkeypatch.setattr(initializer, name, path)
    monkeypatch.setenv('KAORI_DEV_DOCKER_INIT', '1')
    monkeypatch.setenv('KAORI_DEV_FRESH_NATIVE', '1')
    initializer.main()
    values = initializer.env_values((workspace / '.env').read_text())
    assert values['KAORI_DEV_RUNTIME_MODE'] == 'openbao'
    assert all(
        values[f'{scope}_OPENBAO_VERSION'] == '1' for scope in ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE', 'REDIS')
    )
    assert (
        not {'SECRET_KEY', 'INTEGRATION_CREDENTIAL_KEY', 'DATABASE_URL', 'RESOLVER_TOKEN_SIGNING_KEY', 'ADMIN_PASSWORD'}
        & values.keys()
    )
    for name in ('postgres-bootstrap.env', 'postgres-migrate.env'):
        assert not (directory / name).exists()
        assert (private_db / name).is_file()
        assert (private_db / name).stat().st_mode & 0o777 == 0o600
    assert not (directory / 'application-env-before-three-role.bak').exists()
    with pytest.raises(SystemExit):
        initializer.main()


def test_root_example_has_no_application_secret_assignment_placeholders():
    import re

    template = (Path(__file__).resolve().parents[2] / '.env.example').read_text()
    keys = {
        'SECRET_KEY',
        'INTEGRATION_CREDENTIAL_KEY',
        'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
        'RESOLVER_TOKEN_SIGNING_KEY',
        'DATABASE_URL',
        'ADMIN_PASSWORD',
        'REPORT_S3_ACCESS_KEY_ID',
        'REPORT_S3_SECRET_ACCESS_KEY',
        'ARCHIVE_S3_ACCESS_KEY_ID',
        'ARCHIVE_S3_SECRET_ACCESS_KEY',
        'KAORI_LDAP_BIND_PASSWORD',
        'KAORI_GOOGLE_CLIENT_SECRET',
        'KAORI_GITHUB_CLIENT_SECRET',
    }
    assert not keys.intersection(re.findall(r'^\s*#?\s*([A-Z][A-Z0-9_]*)\s*=', template, re.M))


@pytest.mark.parametrize(
    'references',
    [
        [],
        ['FLASK_OPENBAO_VERSION=1'] * 4,
        [
            'FLASK_OPENBAO_VERSION=01',
            'INTEGRATION_OPENBAO_VERSION=2',
            'RESOLVER_OPENBAO_VERSION=3',
            'DATABASE_OPENBAO_VERSION=4',
        ],
        [
            'FLASK_OPENBAO_VERSION=1',
            'INTEGRATION_OPENBAO_VERSION=2',
            'RESOLVER_OPENBAO_VERSION=3',
            'DATABASE_OPENBAO_VERSION=2147483648',
        ],
    ],
)
def test_recovery_version_references_fail_closed(references):
    with pytest.raises((RuntimeError, ValueError)):
        native._recovery_versions(references)


def test_recovery_version_references_preserve_exact_scopes():
    assert native._recovery_versions(
        [
            'FLASK_OPENBAO_VERSION=2',
            'INTEGRATION_OPENBAO_VERSION=3',
            'RESOLVER_OPENBAO_VERSION=4',
            'DATABASE_OPENBAO_VERSION=5',
            'REDIS_OPENBAO_VERSION=6',
        ]
    ) == {
        'flask-signing': 2,
        'integration-keyring': 3,
        'resolver-signing': 4,
        'postgresql-runtime': 5,
        'redis-clients': 6,
    }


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


@pytest.mark.parametrize(
    'url',
    [
        'postgresql://kaori_runtime:' + 'p' * 36 + '@external:5432/kaori',
        'postgresql://kaori_runtime:' + 'p' * 36 + '@db:5433/kaori',
        'postgresql://kaori_runtime:' + 'p' * 36 + '@db:5432/other',
        'postgresql://kaori_runtime:short@db:5432/kaori',
    ],
)
def test_reconciliation_denies_nonlocal_or_unqualified_database_material(url):
    with pytest.raises(RuntimeError):
        native._local_recovery_password({'schema': native.DATABASE_SCHEMA, 'DATABASE_URL': url})


def test_reconciliation_uses_only_original_local_runtime_password():
    password = 'p' * 36
    assert (
        native._local_recovery_password(
            {
                'schema': native.DATABASE_SCHEMA,
                'DATABASE_URL': f'postgresql://kaori_runtime:{password}@db:5432/kaori',
            }
        )
        == password
    )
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


def test_external_publication_scope_reuses_native_payloads_and_rejects_drift(tmp_path, monkeypatch):
    from app.security.runtime_connection_material import external_database_identity, external_database_payload
    from scripts import server_database_boundary as boundary

    cluster = '11111111-1111-4111-8111-111111111111'
    target = 'kaori-app-external-test'
    system_id = '7450000000000000001'
    runtime = 'postgresql://app_login:runtime-test@db.invalid/appdb?sslmode=verify-full&sslrootcert=/ca.pem'
    migration = runtime.replace('app_login:runtime-test', 'ddl_login:migrate-test')
    storage = runtime.replace('app_login:runtime-test', 'bao_login:storage-test').replace('/appdb?', '/baodb?')
    identities = tuple(
        external_database_identity(boundary.external_connection(url)) for url in (runtime, migration, storage)
    )
    authority = {
        'target': target,
        'openbao_cluster_id': cluster,
        'system_identifier': system_id,
        'identities': identities,
    }
    payload = external_database_payload(runtime, expected_system_id=system_id)
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', target)
    monkeypatch.setattr(native, 'DB_ROOT', tmp_path / 'bundled-not-mounted')
    redis = tmp_path / 'redis-auth.input'
    redis.write_text('REDIS_PASSWORD=' + 'r' * 36 + '\n', encoding='utf-8')
    redis.chmod(0o600)
    monkeypatch.setattr(native, 'REDIS_ROOT', redis)
    from unittest.mock import Mock

    preflight = Mock(return_value=payload)
    monkeypatch.setattr(boundary, 'external_preflight_inputs', preflight)
    scope = native._external_publication_scope(cluster, authority)
    preflight.assert_called_once_with(
        publication_system_id=system_id,
        publication_identities=identities,
        publication_target=target,
        redis_password='r' * 36,
    )
    payloads = native._fresh_payloads(server=True, external_database=scope)
    assert len(payloads) == 5
    path, qualify, db = payloads['postgresql-runtime']
    assert path == native.DATABASE_DATA_PATH and db == payload
    qualify(db)
    assert 'migrate-test' not in str(payloads) and 'storage-test' not in str(payloads)
    with pytest.raises(RuntimeError):
        qualify({**db, 'DATABASE_URL': db['DATABASE_URL'].replace('runtime-test', 'other-test')})
    with pytest.raises(RuntimeError):
        native._external_publication_scope(cluster, {**authority, 'target': 'kaori-app-other'})
    with pytest.raises(RuntimeError):
        native._external_publication_scope(cluster, {**authority, 'openbao_cluster_id': 'wrong'})
    redis.write_text('REDIS_PASSWORD=' + 's' * 36 + '\n', encoding='utf-8')
    with pytest.raises(RuntimeError):
        qualify(db)
    redis.write_text('REDIS_PASSWORD=' + 'r' * 36 + '\n', encoding='utf-8')
    native.DB_ROOT.write_text('unexpected bundled input', encoding='utf-8')
    with pytest.raises(RuntimeError):
        native._external_publication_scope(cluster, authority)
    assert preflight.call_count == 1


def test_local_operator_can_only_read_kubespray_issuer_metadata():
    path = 'kaori-x300-issuer/keys/kubespray-issuer'
    local = native._checkpoint_proxy_policy(server=False)
    server = native._checkpoint_proxy_policy(server=True)
    legacy_local = native._checkpoint_proxy_policy(server=False, include_issuer=False)

    assert local == legacy_local.rstrip() + '\n\npath "' + path + '" {\n  capabilities = ["read"]\n}\n'
    assert path not in server
    assert 'kaori-x300-issuer/sign/' not in local
    assert 'kaori-x300-issuer/keys/*' not in local


@pytest.mark.parametrize('case', ['legacy', 'current', 'unexpected', 'insufficient'])
def test_local_issuer_policy_change_requires_native_admin_and_exact_previous_policy(monkeypatch, case):
    from unittest.mock import Mock

    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint

    monkeypatch.setenv('APP_ENV', 'development')
    transport = Mock(endpoint=native.bootstrap.ENDPOINT)
    monkeypatch.setattr(native, '_require_current_cluster', Mock())
    create = Mock()
    monkeypatch.setattr(native, '_provision_local_issuer', create)
    old = native._checkpoint_proxy_policy(server=False, include_issuer=False)
    expected = native._checkpoint_proxy_policy(server=False)
    policies = {
        'legacy': old,
        'current': expected,
        'unexpected': 'path "unexpected" { capabilities = ["read"] }',
        'insufficient': old,
    }
    policy = {'policy': policies[case]}
    path = '/v1/sys/policies/acl/' + native_checkpoint.POLICY

    def read(_transport, _root, target):
        if target == '/v1/auth/token/lookup-self':
            return {'policies': ['root'] if case != 'insufficient' else [native_checkpoint.POLICY]}
        if target == path:
            return policy.copy()
        return {'token_policies': [native_checkpoint.POLICY]}

    def write(_transport, _root, target, body):
        assert target == path
        policy.update(body)

    monkeypatch.setattr(native.bootstrap, '_data', read)
    monkeypatch.setattr(native.bootstrap, '_read_metadata', Mock(return_value={}))
    update = Mock(side_effect=write)
    monkeypatch.setattr(native.bootstrap, '_write', update)
    target = 'a1cbae17-8ed1-8b74-00a7-5814b41a62db'
    if case in ('unexpected', 'insufficient'):
        with pytest.raises(RuntimeError):
            native.reconcile_local_issuer_read(transport, 'fixture', target)
        create.assert_not_called()
        update.assert_not_called()
    else:
        native.reconcile_local_issuer_read(transport, 'fixture', target)
        assert policy == {'policy': expected}
        assert update.call_count == (1 if case == 'legacy' else 0)
        create.assert_called_once_with(transport, 'fixture', target)
