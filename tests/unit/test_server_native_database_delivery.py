"""Native DB role-job delivery does not replace privileged role admission."""

import json
from unittest.mock import MagicMock

import psycopg2
import pytest

from scripts import server_database_boundary as boundary
from scripts.server_database_boundary import (
    ensure_same_target,
    external_connection,
    external_profile,
    runtime_database_url,
)


def test_native_role_job_uses_exact_protected_runtime_url(tmp_path, monkeypatch):
    url = 'postgresql://kaori_runtime:synthetic@postgres:5432/kaori'
    path = tmp_path / 'db.json'
    path.write_text(
        json.dumps(
            {
                'version': 1,
                'material': {
                    'schema': 'kaori.secrets.kv2.postgresql_runtime_connection.v1',
                    'DATABASE_URL': url,
                },
            }
        )
    )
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


def _external_url(role, database, password, *, host='db.example.invalid', query=None):
    if query is None:
        query = 'sslmode=verify-full&sslrootcert=/run/kaori/trust/db-ca.pem'
    return f'postgresql://{role}:{password}@{host}:5432/{database}?{query}'


def test_external_profile_supports_dba_names_and_independent_credentials():
    runtime, migrator, storage = external_profile(
        _external_url('app_login', 'appdb', 'runtime-test'),
        _external_url('ddl_login', 'appdb', 'migrate-test'),
        _external_url('bao_login', 'baodb', 'storage-test'),
    )
    assert [value['user'] for value in (runtime, migrator, storage)] == ['app_login', 'ddl_login', 'bao_login']
    assert [value['dbname'] for value in (runtime, migrator, storage)] == ['appdb', 'appdb', 'baodb']
    assert all(value['sslmode'] == 'verify-full' for value in (runtime, migrator, storage))


@pytest.mark.parametrize(
    'query',
    [
        'sslmode=require&sslrootcert=/ca.pem',
        'sslmode=verify-ca&sslrootcert=/ca.pem',
        'sslmode=verify-full&sslrootcert=ca.pem',
        'sslmode=verify-full&sslrootcert=/ca.pem&sslmode=disable',
        'sslmode=verify-full&sslrootcert=/ca.pem&hostaddr=192.0.2.1',
        'sslmode=verify-full&sslrootcert=/ca.pem&options=-c%20role%3Dpostgres',
        'sslmode=verify-full',
    ],
)
def test_external_connection_rejects_unsafe_tls_or_overrides(query):
    with pytest.raises(RuntimeError, match='connection profile is unqualified') as exc:
        external_connection(_external_url('app_login', 'appdb', 'private-test-value', query=query))
    assert 'private-test-value' not in str(exc.value)


@pytest.mark.parametrize('scenario', ['endpoint', 'app-database', 'storage-database', 'login', 'password'])
def test_external_profile_rejects_overlapping_or_mismatched_authority(scenario):
    runtime = _external_url('app_login', 'appdb', 'runtime-test')
    migrator = _external_url('ddl_login', 'appdb', 'migrate-test')
    storage = _external_url('bao_login', 'baodb', 'storage-test')
    if scenario == 'endpoint':
        storage = _external_url('bao_login', 'baodb', 'storage-test', host='other.example.invalid')
    elif scenario == 'app-database':
        migrator = _external_url('ddl_login', 'otherdb', 'migrate-test')
    elif scenario == 'storage-database':
        storage = _external_url('bao_login', 'appdb', 'storage-test')
    elif scenario == 'login':
        storage = _external_url('app_login', 'baodb', 'storage-test')
    elif scenario == 'password':
        storage = _external_url('bao_login', 'baodb', 'runtime-test')
    with pytest.raises(RuntimeError, match='separation is unqualified'):
        external_profile(runtime, migrator, storage)


def _external_inputs():
    return (
        _external_url('app_login', 'appdb', 'runtime-test'),
        _external_url('ddl_login', 'appdb', 'migrate-test'),
        _external_url('bao_login', 'baodb', 'storage-test'),
    )


_SYSTEM_ID = '7450000000000000001'


_STORAGE_ROWS = [
    (True,),
    (['parent_path:text:true:C', 'path:text:true:C', 'key:text:true:C', 'value:bytea:false:-'],),
    (True,),
    (True,),
    ('160000',),
    (True,),
    (True,),
]


def _mock_external_sessions(monkeypatch, *, initialized=False):
    for key in list(boundary.os.environ):
        if key.startswith('PG'):
            monkeypatch.delenv(key, raising=False)
    connections = []
    for user, database, extra in (
        ('app_login', 'appdb', []),
        ('ddl_login', 'appdb', [(True,), (False,)]),
        ('bao_login', 'baodb', [*_STORAGE_ROWS[:-1], (not initialized,), *([(True,)] if initialized else [])]),
    ):
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [
            (user, user, database, True, False),
            (False,),
            (True,),
            (False,),
            (True, True, False, True),
            (True,),
            (_SYSTEM_ID,),
            *extra,
        ]
        connections.append(conn)
    connect = MagicMock(side_effect=connections)
    monkeypatch.setattr(boundary.psycopg2, 'connect', connect)
    return connect, connections


