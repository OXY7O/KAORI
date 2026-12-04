"""Source and synthetic server material checks; no provider or Docker writes."""
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from scripts.devcontainer import provision_native_startup as startup

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def independent_inputs(tmp_path, monkeypatch):
    database = tmp_path / 'database'
    redis = tmp_path / 'redis'
    database.write_text('KAORI_RUNTIME_PASSWORD=' + 'd' * 48 + '\n')
    redis.write_text('REDIS_PASSWORD=' + 'r' * 48 + '\n')
    for path in (database, redis):
        path.chmod(0o600)
    monkeypatch.setattr(startup, 'DB_ROOT', database)
    monkeypatch.setattr(startup, 'REDIS_ROOT', redis)
    return database, redis


def test_local_four_scopes_and_server_five_scopes(independent_inputs):
    local = startup._fresh_payloads()
    server = startup._fresh_payloads(server=True)
    assert len(local) == 4
    assert set(server) == set(local) | {'redis-clients'}
    assert urlsplit(local['postgresql-runtime'][2]['DATABASE_URL']).hostname == 'db'
    assert urlsplit(server['postgresql-runtime'][2]['DATABASE_URL']).hostname == 'postgres'
    for _, qualify, payload in server.values():
        qualify(payload)


@pytest.mark.parametrize('key', list(startup.SERVER_REDIS_INDICES))
def test_redis_rejects_wrong_independent_auth_and_index(independent_inputs, key):
    payload = startup._fresh_payloads(server=True)['redis-clients'][2]
    payload[key] = 'redis://:' + 'z' * 48 + '@redis:6379/9'
    with pytest.raises(RuntimeError):
        startup._server_redis(payload)


def test_server_rejects_reused_or_duplicate_roots(independent_inputs):
    database, redis = independent_inputs
    redis.write_text('REDIS_PASSWORD=' + 'd' * 48 + '\n')
    with pytest.raises(RuntimeError):
        startup._fresh_payloads(server=True)
    redis.write_text('REDIS_PASSWORD=' + 'r' * 48 + '\n')
    database.write_text(database.read_text() * 2)
    with pytest.raises(RuntimeError):
        startup._fresh_payloads(server=True)


@pytest.mark.parametrize('project', ['kaori-production', 'kaori-dev', '', '../foreign'])
def test_server_operator_rejects_nonisolated_namespace(monkeypatch, project):
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', project)
    with pytest.raises(RuntimeError):
        startup._server_target()