def test_external_preflight_uses_read_only_sessions_and_explicit_tls(monkeypatch, capsys):
    connect, connections = _mock_external_sessions(monkeypatch)
    payload = boundary.external_fresh_preflight(*_external_inputs(), expected_system_id=_SYSTEM_ID)
    assert connect.call_count == 3
    for call, conn in zip(connect.call_args_list, connections, strict=True):
        assert call.kwargs['sslmode'] == 'verify-full'
        assert call.kwargs['gssencmode'] == 'disable'
        assert call.kwargs['connect_timeout'] == 5
        assert call.kwargs['ssl_min_protocol_version'] == 'TLSv1.2'
        assert call.kwargs['sslrootcert'] == '/run/kaori/trust/db-ca.pem'
        assert '-c search_path=pg_catalog' in call.kwargs['options']
        conn.set_session.assert_called_once_with(readonly=True)
        conn.commit.assert_not_called()
        conn.close.assert_called_once()
        cursor = conn.cursor.return_value.__enter__.return_value
        assert all(call.args[0].strip().startswith('SELECT') for call in cursor.execute.call_args_list)
    output = capsys.readouterr().out
    assert output == ''
    assert payload['system_identifier'] == _SYSTEM_ID
    assert 'runtime-test' in payload['DATABASE_URL']
    assert 'migrate-test' not in str(payload) and 'storage-test' not in str(payload)
    assert 'gssencmode=disable&ssl_min_protocol_version=TLSv1.2' in payload['DATABASE_URL']


@pytest.mark.parametrize(
    'index,result',
    [
        (0, ('wrong-role', 'app_login', 'appdb', True, False)),
        (0, ('app_login', 'app_login', 'appdb', True, True)),
        (2, (False,)),
        (3, (True,)),
        (4, (True, True, True, True)),
        (5, (False,)),
    ],
)
def test_external_preflight_rejects_unqualified_session(monkeypatch, index, result):
    connect, connections = _mock_external_sessions(monkeypatch)
    cursor = connections[0].cursor.return_value.__enter__.return_value
    rows = [
        ('app_login', 'app_login', 'appdb', True, False),
        (False,),
        (True,),
        (False,),
        (True, True, False, True),
        (True,),
    ]
    rows[index] = result
    cursor.fetchone.side_effect = rows
    with pytest.raises(RuntimeError):
        boundary.external_fresh_preflight(*_external_inputs(), expected_system_id=_SYSTEM_ID)
    assert connect.call_count == 1
    connections[0].commit.assert_not_called()
    connections[0].close.assert_called_once()


def test_external_preflight_redacts_connection_error(monkeypatch, capsys):
    for key in list(boundary.os.environ):
        if key.startswith('PG'):
            monkeypatch.delenv(key, raising=False)
    connect = MagicMock(side_effect=psycopg2.OperationalError('private-test-value'))
    monkeypatch.setattr(boundary.psycopg2, 'connect', connect)
    with pytest.raises(RuntimeError, match='connection or SQL admission failed') as exc:
        boundary.external_fresh_preflight(*_external_inputs(), expected_system_id=_SYSTEM_ID)
    assert 'private-test-value' not in str(exc.value)
    assert 'private-test-value' not in capsys.readouterr().out


@pytest.mark.parametrize('key', ['PGOPTIONS', 'PGHOSTADDR', 'PGSSLNEGOTIATION', 'PGSERVICE', 'PGPASSWORD'])
def test_external_preflight_rejects_ambient_libpq_override(monkeypatch, key):
    connect = MagicMock()
    monkeypatch.setattr(boundary.psycopg2, 'connect', connect)
    monkeypatch.setenv(key, 'synthetic-ambient-override')
    with pytest.raises(RuntimeError, match='ambient libpq overrides'):
        boundary.external_fresh_preflight(*_external_inputs(), expected_system_id=_SYSTEM_ID)
    connect.assert_not_called()


@pytest.mark.parametrize(
    'index,result,reason',
    [
        (0, (False,), 'ownership or persistent table'),
        (1, (['unexpected'],), 'column contract'),
        (2, (False,), 'primary key or parent-path index'),
        (3, (False,), 'unexpected triggers'),
        (5, (False,), 'effective ACL'),
        (6, (False,), 'not empty'),
    ],
)
def test_external_storage_guard_rejects_schema_or_acl_drift(index, result, reason):
    cursor = MagicMock()
    rows = list(_STORAGE_ROWS)
    rows[index] = result
    cursor.fetchone.side_effect = rows
    with pytest.raises(RuntimeError, match=reason):
        boundary.external_storage_guard(cursor, 'app_login', 'ddl_login')


@pytest.mark.parametrize('version,maintain', [('160000', False), ('170000', True)])
def test_external_storage_guard_version_aware_acl_and_no_value_reads(version, maintain):
    cursor = MagicMock()
    rows = list(_STORAGE_ROWS)
    rows[4] = (version,)
    cursor.fetchone.side_effect = rows
    boundary.external_storage_guard(cursor, 'app_login', 'ddl_login')
    acl_call = cursor.execute.call_args_list[5]
    assert ('MAINTAIN' in acl_call.args[1][0]) is maintain
    assert acl_call.args[1][1] == ['app_login', 'ddl_login']
    assert acl_call.args[1][3] == ['app_login', 'ddl_login']
    assert cursor.execute.call_args.args == ('SELECT NOT EXISTS (SELECT 1 FROM public.openbao_kv_store)',)


@pytest.mark.parametrize('value', ['', '0', '01', '-1', '1\n', '18446744073709551616', '١', None])
def test_external_system_identifier_rejects_invalid_authority(value):
    with pytest.raises(RuntimeError, match='system identifier is unqualified'):
        boundary.external_system_identifier(value)


@pytest.mark.parametrize('connection_index', [0, 1, 2])
def test_external_preflight_rejects_wrong_actual_cluster(monkeypatch, connection_index):
    connect, connections = _mock_external_sessions(monkeypatch)
    conn = connections[connection_index]
    cursor = conn.cursor.return_value.__enter__.return_value
    user, database = [('app_login', 'appdb'), ('ddl_login', 'appdb'), ('bao_login', 'baodb')][connection_index]
    cursor.fetchone.side_effect = [
        (user, user, database, True, False),
        (False,),
        (True,),
        (False,),
        (True, True, False, True),
        (True,),
        ('7450000000000000002',),
    ]
    with pytest.raises(RuntimeError, match='cluster identity differs') as exc:
        boundary.external_fresh_preflight(*_external_inputs(), expected_system_id=_SYSTEM_ID)
    assert _SYSTEM_ID not in str(exc.value)
    assert connect.call_count == connection_index + 1
    conn.commit.assert_not_called()


def test_external_preflight_rejects_missing_cluster_observation_privilege(monkeypatch):
    connect, connections = _mock_external_sessions(monkeypatch)
    cursor = connections[0].cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [
        ('app_login', 'app_login', 'appdb', True, False),
        (False,),
        (True,),
        (False,),
        (True, True, False, True),
        (True,),
        psycopg2.errors.InsufficientPrivilege('sensitive database diagnostic'),
    ]
    with pytest.raises(RuntimeError, match='connection or SQL admission failed') as exc:
        boundary.external_fresh_preflight(*_external_inputs(), expected_system_id=_SYSTEM_ID)
    assert 'sensitive database diagnostic' not in str(exc.value)
    assert connect.call_count == 1


@pytest.mark.parametrize(
    'scenario', ['valid', 'other-db', 'other-host', 'runtime-login', 'shared-password', 'wrong-ca']
)
def test_external_migration_profile_keeps_independent_target_and_role(scenario):
    from app.security.runtime_connection_material import external_database_identity, external_database_payload

    runtime, migration, _ = _external_inputs()
    expected_runtime = external_database_identity(external_connection(runtime))
    expected_migrator = external_database_identity(external_connection(migration))
    payload = external_database_payload(runtime, expected_system_id=_SYSTEM_ID)
    if scenario == 'other-db':
        migration = migration.replace('/appdb?', '/otherdb?')
    elif scenario == 'other-host':
        migration = migration.replace('db.example.invalid', 'other.example.invalid')
    elif scenario == 'runtime-login':
        migration = migration.replace('ddl_login:', 'app_login:')
    elif scenario == 'shared-password':
        migration = migration.replace('migrate-test', 'runtime-test')
    elif scenario == 'wrong-ca':
        migration = migration.replace('db-ca.pem', 'other-ca.pem')
    if scenario == 'valid':
        result = boundary.external_migration_profile(
            payload,
            migration,
            expected_system_id=_SYSTEM_ID,
            expected_runtime_identity=expected_runtime,
            expected_migrator_identity=expected_migrator,
        )
        assert result['user'] == 'ddl_login'
        return
    with pytest.raises(RuntimeError, match='migration authority is unqualified'):
        boundary.external_migration_profile(
            payload,
            migration,
            expected_system_id=_SYSTEM_ID,
            expected_runtime_identity=expected_runtime,
            expected_migrator_identity=expected_migrator,
        )


def test_external_preflight_denies_migrator_object_ownership_drift(monkeypatch):
    connect, connections = _mock_external_sessions(monkeypatch)
    cursor = connections[1].cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [
        ('ddl_login', 'ddl_login', 'appdb', True, False),
        (False,),
        (True,),
        (False,),
        (True, True, False, True),
        (True,),
        (_SYSTEM_ID,),
        (False,),
    ]
    with pytest.raises(RuntimeError, match='migration object ownership'):
        boundary.external_fresh_preflight(*_external_inputs(), expected_system_id=_SYSTEM_ID)
    assert connect.call_count == 2
    connections[1].commit.assert_not_called()