def test_server_recovery_requires_all_five_exact_versions():
    refs = [f'{scope}_OPENBAO_VERSION=1' for scope in ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE')]
    assert len(startup._recovery_versions(refs)) == 4
    with pytest.raises(RuntimeError):
        startup._recovery_versions(refs, server=True)
    assert startup._recovery_versions([*refs, 'REDIS_OPENBAO_VERSION=1'], server=True)['redis-clients'] == 1


def test_operator_jobs_have_no_shared_env_and_compare_readonly():
    overlay = ROOT / 'deploy/server/secret-store/compose.native-operator.yml'
    services = yaml.safe_load(overlay.read_text())['services']
    provider = services.pop('secret-store')
    assert 'KAORI_NATIVE_PROVIDER_USER' in provider['user']
    role_job = services.pop('native-db-roles')
    assert role_job['command'] == ['native-bootstrap']
    assert len(role_job['env_file']) == 2
    assert len(role_job['volumes']) == 1
    assert role_job['volumes'][0]['target'] == '/run/kaori/postgres-runtime.input'
    assert role_job['volumes'][0]['read_only'] is True
    assert set(services) == {'native-startup-provision', 'native-startup-recover', 'native-startup-compare'}
    for name, service in services.items():
        assert service['profiles'] == ['operator-bootstrap']
        assert 'env_file' not in service
        assert service['read_only'] is True
        mounts = {mount['target']: mount for mount in service['volumes']}
        assert mounts['/run/kaori/operator-ca.crt']['read_only'] is True
        assert mounts['/run/kaori/redis-auth.input']['read_only'] is True
        assert mounts['/run/kaori/postgres-runtime.input']['read_only'] is True
        assert mounts['/run/kaori/native-startup'].get('read_only', False) == (name == 'native-startup-compare')
    assert 'compose.native-operator.yml' not in (ROOT / 'deploy/server/deploy.sh').read_text()


def test_pre_envelope_role_bootstrap_rejects_shared_url(independent_inputs, monkeypatch):
    from scripts.server_database_boundary import native_fresh_role_bootstrap

    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', 'kaori-app-isolated')
    monkeypatch.setenv('DATABASE_URL', 'postgresql://legacy:legacy@postgres/kaori')
    with pytest.raises(RuntimeError, match='Pre-envelope bootstrap'):
        native_fresh_role_bootstrap()


def test_pre_envelope_role_bootstrap_rejects_reused_role_root(independent_inputs, monkeypatch):
    from scripts.server_database_boundary import native_fresh_role_bootstrap

    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', 'kaori-app-isolated')
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.setenv('DATABASE_URL_SOURCE', 'env')
    monkeypatch.setenv('POSTGRES_PASSWORD', 'd' * 48)
    monkeypatch.setenv('KAORI_DB_MIGRATION_URL', 'postgresql://kaori_migrator:' + 'm' * 48 + '@postgres:5432/kaori')
    with pytest.raises(RuntimeError, match='independent'):
        native_fresh_role_bootstrap()


def test_recovery_rejects_wrong_independent_database_root(independent_inputs):
    database, _ = independent_inputs
    _, qualify, payload = startup._fresh_payloads(server=True)['postgresql-runtime']
    database.write_text('KAORI_RUNTIME_PASSWORD=' + 'z' * 48 + '\n')
    with pytest.raises(RuntimeError):
        qualify(payload)


@pytest.mark.parametrize('scenario', ['success', 'preflight-denied', 'readback-drift'])
def test_external_native_publication_reuses_create_only_engine(independent_inputs, tmp_path, monkeypatch, scenario):
    import json
    from unittest.mock import Mock

    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration
    from app.security.runtime_connection_material import external_database_payload
    from app.security.protected_startup_material import read_protected_material

    database, _ = independent_inputs
    database.unlink()
    output = tmp_path / 'output'
    output.mkdir(mode=0o700)
    monkeypatch.setattr(startup, 'OUTPUT', output)
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', 'kaori-app-isolated')
    cluster = '11111111-1111-4111-8111-111111111111'
    raw = 'postgresql://app_login:synthetic@db.invalid/appdb?sslmode=verify-full&sslrootcert=/ca.pem'
    payload = external_database_payload(raw, expected_system_id='7450000000000000001')
    authority = {'target': 'kaori-app-isolated'}
    checked = Mock(side_effect=RuntimeError('preflight denied')) if scenario == 'preflight-denied' else Mock(
        return_value=(lambda value: value, payload),
    )
    monkeypatch.setattr(startup, '_external_publication_scope', checked)
    monkeypatch.setattr(native_registration, 'read_public_leaf', Mock())
    monkeypatch.setattr(startup, '_require_current_cluster', Mock())
    monkeypatch.setattr(startup, 'runtime_token', Mock())
    enrolled = Mock()
    monkeypatch.setattr(startup, '_enroll_checkpoint_proxy', enrolled)
    policy = Mock()
    monkeypatch.setattr(startup, '_create_exact_policy', policy)
    write = Mock()
    monkeypatch.setattr(startup.bootstrap, '_write', write)
    monkeypatch.setattr(startup.bootstrap, '_data', lambda _transport, _root, path:
                        {'policies': ['root']} if path.endswith('/lookup-self') else None)
    count = sum(len(value) for value in (
        startup.bootstrap.KV_MOUNTS, startup.bootstrap.AUTH_MOUNTS,
        startup.bootstrap.POLICIES, startup.bootstrap.ROLES,
    ))
    pending = [('/v1/mock-plan', {}) for _ in range(count)]
    monkeypatch.setattr(startup.bootstrap, '_plan', Mock(side_effect=[pending, []]))
    stored = {}

    def request(path, **kwargs):
        if path == '/v1/auth/token/create':
            return 200, {'auth': {'client_token': 'synthetic-token', 'accessor': 'synthetic-accessor'}}
        assert kwargs['method'] == 'POST'
        assert kwargs['payload']['options'] == {'cas': 0}
        stored[path.removeprefix('/v1/')] = kwargs['payload']['data']
        return 200, {'data': {'version': 1}}

    transport = Mock()
    transport._request.side_effect = request
    monkeypatch.setattr(startup, 'KV2HTTPTransport', Mock(return_value=transport))

    def readback(_transport, _token, version, observed_cluster, *, data_path, metadata_path, qualify):
        assert version == 1 and observed_cluster == cluster
        assert metadata_path == data_path.replace('/data/', '/metadata/')
        value = stored[data_path]
        if scenario == 'readback-drift' and data_path == startup.DATABASE_DATA_PATH:
            value = {**value, 'DATABASE_URL': value['DATABASE_URL'].replace('synthetic', 'changed')}
        return qualify(value)

    monkeypatch.setattr(startup, 'read_exact_material', readback)
    if scenario != 'success':
        with pytest.raises(RuntimeError):
            startup.provision(cluster, 'synthetic-root', server=True, native_proxy=True, external_authority=authority)
        assert not any(output.iterdir())
        enrolled.assert_not_called()
        if scenario == 'preflight-denied':
            write.assert_not_called()
            policy.assert_not_called()
            transport._request.assert_not_called()
        return

    startup.provision(cluster, 'synthetic-root', server=True, native_proxy=True, external_authority=authority)
    checked.assert_called_once_with(cluster, authority)
    enrolled.assert_called_once()
    assert len(stored) == 5
    assert stored[startup.DATABASE_DATA_PATH] == payload
    material = output / 'postgresql-runtime.json'
    assert read_protected_material(str(material), version=1) == payload
    assert json.loads(material.read_text())['version'] == 1
    assert 'synthetic-root' not in material.read_text()
    assert len([call for call in write.call_args_list if call.args[2].endswith('/revoke-accessor')]) == 5


@pytest.fixture
def external_authority_fixture():
    import hashlib

    target = 'kaori-app-external-test'
    cluster = '11111111-1111-4111-8111-111111111111'
    source = 'a' * 40
    ca = b'approved-dba-ca'
    return {
        'schema': startup.EXTERNAL_AUTHORITY_SCHEMA, 'target': target, 'openbao_cluster_id': cluster,
        'application_image': 'registry.invalid/kaori@sha256:' + 'f' * 64,
        'system_identifier': '7450000000000000001',
        'identities': [
            ['db.invalid', 5432, 'appdb', 'app_login', '/openbao/config/tls/postgres-ca.pem'],
            ['db.invalid', 5432, 'appdb', 'ddl_login', '/openbao/config/tls/postgres-ca.pem'],
            ['db.invalid', 5432, 'baodb', 'bao_login', '/openbao/config/tls/postgres-ca.pem'],
        ],
        'provider_binding': {
            'target': target, 'container_id': 'b' * 64, 'image_id': 'sha256:' + 'c' * 64,
            'provider_image': 'registry.invalid/openbao@sha256:' + 'd' * 64, 'source': source,
            'config_sha256': 'e' * 64, 'ca_sha256': hashlib.sha256(ca).hexdigest(),
            'started_at': '2026-12-03T10:00:00Z',
        },
    }, ca


@pytest.mark.parametrize('scenario', [
    'valid', 'missing-receipt', 'missing-ca', 'ca-drift', 'source-drift', 'target-drift',
    'cluster-drift', 'system-drift', 'schema-drift', 'extra-secret', 'duplicate-json', 'wrong-ca-path',
    'application-image-drift', 'operator-source-drift',
])
def test_external_authority_readonly_delivery(external_authority_fixture, monkeypatch, scenario):
    import json

    receipt, ca = external_authority_fixture
    target, cluster = receipt['target'], receipt['openbao_cluster_id']
    source = receipt['provider_binding']['source']
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', target)
    monkeypatch.setenv('APP_BUILD_SHA', source)
    monkeypatch.setenv('KAORI_IMAGE', receipt['application_image'])
    if scenario == 'application-image-drift':
        monkeypatch.setenv('KAORI_IMAGE', 'registry.invalid/other@sha256:' + 'f' * 64)
    elif scenario == 'operator-source-drift':
        monkeypatch.setenv('APP_BUILD_SHA', '0' * 40)
    elif scenario == 'ca-drift':
        ca = b'other-ca'
    elif scenario == 'source-drift':
        receipt['provider_binding']['source'] = 'f' * 40
    elif scenario == 'target-drift':
        receipt['target'] = 'kaori-app-other'
    elif scenario == 'cluster-drift':
        receipt['openbao_cluster_id'] = '22222222-2222-4222-8222-222222222222'
    elif scenario == 'system-drift':
        receipt['system_identifier'] = '0'
    elif scenario == 'schema-drift':
        receipt['schema'] = 'unknown'
    elif scenario == 'extra-secret':
        receipt['password'] = 'synthetic-secret'
    elif scenario == 'wrong-ca-path':
        receipt['identities'][0][4] = '/wrong.pem'
    raw = json.dumps(receipt).encode()
    if scenario == 'duplicate-json':
        raw = b'{"schema":"ambiguous",' + raw[1:]

    def reader(directory, name):
        if directory == startup.EXTERNAL_AUTHORITY and name == 'postgresql.json':
            return None if scenario == 'missing-receipt' else raw
        assert directory == startup.EXTERNAL_POSTGRES_TRUST and name == 'postgres-ca.pem'
        return None if scenario == 'missing-ca' else ca

    monkeypatch.setattr(startup, 'read_authority_file', reader)
    if scenario == 'valid':
        assert startup._read_external_authority(cluster, source) == {
            'target': target, 'openbao_cluster_id': cluster, 'system_identifier': receipt['system_identifier'],
            'identities': tuple(tuple(item) for item in receipt['identities']),
        }
    else:
        with pytest.raises(RuntimeError) as exc:
            startup._read_external_authority(cluster, source)
        assert 'synthetic-secret' not in str(exc.value)


def test_external_provision_entrypoint_requires_receipt_before_root(monkeypatch):
    import io
    import sys
    from unittest.mock import Mock

    cluster, source = '11111111-1111-4111-8111-111111111111', 'a' * 40
    monkeypatch.setattr(sys, 'argv', ['operator', '--server-external-provision', cluster, source, '--proxy-installer-stdin'])
    root_stream = io.StringIO('synthetic-root\n')
    monkeypatch.setattr(sys, 'stdin', root_stream)
    provision = Mock()
    monkeypatch.setattr(startup, 'provision', provision)
    reader = Mock(side_effect=RuntimeError('missing authority'))
    monkeypatch.setattr(startup, '_read_external_authority', reader)
    with pytest.raises(SystemExit):
        startup.main()
    assert root_stream.tell() == 0
    provision.assert_not_called()
    authority = {'target': 'kaori-app-external-test'}
    reader.side_effect = None
    reader.return_value = authority
    startup.main()
    provision.assert_called_once_with(cluster, 'synthetic-root', server=True, native_proxy=True, external_authority=authority)


def test_external_operator_model_has_no_bundled_or_normal_runtime_authority():
    model = yaml.safe_load((ROOT / 'deploy/server/secret-store/compose.external-postgres-operator.yml').read_text())
    assert set(model['services']) == {'native-external-preinit', 'native-external-startup-provision',
                                      'native-external-migrate', 'native-external-first-admin',
                                      'native-external-recovery-admission'}
    assert model['networks']['kaori_production']['external'] is True
    assert 'volumes' not in model
    admin_overlay = yaml.safe_load(
        (ROOT / 'deploy/server/secret-store/compose.external-postgres-first-admin.yml').read_text()
    )
    assert set(admin_overlay['services']) == {'native-external-first-admin'}
    assert set(admin_overlay['volumes']) == {'kaori_production_instance'}
    assert admin_overlay['services']['native-external-first-admin']['volumes'] == [
        'kaori_production_instance:/app/instance',
    ]
    for name, service in model['services'].items():
        assert service['profiles'] == [{
            'native-external-first-admin': 'external-first-admin',
            'native-external-recovery-admission': 'external-recovery-admission',
        }.get(name, 'external-operator-bootstrap')]
        assert service['read_only'] is True
        if name not in ('native-external-migrate', 'native-external-first-admin'):
            assert 'env_file' not in service
        assert 'depends_on' not in service
        mounts = {item['target']: item for item in service['volumes'] if isinstance(item, dict)}
        assert '/run/kaori/postgres-runtime.input' not in mounts
        for mount in mounts.values():
            assert mount['bind']['create_host_path'] is False
        assert mounts['/openbao/config/tls']['read_only'] is True
        if name == 'native-external-first-admin':
            assert service['command'] == ['external-first-admin']
            assert service['entrypoint'] == ['python', '-m', 'scripts.server_database_boundary']
            assert set(mounts) == {'/openbao/config/tls', '/run/kaori/external-postgres-authority',
                                   '/run/kaori/startup'}
            assert all(mount['read_only'] for mount in mounts.values())
            assert 'kaori_production_instance:/app/instance' not in service['volumes']
            assert len(service['env_file']) == 2
            continue
        if name == 'native-external-migrate':
            assert service['command'] == ['--external']
            assert service['entrypoint'] == ['python', '-m', 'scripts.server_native_migrate']
            assert all(mount['read_only'] for mount in mounts.values())
            assert set(mounts) == {'/run/kaori/external-postgres-migrate.input',
                                   '/openbao/config/tls', '/run/kaori/external-postgres-authority',
                                   '/run/kaori/startup'}
            assert len(service['env_file']) == 2
            assert not any('SECRETS_ENV' in value or 'MIGRATION_ENV' in value for value in service['env_file'])
            continue
        for suffix in ('runtime', 'migrate', 'storage', 'system-id'):
            assert mounts[f'/run/kaori/external-postgres-{suffix}.input']['read_only'] is True
        if name == 'native-external-recovery-admission':
            assert service['command'] == ['external-recovery-database-admission']
            assert service['entrypoint'] == ['python', '-m', 'scripts.server_database_boundary']
            assert set(mounts) == {
                '/run/kaori/external-postgres-runtime.input', '/run/kaori/external-postgres-migrate.input',
                '/run/kaori/external-postgres-storage.input', '/run/kaori/external-postgres-system-id.input',
                '/openbao/config/tls', '/run/kaori/redis-auth.input', '/run/kaori/external-postgres-authority',
                '/run/kaori/operator-ca.crt',
            }
            assert all(mount['read_only'] for mount in mounts.values())
            continue
        if name == 'native-external-preinit':
            assert service['command'] == ['external-preinit-authority']
            assert all(mount['read_only'] for mount in mounts.values())
            assert '/run/kaori/external-postgres-authority' not in mounts
        else:
            assert service['command'] == ['--server-external-provision']
            assert mounts['/run/kaori/external-postgres-authority']['read_only'] is True
            assert mounts['/run/kaori/native-startup']['read_only'] is False
    # Only the preflight chooses file paths; the shared lifecycle consumes
    # its selected command arrays, not another Compose model.
    for filename in ('deploy.sh', 'native-lifecycle.sh'):
        assert 'compose.external-postgres-operator.yml' not in (ROOT / 'deploy/server' / filename).read_text()
    assert 'compose.external-postgres-operator.yml' in (ROOT / 'deploy/server/native-preflight.sh').read_text()
    state = (ROOT / 'deploy/server/release-state.sh').read_text()
    assert 'External PostgreSQL lifecycle is not yet admitted' in state


def test_external_infrastructure_preserves_bundled_native_redis_contract():
    # Parse existing Compose tags without executing a Compose engine.
    class Loader(yaml.SafeLoader):
        pass

    def tagged(loader, node):
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node)
        return loader.construct_sequence(node)

    Loader.add_constructor('!reset', tagged)
    Loader.add_constructor('!override', tagged)
    server = yaml.load((ROOT / 'deploy/server/compose.server.yml').read_text(), Loader=Loader)
    native = yaml.load((ROOT / 'deploy/server/compose.native-startup.yml').read_text(), Loader=Loader)
    external = yaml.load((ROOT / 'deploy/server/secret-store/compose.external-postgres-infra.yml').read_text(), Loader=Loader)
    assert set(external['services']) == {'redis', 'secret-store'}
    assert set(external['volumes']) == {'kaori_vps_redis_data'}
    assert external['services']['secret-store']['depends_on'] == {}
    assert set(external['services']['secret-store']) == {'depends_on', 'user'}
    base_redis = server['services']['redis']
    native_redis = native['services']['redis']
    actual = external['services']['redis']
    for key in ('image', 'restart', 'networks', 'healthcheck', 'security_opt'):
        assert actual[key] == base_redis[key] or key == 'image' and actual[key].startswith('${KAORI_REDIS_IMAGE:')
    assert actual['env_file'] == native_redis['env_file'] or (
        len(actual['env_file']) == 1 and actual['env_file'][0].startswith('${KAORI_REDIS_ENV_FILE:')
    )
    assert actual['command'] == native_redis['command']
    assert actual['volumes'][0] == base_redis['volumes'][0]
    assert actual['volumes'][1]['source'].startswith('${KAORI_REDIS_ACL_FILE:')
    assert {k: v for k, v in actual['volumes'][1].items() if k != 'source'} == {
        k: v for k, v in native_redis['volumes'][0].items() if k != 'source'
    }
    assert 'ports' not in actual