def test_external_publication_requires_initialized_storage_and_pinned_identities(monkeypatch):
    from app.security.runtime_connection_material import external_database_identity

    inputs = _external_inputs()
    identities = tuple(external_database_identity(external_connection(url)) for url in inputs)
    connect, _ = _mock_external_sessions(monkeypatch, initialized=True)
    payload = boundary.external_fresh_preflight(
        *inputs,
        expected_system_id=_SYSTEM_ID,
        publication_identities=identities,
        publication_target='kaori-app-external-test',
    )
    assert payload['system_identifier'] == _SYSTEM_ID
    assert connect.call_count == 3

    connect, _ = _mock_external_sessions(monkeypatch)
    with pytest.raises(RuntimeError, match='empty after provider initialization'):
        boundary.external_fresh_preflight(
            *inputs,
            expected_system_id=_SYSTEM_ID,
            publication_identities=identities,
            publication_target='kaori-app-external-test',
        )
    assert connect.call_count == 3

    connect, _ = _mock_external_sessions(monkeypatch, initialized=True)
    with pytest.raises(RuntimeError, match='publication target differs'):
        boundary.external_fresh_preflight(
            *inputs,
            expected_system_id=_SYSTEM_ID,
            publication_identities=identities[::-1],
            publication_target='kaori-app-external-test',
        )
    connect.assert_not_called()


@pytest.mark.parametrize('role_index', [0, 1, 2])
def test_external_publication_refuses_shared_redis_credential(tmp_path, monkeypatch, role_index):
    from app.security.runtime_connection_material import external_database_identity

    urls = _external_inputs()
    paths = tuple(tmp_path / f'input-{index}' for index in range(3))
    system = tmp_path / 'system-id'
    for path, value in zip(paths, urls, strict=True):
        path.write_text(value + '\n', encoding='utf-8')
        path.chmod(0o600)
    system.write_text(_SYSTEM_ID + '\n', encoding='utf-8')
    system.chmod(0o600)
    monkeypatch.setattr(boundary, '_EXTERNAL_INPUTS', paths)
    monkeypatch.setattr(boundary, '_EXTERNAL_SYSTEM_ID', system)
    connections = tuple(external_connection(url) for url in urls)
    identities = tuple(external_database_identity(connection) for connection in connections)
    connect = MagicMock()
    monkeypatch.setattr(boundary.psycopg2, 'connect', connect)
    with pytest.raises(RuntimeError, match='PostgreSQL and Redis credentials must be independent'):
        boundary.external_preflight_inputs(
            publication_system_id=_SYSTEM_ID,
            publication_identities=identities,
            publication_target='kaori-app-external-test',
            redis_password=connections[role_index]['password'],
        )
    connect.assert_not_called()


@pytest.mark.parametrize('observed', [(True,), (False,), None])
def test_external_provider_activity_requires_other_qualified_tls_backend(observed):
    cursor = MagicMock()
    cursor.fetchone.return_value = observed
    if observed == (True,):
        boundary.external_provider_activity_guard(cursor, 'kaori-app-external-test')
        assert cursor.execute.call_args.args[1] == ('kaori-app-external-test',)
        assert 'pg_stat_ssl' in cursor.execute.call_args.args[0]
        assert 'a.pid <> pg_backend_pid()' in cursor.execute.call_args.args[0]
    else:
        with pytest.raises(RuntimeError, match='session correlation is unqualified'):
            boundary.external_provider_activity_guard(cursor, 'kaori-app-external-test')


def test_external_preinit_authority_returns_only_nonsecret_identity(monkeypatch, tmp_path):
    from scripts.devcontainer import provision_native_startup as native

    urls = _external_inputs()
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', 'kaori-app-external-test')
    monkeypatch.setattr(native, 'DB_ROOT', tmp_path / 'absent')
    monkeypatch.setattr(native, '_server_redis_password', lambda: 'independent-redis')
    monkeypatch.setattr(boundary, '_external_input_values', lambda: (*urls, _SYSTEM_ID))
    connect, _ = _mock_external_sessions(monkeypatch)
    authority = boundary.external_preinit_authority()
    assert connect.call_count == 3
    assert set(authority) == {'target', 'system_identifier', 'identities'}
    assert authority['system_identifier'] == _SYSTEM_ID
    assert all(
        secret not in str(authority) for secret in ('runtime-test', 'migrate-test', 'storage-test', 'independent-redis')
    )