def test_external_registration_model_reuses_proxy_contract_and_isolates_credentials():
    class Loader(yaml.SafeLoader):
        pass

    def tagged(loader, node):
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node)
        return loader.construct_sequence(node)

    Loader.add_constructor('!override', tagged)
    Loader.add_constructor('!reset', tagged)
    native = yaml.load((ROOT / 'deploy/server/compose.native-startup.yml').read_text(), Loader=Loader)
    external = yaml.safe_load(
        (ROOT / 'deploy/server/secret-store/compose.external-postgres-registration.yml').read_text()
    )['services']
    for name in ('native-registration-proxy', 'native-checkpoint-proxy'):
        assert external[name] == {**native['services'][name], 'profiles': ['external-registration']}
    for name in ('native-external-registration-enroll', 'native-external-registration-proxy-job',
                 'native-external-startup-proxy-compare'):
        service = external[name]
        targets = {mount['target'] for mount in service['volumes'] if isinstance(mount, dict)}
        assert not any(target.startswith('/run/kaori/external-postgres-') and
                       target != '/run/kaori/external-postgres-authority' for target in targets)
        assert all(mount['read_only'] for mount in service['volumes'] if isinstance(mount, dict))
        assert 'ports' not in service
    assert external['native-external-registration-proxy-job']['network_mode'] == 'service:native-registration-proxy'
    assert external['native-external-startup-proxy-compare']['network_mode'] == 'service:native-checkpoint-proxy'