def test_external_migrator_connection_guards_actual_ddl_connection(monkeypatch):
    from app.security.runtime_connection_material import external_database_identity

    runtime, migration, storage = map(external_connection, _external_inputs())
    connect, connections = _mock_external_sessions(monkeypatch)
    connect.side_effect = None
    connect.return_value = connections[1]
    conn = boundary.external_migrator_connection(
        _external_inputs()[1],
        system_id=_SYSTEM_ID,
        runtime_identity=external_database_identity(runtime),
        migrator_identity=external_database_identity(migration),
        storage_database=storage['dbname'],
    )
    assert conn is connections[1]
    assert connect.call_args.kwargs['sslmode'] == 'verify-full'
    assert connect.call_args.kwargs['gssencmode'] == 'disable'
    cursor = conn.cursor.return_value.__enter__.return_value
    assert cursor.execute.call_args.args == ('SET search_path TO public',)
    conn.commit.assert_called_once()


def test_external_grants_quote_dba_identifiers_and_refuse_inherited_acl(monkeypatch):
    monkeypatch.setattr(boundary, 'release_schema_heads_guard', MagicMock())
    cursor = MagicMock()
    cursor.fetchone.return_value = (False,)
    with pytest.raises(RuntimeError, match='grants rolled back'):
        boundary.external_runtime_grants(cursor, database='db"quoted', runtime_user='role"quoted')
    first = cursor.execute.call_args_list[0].args[0]
    assert boundary.sql.Identifier('db"quoted') in first.seq
    assert boundary.sql.Identifier('role"quoted') in first.seq
    assert cursor.execute.call_args.args[1] == ('role"quoted',) * 6


@pytest.mark.parametrize('result', [(False,), (True,), (None,)])
def test_external_virgin_application_guard_refuses_existing_state_or_clients(result):
    cursor = MagicMock()
    cursor.fetchone.return_value = result
    if result == (False,):
        boundary.external_virgin_application_guard(cursor)
    else:
        with pytest.raises(RuntimeError):
            boundary.external_virgin_application_guard(cursor)


@pytest.mark.parametrize('scenario', ['head-mismatch', 'sequence-acl', 'maintain-acl', 'valid'])
def test_external_grants_require_release_heads_and_effective_acl(monkeypatch, scenario):
    cursor = MagicMock()
    guard = MagicMock(side_effect=RuntimeError('wrong heads') if scenario == 'head-mismatch' else None)
    monkeypatch.setattr(boundary, 'release_schema_heads_guard', guard)
    cursor.fetchone.side_effect = [
        (True,),
        (scenario != 'sequence-acl',),
        ('170000',),
        (scenario != 'maintain-acl',),
    ]
    if scenario == 'valid':
        boundary.external_runtime_grants(cursor, database='appdb', runtime_user='app_login')
    else:
        with pytest.raises(RuntimeError):
            boundary.external_runtime_grants(cursor, database='appdb', runtime_user='app_login')
    guard.assert_called_once_with(cursor)
    if scenario == 'head-mismatch':
        cursor.execute.assert_not_called()


def test_external_migration_runner_uses_guarded_factory_and_grants_in_order():
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    source = (root / 'scripts/server_native_migrate.py').read_text()

    functions = [
        node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == 'external_main'
    ]

    assert len(functions) == 1

    calls = [node for node in ast.walk(functions[0]) if isinstance(node, ast.Call)]

    def exact_call(name):
        matches = [node for node in calls if ast.unparse(node.func) == name]
        assert len(matches) == 1, name
        return matches[0]

    steps = (
        '_read_external_authority',
        'external_virgin_application_guard',
        'upgrade',
        'external_runtime_grants',
        'connection.commit',
        'external_runtime_admission',
    )

    positions = [exact_call(name).lineno for name in steps]

    assert positions == sorted(set(positions))

    authority = exact_call('_read_external_authority')
    assert [ast.unparse(arg) for arg in authority.args] == [
        'cluster_id',
        'source',
    ]

    admission = exact_call('external_runtime_admission')
    assert ast.unparse(admission.args[0]) == 'runtime'

    options = {item.arg: ast.unparse(item.value) for item in admission.keywords}

    assert options['system_id'] == 'system_id'
    assert options['runtime_identity'] == 'runtime_identity'
    assert options['storage_database'] == 'storage_identity[2]'
    assert options['require_admin'] == 'False'

    factory = (root / 'app/__init__.py').read_text()

    assert "'creator': creator" in factory
    assert 'connection = external_migrator_connection(' in factory
    assert 'require_virgin=first_connection' in factory


@pytest.mark.parametrize('virgin', [True, False])
def test_first_external_ddl_connection_rechecks_virgin_database(monkeypatch, virgin):
    from app.security.runtime_connection_material import external_database_identity

    runtime, migration, storage = map(external_connection, _external_inputs())
    connect, connections = _mock_external_sessions(monkeypatch)
    connect.side_effect = None
    connect.return_value = connections[1]
    cursor = connections[1].cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [
        ('ddl_login', 'ddl_login', 'appdb', True, False),
        (False,),
        (True,),
        (False,),
        (True, True, False, True),
        (True,),
        (_SYSTEM_ID,),
        (True,),
        (not virgin,),
    ]
    kwargs = dict(
        system_id=_SYSTEM_ID,
        runtime_identity=external_database_identity(runtime),
        migrator_identity=external_database_identity(migration),
        storage_database=storage['dbname'],
        require_virgin=True,
    )
    if virgin:
        assert boundary.external_migrator_connection(_external_inputs()[1], **kwargs) is connections[1]
    else:
        with pytest.raises(RuntimeError, match='migration connection is unqualified'):
            boundary.external_migrator_connection(_external_inputs()[1], **kwargs)
        connections[1].commit.assert_not_called()
        connections[1].close.assert_called_once()


@pytest.mark.parametrize('scenario', ['valid', 'cluster-drift', 'schema-denied'])
def test_external_first_admin_connection_is_runtime_only(monkeypatch, scenario):
    from app.security.runtime_connection_material import external_database_identity, external_database_payload

    runtime, _, storage = map(external_connection, _external_inputs())
    connect, connections = _mock_external_sessions(monkeypatch)
    connect.side_effect = None
    connect.return_value = connections[0]
    if scenario == 'cluster-drift':
        cursor = connections[0].cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [
            ('app_login', 'app_login', 'appdb', True, False),
            (False,),
            (True,),
            (False,),
            (True, True, False, True),
            (True,),
            ('7450000000000000002',),
        ]
    schema = MagicMock(side_effect=RuntimeError('schema denied') if scenario == 'schema-denied' else None)
    monkeypatch.setattr(boundary, 'runtime_schema_guard', schema)
    raw = external_database_payload(_external_inputs()[0], expected_system_id=_SYSTEM_ID)['DATABASE_URL']
    kwargs = dict(
        system_id=_SYSTEM_ID,
        runtime_identity=external_database_identity(runtime),
        storage_database=storage['dbname'],
        require_admin=False,
    )
    if scenario == 'valid':
        assert boundary.external_runtime_connection(raw, **kwargs) is connections[0]
        schema.assert_called_once_with(connections[0].cursor.return_value.__enter__.return_value, require_admin=False)
        assert connect.call_args.kwargs['user'] == runtime['user']
        connections[0].commit.assert_called_once()
    else:
        with pytest.raises(RuntimeError, match='runtime connection is unqualified'):
            boundary.external_runtime_connection(raw, **kwargs)
        connections[0].close.assert_called_once()
        connections[0].commit.assert_not_called()