@pytest.mark.parametrize('scenario', [
    'valid', 'bundled-input', 'system-drift', 'identity-drift', 'redis-reuse',
    'kv-credential-drift', 'kv-system-drift', 'custody-drift',
])
def test_external_recovery_scope_requires_exact_original_dsn(
    independent_inputs, external_authority_fixture, monkeypatch, scenario,
):
    from app.security.runtime_connection_material import external_database_payload
    from scripts import server_database_boundary as boundary

    database, redis = independent_inputs
    if scenario != 'bundled-input':
        database.unlink()
    receipt, _ = external_authority_fixture
    cluster = receipt['openbao_cluster_id']
    source = receipt['provider_binding']['source']
    authority = {
        'target': receipt['target'], 'openbao_cluster_id': cluster,
        'system_identifier': receipt['system_identifier'],
        'identities': tuple(tuple(item) for item in receipt['identities']),
    }
    monkeypatch.setattr(startup, '_read_external_recovery_authority', lambda *args: authority)
    suffix = '?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem'
    urls = (
        'postgresql://app_login:synthetic-runtime@db.invalid/appdb' + suffix,
        'postgresql://ddl_login:synthetic-migrator@db.invalid/appdb' + suffix,
        'postgresql://bao_login:synthetic-storage@db.invalid/baodb' + suffix,
    )
    system_id = authority['system_identifier']
    if scenario == 'system-drift':
        system_id = '7450000000000000002'
    elif scenario == 'identity-drift':
        urls = (urls[0].replace('app_login', 'other_login'), *urls[1:])
    elif scenario == 'redis-reuse':
        redis.write_text('REDIS_PASSWORD=' + 'r' * 48 + '\n')
        urls = (urls[0].replace('synthetic-runtime', 'r' * 48), *urls[1:])
    monkeypatch.setattr(boundary, '_external_input_values', lambda: (*urls, system_id))
    if scenario in ('bundled-input', 'system-drift', 'identity-drift', 'redis-reuse'):
        with pytest.raises(RuntimeError):
            startup.external_recovery_read_scopes(cluster, source)
        return
    scopes = startup.external_recovery_read_scopes(cluster, source)
    assert len(scopes) == 5
    path, qualify = scopes['postgresql-runtime']
    assert path == startup.DATABASE_DATA_PATH
    payload = external_database_payload(urls[0], expected_system_id=system_id)
    if scenario == 'kv-credential-drift':
        payload['DATABASE_URL'] = urls[0].replace('synthetic-runtime', 'changed')
    elif scenario == 'kv-system-drift':
        payload['system_identifier'] = '7450000000000000002'
    elif scenario == 'custody-drift':
        monkeypatch.setattr(boundary, '_external_input_values',
                            lambda: (urls[0].replace('synthetic-runtime', 'changed'), *urls[1:], system_id))
    if scenario == 'valid':
        assert qualify(payload) == urls[0]
    else:
        with pytest.raises(RuntimeError):
            qualify(payload)