def test_external_first_admin_rejects_privileged_env_before_authority(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('DATABASE_URL_SOURCE', 'protected-file')
    monkeypatch.setenv('KAORI_CONFIG_ENV_MODE', 'process')
    monkeypatch.setenv('DATABASE_OPENBAO_VERSION', '1')
    monkeypatch.setenv('KAORI_DB_MIGRATION_URL', 'synthetic')
    with pytest.raises(RuntimeError, match='custody is unqualified'):
        boundary.external_first_admin('cluster', 'source', verify_only=True)


@pytest.mark.parametrize('phase', ['enroll', 'observe', 'register', 'verify', 'invalid'])
def test_external_registration_dispatch_uses_existing_commands_and_admitted_runtime(monkeypatch, phase):
    import app as app_module
    import app.extensions as extensions
    from app.commands import secret_store

    cluster, source = '11111111-1111-4111-8111-111111111111', 'a' * 40
    runtime_identity = ('db.invalid', 5432, 'appdb', 'app_login', '/ca.pem')
    options = dict(system_id=_SYSTEM_ID, runtime_identity=runtime_identity, storage_database='baodb')
    operator = MagicMock(return_value=('protected-runtime', options))
    admission = MagicMock()
    factory = MagicMock()
    monkeypatch.setattr(boundary, '_external_runtime_operator', operator)
    monkeypatch.setattr(boundary, 'external_runtime_admission', admission)
    monkeypatch.setattr(app_module, 'create_app', factory)
    commands = {
        'bootstrap': MagicMock(),
        'observe': MagicMock(),
        'verify': MagicMock(),
    }
    monkeypatch.setattr(secret_store, 'bootstrap_secret_store', commands['bootstrap'])
    monkeypatch.setattr(secret_store, 'verify_secret_store', commands['observe'])
    monkeypatch.setattr(secret_store, 'verify_internal_openbao_registration', commands['verify'])
    # Real Flask context, no DB connection; replace extension cleanup only.
    from flask import Flask

    fixture = Flask(__name__)
    factory.return_value = fixture
    monkeypatch.setattr(extensions, 'db', MagicMock())
    if phase == 'invalid':
        with pytest.raises(RuntimeError):
            boundary.external_registration(cluster, source, phase=phase)
        operator.assert_not_called()
        factory.assert_not_called()
        return
    boundary.external_registration(cluster, source, phase=phase)
    operator.assert_called_once_with(cluster, source)
    admission.assert_called_once_with('protected-runtime', **options, require_admin=True)
    factory.assert_called_once_with(
        'production',
        _external_registration=(
            _SYSTEM_ID,
            runtime_identity,
            'baodb',
        ),
    )
    if phase in ('enroll', 'register'):
        commands['bootstrap'].main.assert_called_once_with(
            args=[
                '--apply',
                '--cluster-id',
                cluster,
                '--installer-stdin',
                '--enroll-native-proxy' if phase == 'enroll' else '--native-proxy',
            ],
            standalone_mode=False,
        )
    elif phase == 'observe':
        commands['observe'].main.assert_called_once_with(
            args=[
                '--registration-proxy-cluster-id',
                cluster,
            ],
            standalone_mode=False,
        )
    else:
        commands['verify'].main.assert_called_once_with(
            args=[
                '--cluster-id',
                cluster,
            ],
            standalone_mode=False,
        )


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'identity-drift',
        'system-drift',
        'cluster-drift',
        'bundled-input',
        'ambient-pg',
        'ambient-secret',
        'redis-reuse',
        'runtime-cluster-drift',
        'runtime-clients',
        'schema-drift',
        'migrator-clients',
        'ownership-drift',
        'head-drift',
        'empty-storage',
        'provider-session-drift',
        'connection-failure',
        'provider-unavailable',
        'provider-final-drift',
    ],
)
def test_external_recovery_database_admission_is_read_only(monkeypatch, tmp_path, capsys, scenario):
    from app.security.runtime_connection_material import external_database_identity
    from scripts.devcontainer import provision_native_startup as native

    for key in list(boundary.os.environ):
        if key.startswith('PG') or key in (
            'DATABASE_URL',
            'KAORI_DB_MIGRATION_URL',
            'POSTGRES_PASSWORD',
            'KAORI_RUNTIME_PASSWORD',
            'KAORI_MIGRATOR_PASSWORD',
            'BAO_PG_CONNECTION_URL',
            'BAO_TOKEN',
            'VAULT_TOKEN',
        ):
            monkeypatch.delenv(key, raising=False)
    cluster = '12345678-1234-4234-9234-123456789abc'
    source = 'a' * 40
    urls = _external_inputs()
    identities = tuple(external_database_identity(external_connection(url)) for url in urls)
    authority = {
        'target': 'kaori-app-recovery',
        'openbao_cluster_id': cluster,
        'system_identifier': _SYSTEM_ID,
        'identities': identities,
    }
    if scenario == 'identity-drift':
        authority['identities'] = identities[::-1]
    if scenario == 'system-drift':
        authority['system_identifier'] = '7450000000000000002'
    if scenario == 'cluster-drift':
        authority['openbao_cluster_id'] = '12345678-1234-4234-9234-123456789abd'
    monkeypatch.setattr(native, '_read_external_authority', MagicMock(return_value=authority))
    monkeypatch.setattr(native, 'DB_ROOT', tmp_path / 'bundled')
    if scenario == 'bundled-input':
        native.DB_ROOT.touch()
    if scenario == 'ambient-pg':
        monkeypatch.setenv('PGHOSTADDR', 'synthetic')
    if scenario == 'ambient-secret':
        monkeypatch.setenv('DATABASE_URL', 'synthetic')
    monkeypatch.setattr(
        native, '_server_redis_password', lambda: 'runtime-test' if scenario == 'redis-reuse' else 'independent-redis'
    )
    monkeypatch.setattr(boundary, '_external_input_values', lambda: (*urls, _SYSTEM_ID))
    health = MagicMock(
        side_effect=(
            RuntimeError('provider unavailable')
            if scenario == 'provider-unavailable'
            else [None, RuntimeError('provider drift')]
            if scenario == 'provider-final-drift'
            else None
        )
    )
    monkeypatch.setattr(boundary, 'external_recovery_provider_health', health)
    connections = [MagicMock() for _ in range(3)]
    cursors = [conn.cursor.return_value.__enter__.return_value for conn in connections]
    connect = MagicMock(
        side_effect=connections
        if scenario != 'connection-failure'
        else psycopg2.OperationalError('private-connection-value')
    )
    monkeypatch.setattr(boundary.psycopg2, 'connect', connect)
    for name, failure in (
        ('external_role_guard', None),
        ('external_cluster_guard', 'runtime-cluster-drift'),
        ('runtime_schema_guard', 'schema-drift'),
        ('external_migration_objects_guard', 'ownership-drift'),
        ('release_schema_heads_guard', 'head-drift'),
        ('external_storage_guard', 'empty-storage'),
        ('external_provider_activity_guard', 'provider-session-drift'),
    ):
        monkeypatch.setattr(
            boundary,
            name,
            MagicMock(
                side_effect=RuntimeError('guard rejected') if scenario == failure else None,
            ),
        )

    def clients(cursor, statement):
        assert 'pg_stat_activity' in statement
        return not (
            (scenario == 'runtime-clients' and cursor is cursors[0])
            or (scenario == 'migrator-clients' and cursor is cursors[1])
        )

    monkeypatch.setattr(boundary, 'scalar', clients)
    if scenario == 'valid':
        boundary.external_recovery_database_admission(cluster, source)
        assert connect.call_count == 3
        assert health.call_count == 2
        assert all(call.args == (cluster,) for call in health.call_args_list)
        boundary.runtime_schema_guard.assert_called_once_with(cursors[0], require_admin=True)
        boundary.external_migration_objects_guard.assert_called_once_with(cursors[1], 'app_login')
        boundary.release_schema_heads_guard.assert_called_once_with(cursors[1])
        boundary.external_storage_guard.assert_called_once_with(cursors[2], 'app_login', 'ddl_login', initialized=True)
        boundary.external_provider_activity_guard.assert_called_once_with(cursors[2], authority['target'])
        assert capsys.readouterr().out == (
            'EXTERNAL_POSTGRES_RECOVERY_DATABASE=PASS; read-only authority and schema checks\n'
        )
    else:
        with pytest.raises(RuntimeError) as exc:
            boundary.external_recovery_database_admission(cluster, source)
        assert 'private-connection-value' not in str(exc.value)
        assert capsys.readouterr().out == ''
        if scenario in (
            'identity-drift',
            'system-drift',
            'cluster-drift',
            'bundled-input',
            'ambient-pg',
            'ambient-secret',
            'redis-reuse',
            'provider-unavailable',
        ):
            connect.assert_not_called()
    for conn in connections:
        conn.commit.assert_not_called()
    if scenario != 'connection-failure':
        for call, conn in zip(connect.call_args_list, connections):
            assert call.kwargs['sslmode'] == 'verify-full'
            assert call.kwargs['gssencmode'] == 'disable'
            conn.set_session.assert_called_once_with(readonly=True)
            conn.close.assert_called_once()


@pytest.mark.parametrize('scenario', ['valid', 'committed', 'no-ca', 'invalid', 'sql-failure', 'ca-drift'])
def test_external_recovery_candidate_admission_before_publication(monkeypatch, tmp_path, scenario):
    import hashlib

    from scripts.devcontainer import provision_native_startup as native

    cluster, source = '12345678-1234-4234-9234-123456789abc', 'a' * 40
    raw = b'{"synthetic":"candidate"}'
    authority_path = tmp_path / 'authority'
    if scenario == 'committed':
        authority_path.mkdir()
    monkeypatch.setattr(native, 'EXTERNAL_AUTHORITY', authority_path)
    ca = MagicMock(
        side_effect=[b'ca', b'other'] if scenario == 'ca-drift' else None,
        return_value=None if scenario == 'no-ca' else b'ca',
    )
    qualify = MagicMock(
        return_value={'target': 'kaori-app-test'},
        side_effect=RuntimeError('invalid candidate') if scenario == 'invalid' else None,
    )
    checks = MagicMock(side_effect=RuntimeError('sql rejected') if scenario == 'sql-failure' else None)
    monkeypatch.setattr(native, 'read_authority_file', ca)
    monkeypatch.setattr(native, '_qualify_external_authority', qualify)
    monkeypatch.setattr(boundary, '_external_recovery_database_checks', checks)
    if scenario == 'valid':
        assert boundary.external_recovery_candidate_admission(cluster, source, raw) == hashlib.sha256(raw).hexdigest()
        qualify.assert_called_once_with(raw, b'ca', cluster, source, recovery=True)
        checks.assert_called_once_with(cluster, {'target': 'kaori-app-test'})
        assert not authority_path.exists()
    else:
        with pytest.raises(RuntimeError):
            boundary.external_recovery_candidate_admission(cluster, source, raw)
        if scenario in ('committed', 'no-ca', 'invalid'):
            checks.assert_not_called()


@pytest.mark.parametrize(
    ('environment', 'operator', 'message'),
    [
        (
            'development',
            {
                '_external_migration': (
                    'system',
                    ('host', 5432, 'db', 'runtime', 'role'),
                    ('host', 5432, 'db', 'migrator', 'role'),
                    'storage',
                ),
            },
            'External migration requires explicit production operator authority.',
        ),
        (
            'production',
            {
                '_external_first_admin': ('system', ('host', 5432, 'db', 'runtime', 'role'), 'storage'),
                '_migration_database_url': 'synthetic',
            },
            'External first administrator requires separate production runtime authority.',
        ),
        (
            'development',
            {'_external_registration': ('system', ('host', 5432, 'db', 'runtime', 'role'), 'storage')},
            'External registration requires separate production runtime authority.',
        ),
        (
            'production',
            {'_external_registration_readonly': True},
            'Read-only registration requires explicit registration authority.',
        ),
    ],
)
def test_factory_rejects_invalid_operator_authority_before_material(environment, operator, message):
    import app as app_module

    with pytest.raises(ValueError, match=message):
        app_module.create_app(environment, **operator)