def test_external_recover_reuses_exact_version_engine_without_legacy_fallback():
    source = (ROOT / 'scripts/devcontainer/provision_native_startup.py').read_text()
    recover = source.split('def recover(cluster_id:', 1)[1].split('def compare_native(', 1)[0]
    assert recover.index('external_recovery_read_scopes(cluster_id, external_source)') < recover.index(
        '/v1/auth/token/create'
    )
    assert "CHECKPOINT_MOUNT + '/' not in mounts" in recover
    assert 'elif not compare_only:' in recover
    assert recover.index('final_scopes = external_recovery_read_scopes') < recover.index(
        'for scope, material in recovered.items():'
    )
    assert 'external_source=' not in source.split('def main()', 1)[1].split('if __name__', 1)[0] or (
        '--server-external-recover' not in source
    )


@pytest.mark.parametrize('scenario', [
    'valid', 'fresh-reader', 'install-schema', 'missing-lineage', 'extra-field',
    'same-project', 'bad-digest', 'ca-drift',
])
def test_external_recovery_authority_is_distinct(external_authority_fixture, monkeypatch, scenario):
    import json

    receipt, ca = external_authority_fixture
    target, cluster = receipt['target'], receipt['openbao_cluster_id']
    source = receipt['provider_binding']['source']
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', target)
    monkeypatch.setenv('APP_BUILD_SHA', source)
    monkeypatch.setenv('KAORI_IMAGE', receipt['application_image'])
    receipt['schema'] = startup.EXTERNAL_RECOVERY_AUTHORITY_SCHEMA
    receipt['recovery_binding'] = {
        'source_project': 'kaori-app-original', 'checkpoint_sha256': 'a' * 64,
        'dba_restore_sha256': 'b' * 64, 'instance_receipt_sha256': 'c' * 64,
        'instance_volume_sha256': 'd' * 64, 'target_profile_sha256': 'e' * 64,
    }
    if scenario == 'install-schema':
        receipt['schema'] = startup.EXTERNAL_AUTHORITY_SCHEMA
    elif scenario == 'missing-lineage':
        del receipt['recovery_binding']['dba_restore_sha256']
    elif scenario == 'extra-field':
        receipt['recovery_binding']['password'] = 'never-output'
    elif scenario == 'same-project':
        receipt['recovery_binding']['source_project'] = target
    elif scenario == 'bad-digest':
        receipt['recovery_binding']['checkpoint_sha256'] = 'bad'
    elif scenario == 'ca-drift':
        ca = b'different'
    raw = json.dumps(receipt).encode()
    monkeypatch.setattr(startup, 'read_authority_file',
                        lambda directory, name: raw if name == 'postgresql.json' else ca)
    if scenario == 'valid':
        assert startup._read_external_recovery_authority(cluster, source)['target'] == target
    else:
        reader = startup._read_external_authority if scenario == 'fresh-reader' else startup._read_external_recovery_authority
        with pytest.raises(RuntimeError):
            reader(cluster, source)
