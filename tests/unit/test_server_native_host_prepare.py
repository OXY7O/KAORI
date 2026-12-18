"""Synthetic host preparation contracts; no privileged writes or Docker."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('native_host_prepare', ROOT / 'deploy/server/prepare-native-host.py')
assert spec and spec.loader
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


def test_native_templates_use_local_storage_and_exact_selectors():
    text = prepare.app_config('kaori.test.internal', 'admin@test.internal')
    for key in (
        'REPORT_STORAGE_BACKEND',
        'ARCHIVE_STORAGE_BACKEND',
        'REPORT_LOCAL_STORAGE_DIR',
        'ARCHIVE_LOCAL_STORAGE_DIR',
    ):
        assert not any(line.startswith(key + '=') for line in text.splitlines())
    assert 'KAORI_PUBLIC_BASE_URL=https://kaori.test.internal\n' in text
    assert 'ADMIN_EMAIL=admin@test.internal\n' in text
    selectors = prepare.selectors()
    assert selectors.count('_OPENBAO_VERSION=1\n') == 5


def test_generated_deploy_env_rejects_shell_interpolation():
    with pytest.raises(RuntimeError):
        prepare.env_text({'KEY': '$(id)'})
    with pytest.raises(RuntimeError):
        prepare.env_text({'KEY': 'a\nb'})
    assert prepare.env_text({'KEY': 'safe-value'}) == 'KEY=safe-value\n'


@pytest.mark.parametrize(
    ('uid', 'authorized', 'checkpoint', 'custody', 'target', 'accepted'),
    [
        (0, 'kaori-app-uat-example', None, None, 'kaori-app-uat-example', True),
        (1000, 'kaori-app-uat-example', None, None, 'kaori-app-uat-example', False),
        (0, 'kaori-app-uat-other', None, None, 'kaori-app-uat-example', False),
        (0, 'kaori-app-uat-example', '/checkpoint', '/custody', 'kaori-app-uat-example', False),
        (0, 'kaori-app-example', None, None, 'kaori-app-example', False),
    ],
)
def test_delegated_host_preparation_requires_root_exact_fresh_target(
    monkeypatch, uid, authorized, checkpoint, custody, target, accepted
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    args = SimpleNamespace(
        target=target,
        authorized_install_target=authorized,
        hostname='example.invalid',
        admin_email='admin@kaori.cloud',
        source='a' * 40,
        release='v0.3.0',
        checkpoint=checkpoint,
        custody_dir=custody,
    )
    tty = Mock()
    tty.isatty.return_value = True
    monkeypatch.setattr(prepare, 'sys', SimpleNamespace(stdin=tty, stdout=tty, stderr=tty))
    monkeypatch.setattr(prepare.os, 'geteuid', lambda: uid)
    docker = Mock(side_effect=RuntimeError('read-only Docker boundary reached'))
    monkeypatch.setattr(prepare, 'local_docker', docker)
    match = 'read-only Docker boundary reached' if accepted else 'Installation authorization is not valid'
    with pytest.raises(RuntimeError, match=match):
        prepare.prepare(args)
    assert docker.call_count == int(accepted)


@pytest.mark.parametrize(
    ('cloud', 'target', 'hostname', 'registry', 'uid', 'external', 'accepted'),
    [
        (True, 'kaori-app-cloud', 'app.kaori.cloud', 'ghcr.io/oxy7o/kaori', 0, None, True),
        (False, 'kaori-app-cloud', 'app.kaori.cloud', 'ghcr.io/oxy7o/kaori', 0, None, False),
        (True, 'kaori-app-uat-example', 'app.kaori.cloud', 'ghcr.io/oxy7o/kaori', 0, None, False),
        (True, 'kaori-app-cloud', 'other.invalid', 'ghcr.io/oxy7o/kaori', 0, None, False),
        (True, 'kaori-app-cloud', 'app.kaori.cloud', 'registry.invalid/kaori', 0, None, False),
        (True, 'kaori-app-cloud', 'app.kaori.cloud', 'ghcr.io/oxy7o/kaori', 1000, None, False),
        (True, 'kaori-app-cloud', 'app.kaori.cloud', 'ghcr.io/oxy7o/kaori', 0, '/external', False),
    ],
)
def test_cloud_preparation_requires_exact_private_bundled_authority(
    monkeypatch, cloud, target, hostname, registry, uid, external, accepted
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    args = SimpleNamespace(
        target=target,
        cloud_install=cloud,
        authorized_install_target=target,
        hostname=hostname,
        image=registry + '@sha256:' + 'a' * 64,
        admin_email='admin@kaori.cloud',
        source='b' * 40,
        release='v0.3.0-rc.19',
        checkpoint=None,
        custody_dir=None,
        external_postgres_input_dir=external,
    )
    tty = Mock()
    tty.isatty.return_value = True
    monkeypatch.setattr(prepare, 'sys', SimpleNamespace(stdin=tty, stdout=tty, stderr=tty))
    monkeypatch.setattr(prepare.os, 'geteuid', lambda: uid)
    docker = Mock(side_effect=RuntimeError('read-only Docker boundary reached'))
    monkeypatch.setattr(prepare, 'local_docker', docker)
    match = 'read-only Docker boundary reached' if accepted else 'Cloud installation requires'
    with pytest.raises(RuntimeError, match=match):
        prepare.prepare(args)
    assert docker.call_count == int(accepted)


def test_preparation_exclusive_and_no_runtime_start():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    assert 'os.O_EXCL' in source
    assert 'exist_ok=False' in source
    assert 'host-prepare-pending' in source
    assert 'secrets.token_hex(32)' in source
    assert 'sslserver' in source and 'subjectAltName' in source
    assert 'no services started' in source
    assert 'docker compose up' not in source
    assert 'operator init' not in source


_PROVIDER_IMAGE = 'registry.invalid/openbao@sha256:' + 'a' * 64
_IMAGE_ID = 'sha256:' + 'b' * 64
_TARGET = 'kaori-app-external-test'
_STORAGE_URL = (
    'postgresql://bao_login:synthetic-storage@db.invalid/baodb'
    '?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem'
)


def _provider_fixture():
    image = {
        'Id': _IMAGE_ID,
        'RepoDigests': [_PROVIDER_IMAGE],
        'Config': {'Entrypoint': ['/entrypoint'], 'Env': ['PATH=/bin'], 'Volumes': {'/openbao/file': {}}},
    }
    container = {
        'Id': 'c' * 64,
        'Image': _IMAGE_ID,
        'Config': {
            'Image': _PROVIDER_IMAGE,
            'Entrypoint': ['/entrypoint'],
            'Cmd': ['server'],
            'User': '100:100',
            'Labels': {'com.docker.compose.project': _TARGET, 'com.docker.compose.service': 'secret-store'},
            'Env': [
                'PATH=/bin',
                'SKIP_CHOWN=1',
                'BAO_PG_CONNECTION_URL=' + _STORAGE_URL + '&application_name=' + _TARGET,
            ],
        },
        'State': {'Running': True, 'Restarting': False},
        'Mounts': [
            {'Type': 'bind', 'Source': '/config', 'Destination': '/openbao/config', 'RW': False},
            {'Type': 'bind', 'Source': '/audit', 'Destination': '/openbao/audit', 'RW': True},
            {'Type': 'volume', 'Destination': '/openbao/file', 'RW': True},
        ],
        'HostConfig': {'Privileged': False, 'PortBindings': {}},
        'NetworkSettings': {'Networks': {_TARGET: {}}},
    }
    return container, image


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'image',
        'target',
        'oneoff',
        'stopped',
        'entrypoint',
        'command',
        'user',
        'dsn',
        'marker',
        'duplicate-env',
        'config-override',
        'writable-config',
        'nested-mount',
        'foreign-config',
        'audit',
        'privileged',
        'published-port',
        'network',
        'image-override',
    ],
)
def test_external_provider_configuration_binds_actual_container(scenario):
    container, image = _provider_fixture()
    config = container['Config']
    if scenario == 'image':
        container['Image'] = 'sha256:' + 'd' * 64
    elif scenario == 'target':
        config['Labels']['com.docker.compose.project'] = 'kaori-app-other'
    elif scenario == 'oneoff':
        config['Labels']['com.docker.compose.oneoff'] = 'True'
    elif scenario == 'stopped':
        container['State']['Running'] = False
    elif scenario == 'entrypoint':
        config['Entrypoint'] = ['/other']
    elif scenario == 'command':
        config['Cmd'] = ['server', '-dev']
    elif scenario == 'user':
        config['User'] = '0:0'
    elif scenario == 'dsn':
        config['Env'][-1] = 'BAO_PG_CONNECTION_URL=' + _STORAGE_URL.replace('baodb?', 'other?')
    elif scenario == 'marker':
        config['Env'][-1] = 'BAO_PG_CONNECTION_URL=' + _STORAGE_URL + '&application_name=other'
    elif scenario == 'duplicate-env':
        config['Env'].append('BAO_PG_CONNECTION_URL=' + _STORAGE_URL)
    elif scenario == 'config-override':
        config['Env'].append('BAO_LOCAL_CONFIG=synthetic-secret')
    elif scenario == 'writable-config':
        container['Mounts'][0]['RW'] = True
    elif scenario == 'nested-mount':
        container['Mounts'].append({'Destination': '/openbao/config/tls/postgres-ca.pem'})
    elif scenario == 'foreign-config':
        container['Mounts'][0]['Source'] = '/other'
    elif scenario == 'audit':
        container['Mounts'][1]['Source'] = '/other'
    elif scenario == 'privileged':
        container['HostConfig']['Privileged'] = True
    elif scenario == 'published-port':
        container['HostConfig']['PortBindings'] = {'8200/tcp': [{}]}
    elif scenario == 'network':
        container['NetworkSettings']['Networks']['other'] = {}
    elif scenario == 'image-override':
        image['Config']['Env'].append('BAO_PG_CONNECTION_URL=' + _STORAGE_URL)

    def qualify():
        return prepare.external_provider_configuration_guard(
            container,
            image,
            target=_TARGET,
            provider_image=_PROVIDER_IMAGE,
            provider_user='100:100',
            config_dir=Path('/config'),
            audit_dir=Path('/audit'),
            storage_url=_STORAGE_URL,
        )

    if scenario == 'valid':
        assert qualify() == {
            'target': _TARGET,
            'container_id': 'c' * 64,
            'image_id': _IMAGE_ID,
            'provider_image': _PROVIDER_IMAGE,
        }
    else:
        with pytest.raises(RuntimeError) as exc:
            qualify()
        assert 'synthetic' not in str(exc.value)


def _preinit_fixture():
    return {
        'target': _TARGET,
        'system_identifier': '7450000000000000001',
        'identities': [
            ['db.invalid', 5432, 'appdb', 'app_login', '/openbao/config/tls/postgres-ca.pem'],
            ['db.invalid', 5432, 'appdb', 'ddl_login', '/openbao/config/tls/postgres-ca.pem'],
            ['db.invalid', 5432, 'baodb', 'bao_login', '/openbao/config/tls/postgres-ca.pem'],
        ],
    }


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'target',
        'system',
        'duplicate-login',
        'same-database',
        'different-host',
        'ca',
        'unexpected-field',
        'boolean-port',
    ],
)
def test_external_preinit_authority_exact_nonsecret_contract(scenario):
    value = _preinit_fixture()
    if scenario == 'target':
        value['target'] = 'kaori-app-other'
    elif scenario == 'system':
        value['system_identifier'] = '18446744073709551616'
    elif scenario == 'duplicate-login':
        value['identities'][2][3] = 'app_login'
    elif scenario == 'same-database':
        value['identities'][2][2] = 'appdb'
    elif scenario == 'different-host':
        value['identities'][1][0] = 'other.invalid'
    elif scenario == 'ca':
        value['identities'][2][4] = '/other.pem'
    elif scenario == 'unexpected-field':
        value['password'] = 'synthetic-secret'
    elif scenario == 'boolean-port':
        value['identities'][0][1] = True
    if scenario == 'valid':
        assert prepare.qualify_external_preinit_authority(value, _TARGET) == value
        assert prepare._storage_input_identity(_STORAGE_URL) == value['identities'][2]
    else:
        with pytest.raises(RuntimeError) as exc:
            prepare.qualify_external_preinit_authority(value, _TARGET)
        assert 'synthetic-secret' not in str(exc.value)


@pytest.mark.parametrize(
    'scenario',
    [
        'success',
        'provider-drift',
        'storage-drift',
        'already-delivered',
        'operator-image-drift',
        'prepared-uid-drift',
        'prepared-ca-drift',
        'inherited-lock',
        'recheck-success',
        'recheck-db-drift',
        'recheck-provider-drift',
        'recovery-same',
        'recovery-restart',
        'recovery-new-container',
        'recovery-authority-drift',
        'recovery-post-witness-drift',
        'recovery-no-lock',
        'recovery-parent-mode',
    ],
)
def test_external_authority_phase_handoff_is_create_only(tmp_path, monkeypatch, scenario):
    import json
    from unittest.mock import Mock

    cfg, state = tmp_path / 'cfg', tmp_path / 'state'
    cfg.mkdir()
    state.mkdir()
    (cfg / 'trust').mkdir()
    (cfg / 'trust/postgres-ca.pem').write_bytes(b'approved-ca')
    import hashlib

    app_image = 'registry.invalid/kaori@sha256:' + 'a' * 64
    prepared = {
        'target': _TARGET,
        'source': 'd' * 40,
        'application_image': app_image,
        'application_uid': 1000,
        'provider_image': _PROVIDER_IMAGE,
        'provider_user': '100:100',
        'ca_sha256': hashlib.sha256(b'approved-ca').hexdigest(),
    }
    (state / 'external-postgres-host-prepared.json').write_text(json.dumps(prepared))
    (state / 'host-prepared').write_text(f'{_TARGET} {prepared["source"]} {app_image}\n')
    (state / 'candidate-release.env').write_text(f'KAORI_IMAGE={app_image}\nAPP_BUILD_SHA={prepared["source"]}\n')
    monkeypatch.setattr(prepare, 'run', lambda *args: prepared['source'])
    preinit = {'database': _preinit_fixture(), 'source': prepared['source'], 'application_image': app_image}
    (cfg / 'external-postgres-storage.input').write_text(_STORAGE_URL + '\n')
    monkeypatch.setattr(prepare, '_external_authority_state', lambda target: (cfg, state))
    from types import SimpleNamespace

    real_fstat = prepare.os.fstat
    monkeypatch.setattr(
        prepare.os,
        'fstat',
        lambda fd: SimpleNamespace(
            st_mode=real_fstat(fd).st_mode,
            st_uid=0,
            st_nlink=real_fstat(fd).st_nlink,
            st_dev=real_fstat(fd).st_dev,
            st_ino=real_fstat(fd).st_ino,
        ),
    )
    monkeypatch.setattr(prepare, '_provider_public_file', lambda path, **kwargs: path.read_bytes())
    monkeypatch.setattr(prepare, 'source_file', lambda path, **kwargs: path.read_bytes())
    proof = {
        'target': _TARGET,
        'container_id': 'c' * 64,
        'image_id': _IMAGE_ID,
        'provider_image': _PROVIDER_IMAGE,
        'source': 'd' * 40,
        'config_sha256': 'e' * 64,
        'ca_sha256': 'f' * 64,
        'started_at': '2026-12-03T10:00:00Z',
    }
    witness = Mock(return_value=proof)
    monkeypatch.setattr(prepare, 'inspect_external_provider_binding', witness)
    cluster = '11111111-1111-4111-8111-111111111111'
    monkeypatch.setattr(
        prepare, '_external_provider_status', lambda _, *, phase: None if phase == 'pre-init' else cluster
    )

    def record_binding(value, *, phase):
        (state / f'external-postgres-provider-{phase}.json').write_text(json.dumps({'phase': phase, **value}))

    binding = Mock(side_effect=record_binding)
    monkeypatch.setattr(prepare, 'record_external_provider_binding', binding)

    # Existing write/directory are exclusive. Avoid privileged chown in unit test.
    def write(path, content, owner=(0, 0), mode=0o600):
        with path.open('x') as stream:
            stream.write(content)
        path.chmod(mode)

    monkeypatch.setattr(prepare, 'write', write)
    monkeypatch.setattr(prepare, 'directory', lambda path, mode=0o700: path.mkdir(mode=mode))
    kwargs = dict(
        target=_TARGET, source='d' * 40, provider_image=_PROVIDER_IMAGE, provider_user='100:100', application_uid=1000
    )
    if scenario == 'operator-image-drift':
        preinit['application_image'] = 'registry.invalid/other@sha256:' + 'a' * 64
    if scenario == 'prepared-uid-drift':
        kwargs['application_uid'] = 1001
    if scenario == 'prepared-ca-drift':
        (cfg / 'trust/postgres-ca.pem').write_bytes(b'other-ca')
    if scenario in ('operator-image-drift', 'prepared-uid-drift', 'prepared-ca-drift'):
        with pytest.raises(RuntimeError):
            prepare.bind_external_deployment_authority(**kwargs, phase='pre-init', preinit=preinit)
        assert not (state / 'external-postgres-preinit.json').exists()
        binding.assert_not_called()
        return
    if scenario == 'inherited-lock':
        # Verify a borrowed duplicate shares the original lock, rather than
        # deadlocking on a second independent file description.
        import fcntl
        import os

        lock = state / 'native-lifecycle.lock'
        with lock.open('w+b') as held:
            lock.chmod(0o600)
            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            old_dup = os.dup
            monkeypatch.setattr(prepare.os, 'dup', lambda fd: old_dup(held.fileno()) if fd == 8 else old_dup(fd))
            prepare.bind_external_deployment_authority(**kwargs, phase='pre-init', preinit=preinit, lifecycle_lock_fd=8)
            with lock.open('rb') as other:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    prepare.bind_external_deployment_authority(**kwargs, phase='pre-init', preinit=preinit)
    delivery = cfg / 'external-postgres-authority/postgresql.json'
    assert not delivery.exists()
    with pytest.raises(RuntimeError):
        prepare.bind_external_deployment_authority(**kwargs, phase='pre-init', preinit=preinit)
    if scenario.startswith('recheck-'):
        before = {path.name: path.read_bytes() for path in state.iterdir()}
        if scenario == 'recheck-db-drift':
            preinit['database']['system_identifier'] = '7450000000000000002'
        if scenario == 'recheck-provider-drift':
            witness.return_value = {**proof, 'container_id': 'a' * 64}
        if scenario == 'recheck-success':
            prepare.bind_external_deployment_authority(**kwargs, phase='recheck-pre-init', preinit=preinit)
        else:
            with pytest.raises(RuntimeError):
                prepare.bind_external_deployment_authority(**kwargs, phase='recheck-pre-init', preinit=preinit)
        assert before == {path.name: path.read_bytes() for path in state.iterdir()}
        assert not delivery.exists()
        binding.assert_called_once()
        return
    if scenario == 'provider-drift':
        witness.return_value = {**proof, 'container_id': 'a' * 64}
    elif scenario == 'storage-drift':
        (cfg / 'external-postgres-storage.input').write_text(_STORAGE_URL.replace('/baodb?', '/other?'))
    if scenario in ('provider-drift', 'storage-drift'):
        with pytest.raises(RuntimeError):
            prepare.bind_external_deployment_authority(**kwargs, phase='post-init')
        assert not delivery.exists()
        return
    prepare.bind_external_deployment_authority(**kwargs, phase='post-init')
    actual = json.loads(delivery.read_text())
    assert actual['schema'] == prepare.EXTERNAL_AUTHORITY_SCHEMA and actual['openbao_cluster_id'] == cluster
    assert actual['provider_binding'] == proof and actual['identities'] == _preinit_fixture()['identities']
    assert actual['application_image'] == app_image
    assert 'synthetic-storage' not in delivery.read_text()
    assert delivery.stat().st_mode & 0o777 == 0o444
    if scenario == 'already-delivered':
        with pytest.raises(RuntimeError):
            prepare.bind_external_deployment_authority(**kwargs, phase='post-init')
    if scenario.startswith('recovery-'):
        import fcntl
        import os
        from types import SimpleNamespace

        if scenario == 'recovery-restart':
            witness.return_value = {**proof, 'started_at': '2026-12-03T11:00:00Z'}
        if scenario == 'recovery-new-container':
            witness.return_value = {**proof, 'container_id': 'a' * 64}
        if scenario == 'recovery-authority-drift':
            delivery.chmod(0o600)
            delivery.write_text(json.dumps({**actual, 'openbao_cluster_id': 'other'}))
            delivery.chmod(0o444)
        if scenario == 'recovery-post-witness-drift':
            (state / 'external-postgres-provider-post-init.json').write_text('{}')
        # Synthetic UID override for the exact authority directory/file;
        # retain mode, type, hard-link and real lock-inode checks.
        original_lstat = Path.lstat

        def root_lstat(path, *args, **kwargs):
            info = original_lstat(path, *args, **kwargs)
            if path in (delivery, delivery.parent):
                return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_nlink=info.st_nlink)
            return info

        monkeypatch.setattr(Path, 'lstat', root_lstat)
        # Model a trusted host ancestry without changing /tmp
        # or weakening the actual canonical() implementation.
        import stat

        cfg.chmod(0o700)
        tmp_path.chmod(0o700)

        if scenario == 'recovery-parent-mode':
            cfg.chmod(0o770)

        original_stat = Path.stat
        parents = set(delivery.parent.parents)
        host_ancestors = set(tmp_path.parents)

        def root_stat(path, *args, **kwargs):
            info = original_stat(path, *args, **kwargs)

            if path not in parents:
                return info

            metadata = list(info)
            metadata[stat.ST_UID] = 0

            # Only ancestors outside the synthetic target represent
            # the trusted host filesystem. Preserve actual fixture modes.
            if path in host_ancestors:
                metadata[stat.ST_MODE] &= ~0o022

            return os.stat_result(metadata)

        monkeypatch.setattr(Path, 'stat', root_stat)
        snapshot = {path: path.read_bytes() for path in (*state.iterdir(), delivery)}
        with (state / 'native-lifecycle.lock').open('r+b') as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            old_dup = os.dup
            monkeypatch.setattr(prepare.os, 'dup', lambda fd: old_dup(held.fileno()) if fd == 8 else old_dup(fd))
            if scenario in ('recovery-same', 'recovery-restart'):
                prepare.bind_external_deployment_authority(**kwargs, phase='recheck-recovery', lifecycle_lock_fd=8)
            else:
                expected = {
                    'recovery-new-container': 'Recovery provider immutable witness differs',
                    'recovery-authority-drift': 'Committed recovery deployment authority differs',
                    'recovery-post-witness-drift': 'Committed recovery provider witness differs',
                    'recovery-no-lock': 'Recovery witness requires inherited lifecycle lock and committed authority',
                    'recovery-parent-mode': 'Unsafe host parent ownership or permissions',
                }[scenario]

                with pytest.raises(RuntimeError, match=expected):
                    prepare.bind_external_deployment_authority(
                        **kwargs,
                        phase='recheck-recovery',
                        lifecycle_lock_fd=None if scenario == 'recovery-no-lock' else 8,
                    )
        assert snapshot == {path: path.read_bytes() for path in (*state.iterdir(), delivery)}
        assert binding.call_count == 2


@pytest.mark.parametrize('scenario', ['valid', 'shared-password', 'unknown-file', 'ca-private-key', 'invalid-system'])
def test_external_host_preparation_imports_only_independent_custody(tmp_path, monkeypatch, scenario):
    from types import SimpleNamespace
    from unittest.mock import Mock

    custody = tmp_path / 'custody'
    custody.mkdir(mode=0o700)
    urls = [
        _STORAGE_URL.replace('bao_login:synthetic-storage', 'app_login:synthetic-runtime').replace(
            '/baodb?', '/appdb?'
        ),
        _STORAGE_URL.replace('bao_login:synthetic-storage', 'ddl_login:synthetic-migration').replace(
            '/baodb?', '/appdb?'
        ),
        _STORAGE_URL,
    ]
    if scenario == 'shared-password':
        urls[1] = urls[1].replace('synthetic-migration', 'synthetic-runtime')
    for name, value in zip(prepare.EXTERNAL_DB_FILES, urls, strict=True):
        (custody / name).write_text(value + '\n')
        (custody / name).chmod(0o600)
    (custody / prepare.EXTERNAL_SYSTEM_FILE).write_text(
        '0\n' if scenario == 'invalid-system' else '7450000000000000001\n'
    )
    ca = b'-----BEGIN CERTIFICATE-----\nsynthetic\n-----END CERTIFICATE-----\n'
    if scenario == 'ca-private-key':
        ca += b'-----BEGIN PRIVATE KEY-----\n'
    (custody / prepare.EXTERNAL_CA_FILE).write_bytes(ca)
    if scenario == 'unknown-file':
        (custody / 'postgres-admin.env').write_text('unexpected')
    monkeypatch.setattr(prepare, 'canonical', lambda path: None)
    monkeypatch.setattr(prepare, 'source_file', lambda path, **kwargs: path.read_bytes())
    real_lstat = Path.lstat

    def lstat(path, *args, **kwargs):
        info = real_lstat(path, *args, **kwargs)
        if path == custody:
            return SimpleNamespace(st_uid=0, st_mode=info.st_mode)
        return info

    monkeypatch.setattr(Path, 'lstat', lstat)
    verify_ca = Mock()
    monkeypatch.setattr(prepare, 'run', verify_ca)
    if scenario == 'valid':
        inputs, approved_ca = prepare.external_preparation_inputs(custody, _TARGET)
        assert approved_ca == ca
        assert set(inputs) == {*prepare.EXTERNAL_DB_FILES, prepare.EXTERNAL_SYSTEM_FILE}
        writes = Mock()
        monkeypatch.setattr(prepare, 'write', writes)
        cfg = tmp_path / 'target'
        prepare.write_external_postgres_inputs(
            cfg,
            _TARGET,
            inputs,
            approved_ca,
            app_owner=(1000, 1000),
            bao_owner=(100, 100),
            redis_password='independent-redis',
        )
        paths = {str(call.args[0].relative_to(cfg)) for call in writes.call_args_list}
        assert paths == {
            *prepare.EXTERNAL_DB_FILES,
            prepare.EXTERNAL_SYSTEM_FILE,
            'trust/postgres-ca.pem',
            'secret-store/tls/postgres-ca.pem',
            'secret-store.env',
        }
        env = next(call.args[1] for call in writes.call_args_list if call.args[0].name == 'secret-store.env')
        assert env == 'BAO_PG_CONNECTION_URL=' + _STORAGE_URL + '&application_name=' + _TARGET + '\n'
        verify_ca.assert_called_once()
    else:
        with pytest.raises(RuntimeError) as exc:
            prepare.external_preparation_inputs(custody, _TARGET)
        assert 'synthetic-runtime' not in str(exc.value)


@pytest.mark.parametrize(
    'scenario',
    [
        'v1',
        'v2',
        'unknown',
        'v2-missing-catalog',
        'v1-extra-catalog',
        'v2-catalog-drift',
        'v2-manifest-order',
        'v2-insecure-catalog',
    ],
)
def test_recovery_inputs_accept_exact_existing_checkpoint_versions(tmp_path, monkeypatch, scenario):
    import hashlib
    from types import SimpleNamespace

    checkpoint, custody = tmp_path / 'checkpoint', tmp_path / 'custody'
    checkpoint.mkdir(mode=0o700)
    custody.mkdir(mode=0o700)
    args = SimpleNamespace(
        checkpoint=str(checkpoint),
        custody_dir=str(custody),
        source='d' * 40,
        image='fixture/app@sha256:' + 'a' * 64,
        provider_image='fixture/openbao@sha256:' + 'b' * 64,
        postgres_image='fixture/postgres@sha256:' + 'c' * 64,
        redis_image='fixture/redis@sha256:' + 'e' * 64,
        target='kaori-app-destination',
        hostname='kaori.test.internal',
        admin_email='admin@test.internal',
    )
    application = b'KAORI_PUBLIC_BASE_URL=https://kaori.test.internal\nADMIN_EMAIL=admin@test.internal\n'
    runtime, redis = 'r' * 40, 's' * 40
    values = {
        'kaori.dump': b'fixture',
        'openbao.dump': b'fixture',
        'instance.tar': b'fixture',
        'source-project': b'kaori-app-source\n',
        'source-sha': (args.source + '\n').encode(),
        'app-image': (args.image + '\n').encode(),
        'provider-image': (args.provider_image + '\n').encode(),
        'postgres-image': (args.postgres_image + '\n').encode(),
        'redis-image': (args.redis_image + '\n').encode(),
        'cluster-id': b'12345678-1234-4234-9234-123456789abc\n',
        'startup-versions': ''.join(
            f'{scope}_OPENBAO_VERSION=1\n'
            for scope in (
                'FLASK',
                'INTEGRATION',
                'RESOLVER',
                'DATABASE',
                'REDIS',
            )
        ).encode(),
        'app-config.sha256': (hashlib.sha256(application).hexdigest() + '\n').encode(),
        'checkpoint-format': b'native-server-v2\n' if scenario.startswith('v2') else b'native-server-v1\n',
    }
    if scenario == 'unknown':
        values['checkpoint-format'] = b'native-server-v9\n'
    if scenario.startswith('v2') or scenario == 'v1-extra-catalog':
        values['archive-recovery-catalog.json'] = b'[]\n'
    if scenario == 'v2-missing-catalog':
        del values['archive-recovery-catalog.json']
    for name, value in values.items():
        path = checkpoint / name
        path.write_bytes(value)
        path.chmod(0o600)
    names = list(values)
    if scenario == 'v2-manifest-order':
        names.reverse()
    manifest = ''.join(f'{hashlib.sha256(values[name]).hexdigest()}  {name}\n' for name in names).encode()
    (checkpoint / 'SHA256SUMS').write_bytes(manifest)
    (checkpoint / 'SHA256SUMS').chmod(0o600)
    if scenario == 'v2-catalog-drift':
        (checkpoint / 'archive-recovery-catalog.json').write_bytes(b'[1]\n')
    if scenario == 'v2-insecure-catalog':
        (checkpoint / 'archive-recovery-catalog.json').chmod(0o644)
    for name, value in {
        'app.env': application,
        'postgres-runtime.input': f'KAORI_RUNTIME_PASSWORD={runtime}\n'.encode(),
        'redis.env': f'REDIS_PASSWORD={redis}\n'.encode(),
    }.items():
        (custody / name).write_bytes(value)
        (custody / name).chmod(0o600)
    # Synthetic ownership only; retain actual file type/mode and hash checks.
    monkeypatch.setattr(prepare, 'canonical', lambda path: None)
    real_lstat = Path.lstat
    real_stat = Path.stat

    def root_owned(info):
        return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_nlink=info.st_nlink, st_size=info.st_size)

    monkeypatch.setattr(Path, 'lstat', lambda path, *a, **kw: root_owned(real_lstat(path, *a, **kw)))
    monkeypatch.setattr(Path, 'stat', lambda path, *a, **kw: root_owned(real_stat(path, *a, **kw)))
    if scenario in ('v1', 'v2'):
        assert prepare.recovery_inputs(args) == (
            application.decode(),
            runtime,
            redis,
            hashlib.sha256(manifest).hexdigest(),
        )
    else:
        with pytest.raises(RuntimeError):
            prepare.recovery_inputs(args)


def _external_lineage_fixture():
    import hashlib
    import json

    source_project, target = 'kaori-app-original', 'kaori-app-recovered'
    source = 'd' * 40
    application = 'registry.invalid/kaori@sha256:' + 'a' * 64
    redis = 'registry.invalid/redis@sha256:' + 'b' * 64
    cluster = '11111111-1111-4111-8111-111111111111'
    database = {**_preinit_fixture(), 'target': source_project}
    target_db = {**database, 'target': target}
    original = {
        'schema': prepare.EXTERNAL_AUTHORITY_SCHEMA,
        **database,
        'openbao_cluster_id': cluster,
        'application_image': application,
        'provider_binding': {
            'target': source_project,
            'source': source,
            'provider_image': _PROVIDER_IMAGE,
            'container_id': 'c' * 64,
            'image_id': _IMAGE_ID,
            'config_sha256': 'e' * 64,
            'ca_sha256': 'f' * 64,
            'started_at': '2026-12-03T10:00:00Z',
        },
    }
    raw = json.dumps(original, sort_keys=True).encode()
    checkpoint = {
        'schema': prepare.EXTERNAL_CHECKPOINT_SCHEMA,
        'source_project': source_project,
        'source': source,
        'application_image': application,
        'provider_image': _PROVIDER_IMAGE,
        'redis_image': redis,
        'openbao_cluster_id': cluster,
        'authority_sha256': hashlib.sha256(raw).hexdigest(),
        'app_config_sha256': '1' * 64,
        'instance_sha256': '2' * 64,
        'startup_versions': dict.fromkeys(
            ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE', 'REDIS'),
            1,
        ),
        'certificate_fingerprints': ['3' * 64, '4' * 64],
        'pair_id': 'PAIR-1',
        'quiescence_id': 'FENCE-1',
        'backups': {
            'application': {'database': 'appdb', 'backup_id': 'BACKUP-APP', 'sha256': '5' * 64},
            'openbao': {'database': 'baodb', 'backup_id': 'BACKUP-BAO', 'sha256': '6' * 64},
        },
    }
    restore = {
        'schema': prepare.EXTERNAL_RESTORE_SCHEMA,
        'checkpoint_sha256': '',
        'pair_id': 'PAIR-1',
        'quiescence_id': 'FENCE-1',
        'target_database': target_db,
        'openbao_cluster_id': cluster,
        'dba_change_ref': 'CHG-1',
        'source_write_fence_ref': 'FENCE-DBA-1',
        'restores': {key: {**value, 'restore_id': 'RESTORE-' + key} for key, value in checkpoint['backups'].items()},
    }
    kwargs = dict(
        source_project=source_project,
        target=target,
        source=source,
        application_image=application,
        provider_image=_PROVIDER_IMAGE,
        redis_image=redis,
        target_database=target_db,
        target_ca_sha256='f' * 64,
    )
    return checkpoint, restore, raw, kwargs


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'same-target',
        'checkpoint-hash',
        'source-authority-hash',
        'source-drift',
        'unknown-schema',
        'cluster-drift',
        'boolean-version',
        'missing-version',
        'duplicate-leaf',
        'missing-backup',
        'same-backup',
        'backup-database-drift',
        'pair-drift',
        'quiescence-drift',
        'restore-artifact-drift',
        'missing-restore',
        'same-restore',
        'missing-fence-ref',
        'target-system-drift',
        'target-role-drift',
        'target-ca-drift',
        'secret-field',
        'duplicate-json',
    ],
)
def test_external_recovery_lineage_requires_exact_paired_dba_metadata(scenario):
    import copy
    import hashlib
    import json

    checkpoint, restore, original, kwargs = _external_lineage_fixture()
    if scenario == 'same-target':
        kwargs['target'] = kwargs['source_project']
    elif scenario == 'source-authority-hash':
        checkpoint['authority_sha256'] = '0' * 64
    elif scenario == 'source-drift':
        checkpoint['source'] = '0' * 40
    elif scenario == 'unknown-schema':
        checkpoint['schema'] = 'unknown'
    elif scenario == 'cluster-drift':
        restore['openbao_cluster_id'] = '11111111-1111-4111-8111-111111111112'
    elif scenario == 'boolean-version':
        checkpoint['startup_versions']['DATABASE'] = True
    elif scenario == 'missing-version':
        del checkpoint['startup_versions']['REDIS']
    elif scenario == 'duplicate-leaf':
        checkpoint['certificate_fingerprints'][1] = checkpoint['certificate_fingerprints'][0]
    elif scenario == 'missing-backup':
        del checkpoint['backups']['openbao']
    elif scenario == 'same-backup':
        checkpoint['backups']['openbao']['backup_id'] = checkpoint['backups']['application']['backup_id']
    elif scenario == 'backup-database-drift':
        checkpoint['backups']['openbao']['database'] = 'appdb'
    elif scenario == 'pair-drift':
        restore['pair_id'] = 'PAIR-2'
    elif scenario == 'quiescence-drift':
        restore['quiescence_id'] = 'FENCE-2'
    elif scenario == 'restore-artifact-drift':
        restore['restores']['application']['sha256'] = '0' * 64
    elif scenario == 'missing-restore':
        del restore['restores']['openbao']
    elif scenario == 'same-restore':
        restore['restores']['openbao']['restore_id'] = restore['restores']['application']['restore_id']
    elif scenario == 'missing-fence-ref':
        restore['source_write_fence_ref'] = ''
    elif scenario in ('target-system-drift', 'target-role-drift'):
        new_db = copy.deepcopy(kwargs['target_database'])
        if scenario == 'target-system-drift':
            new_db['system_identifier'] = '7450000000000000002'
        else:
            new_db['identities'][0][3] = 'other-login'
        kwargs['target_database'] = restore['target_database'] = new_db
    elif scenario == 'target-ca-drift':
        kwargs['target_ca_sha256'] = '0' * 64
    elif scenario == 'secret-field':
        restore['password'] = 'synthetic-secret'
    raw = json.dumps(checkpoint, sort_keys=True).encode()
    if scenario == 'duplicate-json':
        raw = b'{"schema":"duplicate",' + raw[1:]
    digest = hashlib.sha256(raw).hexdigest()
    restore['checkpoint_sha256'] = digest
    kwargs['checkpoint_sha256'] = '0' * 64 if scenario == 'checkpoint-hash' else digest
    restored = json.dumps(restore, sort_keys=True).encode()
    if scenario == 'valid':
        result = prepare.qualify_external_recovery_lineage(raw, restored, original, **kwargs)
        assert result['checkpoint_sha256'] == digest
        assert result['dba_restore_sha256'] == hashlib.sha256(restored).hexdigest()
        assert result['target_database'] == kwargs['target_database']
        assert result['certificate_fingerprints'] == checkpoint['certificate_fingerprints']
    else:
        with pytest.raises(RuntimeError) as exc:
            prepare.qualify_external_recovery_lineage(raw, restored, original, **kwargs)
        assert 'synthetic-secret' not in str(exc.value)


@pytest.mark.parametrize('scenario', ['valid', 'wrong-fd', 'wrong-inode', 'insecure-lock', 'symlink'])
def test_borrow_recovery_lock_requires_exact_existing_private_inode(tmp_path, monkeypatch, scenario):
    import os
    from contextlib import ExitStack
    from types import SimpleNamespace

    lock = tmp_path / 'native-lifecycle.lock'
    other = tmp_path / 'other'
    other.touch(mode=0o600)
    if scenario == 'symlink':
        lock.symlink_to(other)
    else:
        lock.touch(mode=0o644 if scenario == 'insecure-lock' else 0o600)
        lock.chmod(0o644 if scenario == 'insecure-lock' else 0o600)
    monkeypatch.setattr(
        prepare,
        'canonical',
        lambda path: prepare.require(
            path.resolve() == path,
            'Noncanonical path',
        ),
    )
    actual_fstat = os.fstat

    def root_owned(fd):
        info = actual_fstat(fd)
        return SimpleNamespace(
            st_mode=info.st_mode, st_uid=0, st_nlink=info.st_nlink, st_dev=info.st_dev, st_ino=info.st_ino
        )

    monkeypatch.setattr(prepare.os, 'fstat', root_owned)
    with (other if scenario == 'wrong-inode' else lock).open('r+b') as handle, ExitStack() as stack:
        fd = -1 if scenario == 'wrong-fd' else handle.fileno()
        if scenario == 'valid':
            prepare._borrow_recovery_lock(stack, tmp_path, fd)
        else:
            with pytest.raises((RuntimeError, OSError)):
                prepare._borrow_recovery_lock(stack, tmp_path, fd)


def test_external_cross_target_witness_is_read_only_and_undispatched():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    witness = source.split('def inspect_external_recovery_binding(', 1)[1].split(
        'def bind_external_deployment_authority(',
        1,
    )[0]
    steps = (
        '_borrow_recovery_lock(stack, state',
        '_borrow_recovery_lock(stack, original_state',
        '_recovery_host_prepared',
        'qualify_external_recovery_lineage',
        'host-recovery-intent',
        'native-recovery-fence',
        'external-postgres-bootstrap-qualified',
        'Original source is not fully stopped',
        'Recovery target infrastructure inventory differs',
        'inspect_external_provider_binding(',
        '_external_provider_status',
        'Recovery provider or writer inventory changed',
        'External recovery evidence changed',
        "return {'lineage': lineage",
    )
    positions = [witness.index(step) for step in steps]
    # The target denylist mentions the fence and qualification receipt
    # before the exact protected receipt read; inspect the specific reads.
    assert positions[:4] == sorted(positions[:4])
    assert (
        witness.index("source_file(state / 'host-recovery-intent'")
        < witness.index("source_file(original_state / 'native-recovery-fence'")
        < witness.index('Original source is not fully stopped')
    )
    assert positions[7:] == sorted(positions[7:])
    for forbidden in (
        'write(',
        'directory(',
        'docker compose up',
        'operator init',
        'record_external_provider_binding(',
    ):
        assert forbidden not in witness
    assert 'inspect_external_recovery_binding' not in source.split('def main()', 1)[1]
    assert 'inspect_external_recovery_binding' not in (ROOT / 'deploy/server/native-lifecycle.sh').read_text()


@pytest.mark.parametrize('scenario', ['valid', 'bundled', 'image-drift', 'path-drift', 'duplicate-key', 'wrong-target'])
def test_external_recovery_profile_matches_existing_lifecycle_hash(tmp_path, monkeypatch, scenario):
    import hashlib
    import subprocess

    cfg, state = tmp_path / 'cfg', tmp_path / 'state'
    cfg.mkdir()
    state.mkdir()
    target = 'kaori-app-recovered'
    redis = 'registry.invalid/redis@sha256:' + 'a' * 64
    paths = (cfg / 'deploy.env', cfg / 'app.env', cfg / 'native-startup.env', state / 'candidate-release.env')
    env = {
        'KAORI_SERVER_SECRET_MODE': 'native-candidate',
        'KAORI_POSTGRES_DEPLOYMENT_PROFILE': 'external',
        'KAORI_COMPOSE_PROJECT': target,
        'KAORI_NETWORK_NAME': target,
        'KAORI_STATE_DIR': str(state),
        'KAORI_DEPLOY_ENV_FILE': str(paths[0]),
        'KAORI_APP_ENV_FILE': str(paths[1]),
        'KAORI_NATIVE_STARTUP_ENV_FILE': str(paths[2]),
        'KAORI_SECRET_STORE_IMAGE': _PROVIDER_IMAGE,
        'KAORI_REDIS_IMAGE': redis,
        'KAORI_BUNDLED_FRESH_BOOTSTRAP': 'false',
        'KAORI_BUNDLED_SCHEMA_CUTOVER': 'false',
    }
    if scenario == 'bundled':
        env['KAORI_POSTGRES_IMAGE'] = 'unexpected'
    elif scenario == 'image-drift':
        env['KAORI_REDIS_IMAGE'] = 'unexpected'
    elif scenario == 'path-drift':
        env['KAORI_STATE_DIR'] = '/other'
    elif scenario == 'wrong-target':
        env['KAORI_COMPOSE_PROJECT'] = 'kaori-app-other'
    paths[0].write_text(
        prepare.env_text(env) + ('KAORI_COMPOSE_PROJECT=kaori-app-recovered\n' if scenario == 'duplicate-key' else '')
    )
    for path in paths[1:]:
        path.write_text('synthetic\n')
    monkeypatch.setattr(prepare, 'source_file', lambda path, **kw: path.read_bytes())
    if scenario == 'valid':
        manifest = subprocess.check_output(['sha256sum', *(str(path) for path in paths)])
        assert prepare._external_recovery_profile(cfg, state, target, _PROVIDER_IMAGE, redis) == (
            hashlib.sha256(manifest).hexdigest()
        )
    else:
        with pytest.raises(RuntimeError):
            prepare._external_recovery_profile(cfg, state, target, _PROVIDER_IMAGE, redis)


@pytest.mark.parametrize('scenario', ['valid', 'traversal', 'symlink-member', 'insecure'])
def test_external_instance_archive_digest_rejects_unsafe_payload(tmp_path, monkeypatch, scenario):
    import hashlib
    import io
    import tarfile

    archive = tmp_path / 'instance.tar'
    with tarfile.open(archive, 'w') as handle:
        member = tarfile.TarInfo('../outside' if scenario == 'traversal' else 'instance/value')
        if scenario == 'symlink-member':
            member.type = tarfile.SYMTYPE
            member.linkname = '/outside'
            handle.addfile(member)
        else:
            member.size = 4
            handle.addfile(member, io.BytesIO(b'test'))
    archive.chmod(0o644 if scenario == 'insecure' else 0o600)
    monkeypatch.setattr(prepare, 'canonical', lambda path: None)
    from types import SimpleNamespace

    real_fstat = prepare.os.fstat

    def root_owned(fd):
        info = real_fstat(fd)
        return SimpleNamespace(
            st_mode=info.st_mode,
            st_uid=0,
            st_nlink=info.st_nlink,
            st_size=info.st_size,
            st_mtime_ns=info.st_mtime_ns,
            st_ctime_ns=info.st_ctime_ns,
        )

    monkeypatch.setattr(prepare.os, 'fstat', root_owned)
    if scenario == 'valid':
        assert prepare.external_instance_archive_digest(archive) == hashlib.sha256(archive.read_bytes()).hexdigest()
    else:
        with pytest.raises(RuntimeError):
            prepare.external_instance_archive_digest(archive)


def test_external_recovery_preparation_uses_existing_writer_without_public_dispatch():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    wrapper = source.split('def prepare_external_recovery_candidate(', 1)[1].split('def prepare(', 1)[0]
    assert wrapper.index('_borrow_recovery_lock') < wrapper.index('prepare(args, external_recovery=')
    assert 'source_lock_fd == 9' in wrapper
    preparation = source.split('def prepare(args:', 1)[1].split('def main()', 1)[0]
    steps = (
        'external_recovery_preparation_inputs(',
        'len(set(replacement_fingerprints',
        "require(input('Confirmation: ') == expected, 'Target not confirmed')",
        'directory(cfg)',
        'write_external_postgres_inputs',
        "write(state / 'deploy-state/host-recovery-intent'",
        "write(state / 'deploy-state/external-postgres-dba-restore.json'",
        "(state / 'deploy-state/host-prepare-pending').unlink()",
    )
    positions = [preparation.index(step) for step in steps]
    assert positions == sorted(positions)
    assert 'prepare_external_recovery_candidate' not in source.split('def main()', 1)[1]


@pytest.mark.parametrize(
    'scenario',
    [
        'matching',
        'reordered',
        'missing',
        'extra',
        'changed',
        'scheduler-replay',
        'duplicate',
        'traversal',
        'symlink',
        'wrong-digest',
        'file-parent',
    ],
)
def test_external_instance_restore_requires_exact_payload(tmp_path, monkeypatch, scenario):
    import hashlib
    import io
    import tarfile
    from types import SimpleNamespace

    def archive(entries):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w') as handle:
            for name, content in entries:
                member = tarfile.TarInfo(name)
                if content is None:
                    member.type = tarfile.DIRTYPE
                    handle.addfile(member)
                elif content == b'SYMLINK':
                    member.type = tarfile.SYMTYPE
                    member.linkname = '/outside'
                    handle.addfile(member)
                else:
                    member.size = len(content)
                    handle.addfile(member, io.BytesIO(content))
        buffer.seek(0)
        return buffer

    original = [
        ('.', None),
        ('reports', None),
        ('reports/result', b'original'),
        ('celery-beat', None),
        ('celery-beat/schedule', b'old'),
    ]
    observed = [('.', None), ('reports', None), ('reports/result', b'original')]
    if scenario == 'reordered':
        observed.reverse()
    elif scenario == 'missing':
        observed.pop()
    elif scenario == 'extra':
        observed.append(('extra', b'extra'))
    elif scenario == 'changed':
        observed[-1] = ('reports/result', b'modified')
    elif scenario == 'scheduler-replay':
        observed.append(('celery-beat/schedule', b'old'))
    elif scenario == 'duplicate':
        observed.append(('./reports/result', b'original'))
    elif scenario == 'traversal':
        observed.append(('../outside', b'bad'))
    elif scenario == 'symlink':
        observed.append(('link', b'SYMLINK'))
    elif scenario == 'file-parent':
        original.append(('reports/result/child', b'bad'))
        observed.append(('reports/result/child', b'bad'))
    source_archive = tmp_path / 'instance.tar'
    source_archive.write_bytes(archive(original).getvalue())
    source_archive.chmod(0o600)
    monkeypatch.setattr(prepare, 'canonical', lambda path: None)
    real_fstat = prepare.os.fstat

    def root_owned(fd):
        info = real_fstat(fd)
        return SimpleNamespace(
            st_mode=info.st_mode,
            st_uid=0,
            st_nlink=info.st_nlink,
            st_size=info.st_size,
            st_mtime_ns=info.st_mtime_ns,
            st_ctime_ns=info.st_ctime_ns,
        )

    monkeypatch.setattr(prepare.os, 'fstat', root_owned)
    digest = hashlib.sha256(source_archive.read_bytes()).hexdigest()
    if scenario == 'wrong-digest':
        digest = '0' * 64
    if scenario in ('matching', 'reordered'):
        prepare.verify_external_instance_archive_contents(source_archive, archive(observed), digest)
    else:
        with pytest.raises(RuntimeError):
            prepare.verify_external_instance_archive_contents(source_archive, archive(observed), digest)


def test_external_instance_readback_remains_undispatched_and_read_only():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    reader = source.split('def verify_external_instance_restore_candidate(', 1)[1].split(
        'def _external_instance_attempt_bytes(',
        1,
    )[0]
    steps = (
        '_borrow_recovery_lock(stack, state',
        '_borrow_recovery_lock(stack, original_state',
        'witness = recovery_witness()',
        'original_volume = volume_binding()',
        'tempfile.TemporaryFile',
        'verify_external_instance_archive_contents(',
        'volume_binding() == original_volume',
        'return witness',
    )
    positions = [reader.index(step) for step in steps]
    assert positions == sorted(positions)
    assert 'target=/data,readonly' in reader and "'--network', 'none'" in reader
    assert 'verify_external_instance_restore_candidate' not in source.split('def main()', 1)[1]
    assert 'write(' not in reader and 'directory(' not in reader


@pytest.mark.parametrize(
    'scenario',
    [
        'attempt',
        'complete',
        'existing-attempt',
        'existing-volume',
        'existing-complete',
        'missing-attempt',
        'different-attempt',
        'payload-failure',
        'witness-drift',
    ],
)
def test_external_instance_restore_receipt_boundary(tmp_path, monkeypatch, scenario):
    cfg, state, original = (tmp_path / name for name in ('cfg', 'state', 'original'))
    for path in (cfg, state, original):
        path.mkdir()
    target = 'kaori-app-target'
    source_project = 'kaori-app-source'
    witness = {'lineage': {'instance_sha256': 'a' * 64}, 'target_profile_sha256': 'b' * 64}
    expected = prepare._external_instance_attempt_bytes(witness)
    attempt = state / 'external-postgres-instance-restore-attempted.json'
    complete = state / 'external-postgres-instance-restored.json'
    phase = (
        'attempt' if scenario in ('attempt', 'existing-attempt', 'existing-volume', 'existing-complete') else 'complete'
    )
    if scenario in ('existing-attempt', 'complete', 'payload-failure', 'witness-drift'):
        attempt.write_bytes(expected)
    elif scenario == 'different-attempt':
        attempt.write_bytes(b'different')
    elif scenario == 'existing-complete':
        complete.write_bytes(b'existing')
    (cfg / 'deploy.env').write_text(f'KAORI_INSTANCE_VOLUME={target}-instance\n')
    monkeypatch.setattr(prepare, 'local_docker', lambda: None)
    monkeypatch.setattr(
        prepare, '_external_authority_state', lambda project: (cfg, state if project == target else original)
    )
    monkeypatch.setattr(prepare, '_borrow_recovery_lock', lambda *args: None)
    monkeypatch.setattr(prepare, 'source_file', lambda path, private=False: path.read_bytes())
    monkeypatch.setattr(prepare, '_recovery_host_prepared', lambda *args: {'application_uid': 100})
    monkeypatch.setattr(prepare, 'image_user', lambda image: (100, 100))
    monkeypatch.setattr(
        prepare,
        'run',
        lambda *args: (
            (f'{target}-instance' if scenario == 'existing-volume' else '') if args[1] == 'volume' else 'c' * 40
        ),
    )
    observations = []

    def inspect(**kwargs):
        observations.append(kwargs)
        if scenario == 'witness-drift' and len(observations) > 1:
            return witness | {'target_profile_sha256': 'd' * 64}
        return witness.copy()

    def verify(**kwargs):
        if scenario == 'payload-failure':
            raise RuntimeError('payload differs')
        return witness | {'instance_volume_sha256': 'e' * 64}

    monkeypatch.setattr(prepare, 'inspect_external_recovery_binding', inspect)
    monkeypatch.setattr(prepare, 'verify_external_instance_restore_candidate', verify)

    # The real exclusive writer uses root ownership; preserve O_EXCL in this synthetic fixture.
    def write(path, content):
        with path.open('xb') as handle:
            handle.write(content)

    monkeypatch.setattr(prepare, 'write', write)
    args = dict(
        phase=phase,
        source_project=source_project,
        target=target,
        source='c' * 40,
        application_image='app',
        provider_image='provider',
        redis_image='redis',
        checkpoint_sha256='f' * 64,
        lifecycle_lock_fd=8,
        source_lock_fd=9,
    )
    if scenario in ('attempt', 'complete'):
        prepare.external_instance_restore_phase(**args)
        assert attempt.read_bytes() == expected
        assert complete.exists() == (scenario == 'complete')
        if scenario == 'complete':
            assert complete.read_bytes() == prepare._external_instance_attempt_bytes(
                witness | {'instance_volume_sha256': 'e' * 64},
            )
    else:
        with pytest.raises((RuntimeError, OSError)):
            prepare.external_instance_restore_phase(**args)
        if scenario == 'existing-complete':
            assert complete.read_bytes() == b'existing'
        else:
            assert not complete.exists()


def test_external_instance_permission_probe_uses_pinned_nonroot_identity(monkeypatch):
    from types import SimpleNamespace

    commands = []

    def invoke(args, **kwargs):
        commands.append(args)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(prepare.subprocess, 'run', invoke)
    with pytest.raises(RuntimeError, match='ownership or effective access'):
        prepare.verify_external_instance_permissions('kaori-app-target-instance', 'pinned-image', 100, 101)
    command = commands[0]
    assert 'type=volume,source=kaori-app-target-instance,target=/app/instance,volume-nocopy' in command
    assert command[-2:] == ['100', '101']
    assert '--read-only' in command and '--network' in command
    assert 'os.access' in command[-3] and 'path.lstat()' in command[-3]


@pytest.mark.parametrize('scenario', ['valid', 'attempt-drift', 'restored-drift', 'missing-volume'])
def test_external_recovery_authority_binds_exact_instance_receipts(scenario):
    import hashlib
    import json

    witness = {
        'lineage': {
            'target_database': {
                'target': 'kaori-app-target',
                'system_identifier': '7450000000000000001',
                'identities': [['db.invalid', 5432, 'appdb', 'runtime', '/ca']],
            },
            'openbao_cluster_id': '12345678-1234-4234-9234-123456789abc',
            'source_project': 'kaori-app-original',
            'checkpoint_sha256': 'a' * 64,
            'dba_restore_sha256': 'b' * 64,
        },
        'provider_binding': {'target': 'kaori-app-target'},
        'application_image': 'image',
        'target_profile_sha256': 'c' * 64,
        'instance_volume_sha256': 'd' * 64,
    }
    attempt = prepare._external_instance_attempt_bytes(
        {key: value for key, value in witness.items() if key != 'instance_volume_sha256'}
    )
    restored = prepare._external_instance_attempt_bytes(witness)
    if scenario == 'attempt-drift':
        attempt += b' '
    elif scenario == 'restored-drift':
        restored += b' '
    elif scenario == 'missing-volume':
        del witness['instance_volume_sha256']
    if scenario == 'valid':
        authority = json.loads(prepare.external_recovery_authority_candidate(witness, attempt, restored))
        assert authority['schema'] == prepare.EXTERNAL_RECOVERY_AUTHORITY_SCHEMA
        assert authority['recovery_binding']['instance_receipt_sha256'] == hashlib.sha256(restored).hexdigest()
        assert authority['recovery_binding']['dba_restore_sha256'] == 'b' * 64
        assert authority['recovery_binding']['instance_volume_sha256'] == 'd' * 64
    else:
        with pytest.raises((RuntimeError, KeyError)):
            prepare.external_recovery_authority_candidate(witness, attempt, restored)


@pytest.mark.parametrize(
    'scenario',
    [
        'candidate',
        'publish',
        'wrong-digest',
        'existing-pending',
        'existing-delivery',
        'receipt-drift',
    ],
)
def test_external_recovery_authority_publication_requires_exact_sql_evidence(tmp_path, monkeypatch, scenario):
    import hashlib
    import json

    cfg, state, original = (tmp_path / name for name in ('cfg', 'state', 'original'))
    for path in (cfg, state, original):
        path.mkdir()
    target = 'kaori-app-target'
    delivery = cfg / 'external-postgres-authority'
    pending = state / 'external-postgres-recovery-authority-pending.json'
    witness = {
        'lineage': {
            'target_database': {
                'target': target,
                'system_identifier': '7450000000000000001',
                'identities': [['db.invalid', 5432, 'appdb', 'runtime', '/ca']],
            },
            'openbao_cluster_id': '12345678-1234-4234-9234-123456789abc',
            'source_project': 'kaori-app-original',
            'checkpoint_sha256': 'a' * 64,
            'dba_restore_sha256': 'b' * 64,
        },
        'provider_binding': {'target': target},
        'application_image': 'image',
        'target_profile_sha256': 'c' * 64,
        'instance_volume_sha256': 'd' * 64,
    }
    attempt = prepare._external_instance_attempt_bytes(
        {key: value for key, value in witness.items() if key != 'instance_volume_sha256'}
    )
    restored = prepare._external_instance_attempt_bytes(witness)
    raw = prepare.external_recovery_authority_candidate(witness, attempt, restored)
    (state / 'external-postgres-instance-restore-attempted.json').write_bytes(attempt)
    (state / 'external-postgres-instance-restored.json').write_bytes(
        restored + b' ' if scenario == 'receipt-drift' else restored,
    )
    if scenario == 'existing-pending':
        pending.write_bytes(b'existing')
    if scenario == 'existing-delivery':
        delivery.mkdir()
        (delivery / 'postgresql.json').write_bytes(b'existing')
    monkeypatch.setattr(prepare, 'local_docker', lambda: None)
    monkeypatch.setattr(
        prepare, '_external_authority_state', lambda project: (cfg, state if project == target else original)
    )
    monkeypatch.setattr(prepare, '_borrow_recovery_lock', lambda *args: None)
    monkeypatch.setattr(prepare, 'source_file', lambda path, private=False: path.read_bytes())
    monkeypatch.setattr(prepare, 'verify_external_instance_restore_candidate', lambda **kwargs: witness)

    def write(path, content, mode=0o600):
        with path.open('xb') as handle:
            handle.write(content.encode() if isinstance(content, str) else content)
        path.chmod(mode)

    monkeypatch.setattr(prepare, 'write', write)
    monkeypatch.setattr(prepare, 'directory', lambda path, mode: path.mkdir(mode=mode))
    digest = hashlib.sha256(raw).hexdigest()
    args = dict(
        phase='candidate' if scenario == 'candidate' else 'publish',
        source_project='kaori-app-original',
        target=target,
        source='a' * 40,
        application_image='image',
        provider_image='provider',
        redis_image='redis',
        checkpoint_sha256='a' * 64,
        lifecycle_lock_fd=8,
        source_lock_fd=9,
        sql_evidence=b''
        if scenario == 'candidate'
        else ('EXTERNAL_POSTGRES_RECOVERY_SQL_SHA256=' + ('0' * 64 if scenario == 'wrong-digest' else digest)).encode(
            'ascii'
        ),
    )
    if scenario == 'candidate':
        assert prepare.external_recovery_authority_phase(**args) == raw
        assert not pending.exists() and not delivery.exists()
    elif scenario == 'publish':
        assert prepare.external_recovery_authority_phase(**args) == b''
        assert json.loads(pending.read_bytes()) == {'authority_sha256': digest}
        assert (delivery / 'postgresql.json').read_bytes() == raw
        assert (delivery / 'postgresql.json').stat().st_mode & 0o777 == 0o444
    else:
        with pytest.raises((RuntimeError, OSError)):
            prepare.external_recovery_authority_phase(**args)
        if scenario == 'existing-pending':
            assert pending.read_bytes() == b'existing'
        else:
            assert not pending.exists()
        if scenario == 'existing-delivery':
            assert (delivery / 'postgresql.json').read_bytes() == b'existing'
        else:
            assert not delivery.exists()


def test_external_material_recovery_receipts_bind_committed_authority():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    phase = source.split('def external_material_recovery_phase(', 1)[1].split(
        'def external_certificate_recovery_phase(',
        1,
    )[0]
    assert 'committed=True' in phase
    assert phase.index('verify_committed_external_recovery_authority') < phase.index('write(attempt, receipt)')
    assert phase.index('source_file(attempt, private=True) == receipt') < phase.index('write(completed, receipt)')
    assert 'not os.path.lexists(completed)' in phase
    assert 'os.fsync(fd)' in phase


def test_external_certificate_receipt_requires_completed_material_and_distinct_leaves():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    phase = source.split('def external_certificate_recovery_phase(', 1)[1].split(
        'def commit_external_paired_checkpoint(',
        1,
    )[0]
    assert phase.index("phase='verify'") < phase.index('write(attempt, receipt)')
    assert 'len(set(original + replacement)) == 4' in phase
    assert 'material_receipt_sha256' in phase
    assert phase.index('source_file(attempt, private=True) == receipt') < phase.index('write(complete, receipt)')
    assert phase.index('source_file(complete, private=True) == receipt') < phase.index('write(proxy, receipt)')
    assert 'os.fsync(fd)' in phase


@pytest.mark.parametrize(
    'scenario',
    [
        'plan',
        'attempt',
        'complete',
        'proxy-verified',
        'same-leaf',
        'missing-material',
        'wrong-checkpoint',
        'missing-attempt',
        'missing-complete',
    ],
)
def test_external_certificate_recovery_phase_receipt_boundary(tmp_path, monkeypatch, scenario):
    import hashlib
    import json

    cfg, state, original_state = (tmp_path / name for name in ('cfg', 'state', 'source'))
    for path in (cfg, state, original_state):
        path.mkdir()
    previous = ['a' * 64, 'b' * 64]
    replacement = ['c' * 64, 'd' * 64]
    checkpoint = json.dumps({'certificate_fingerprints': previous}).encode()
    (original_state / 'external-postgres-paired-checkpoint.json').write_bytes(checkpoint)
    material = b'qualified material receipt'
    (state / 'external-postgres-material-recovered.json').write_bytes(material)
    digest = 'e' * 64
    receipt = (
        json.dumps(
            {
                'authority_sha256': digest,
                'material_receipt_sha256': hashlib.sha256(material).hexdigest(),
                'original_fingerprints': previous,
                'replacement_fingerprints': replacement,
            },
            sort_keys=True,
        )
        + '\n'
    ).encode()
    attempt = state / 'external-postgres-certificates-attempted.json'
    complete = state / 'external-postgres-certificates-replaced.json'
    proxy = state / 'external-postgres-proxy-verified.json'
    if scenario in ('complete', 'proxy-verified', 'missing-complete'):
        attempt.write_bytes(receipt)
    if scenario == 'proxy-verified':
        complete.write_bytes(receipt)
    monkeypatch.setattr(
        prepare,
        '_external_authority_state',
        lambda project: (cfg, state if project == 'kaori-app-target' else original_state),
    )
    monkeypatch.setattr(prepare, '_borrow_recovery_lock', lambda *args: None)

    def material_phase(**kwargs):
        assert kwargs['phase'] == 'verify'
        if scenario == 'missing-material':
            raise RuntimeError('material not qualified')
        return digest

    monkeypatch.setattr(prepare, 'external_material_recovery_phase', material_phase)
    monkeypatch.setattr(prepare, 'source_file', lambda path, private=False: path.read_bytes())
    monkeypatch.setattr(prepare, '_unique_json', json.loads)
    monkeypatch.setattr(prepare, '_recovery_host_prepared', lambda *args: {'provider_user': '100:100'})
    monkeypatch.setattr(prepare, '_provider_public_file', lambda *args, **kwargs: b'public leaf')
    monkeypatch.setattr(
        prepare, 'run', lambda *args: 'SHA256=' + (replacement[0] if '/checkpoint/' in args[3] else replacement[1])
    )

    def write(path, content):
        with path.open('xb') as handle:
            handle.write(content)

    monkeypatch.setattr(prepare, 'write', write)
    phase = (
        scenario
        if scenario in ('plan', 'attempt', 'complete', 'proxy-verified')
        else (
            'complete'
            if scenario == 'missing-attempt'
            else 'proxy-verified'
            if scenario == 'missing-complete'
            else 'attempt'
        )
    )
    args = dict(
        phase=phase,
        source_project='kaori-app-original',
        target='kaori-app-target',
        source='f' * 40,
        application_image='app',
        provider_image='provider',
        redis_image='redis',
        checkpoint_sha256='0' * 64 if scenario == 'wrong-checkpoint' else hashlib.sha256(checkpoint).hexdigest(),
        lifecycle_lock_fd=8,
        source_lock_fd=9,
        replacement=[previous[0], replacement[1]] if scenario == 'same-leaf' else replacement,
    )
    if scenario in ('plan', 'attempt', 'complete', 'proxy-verified'):
        assert prepare.external_certificate_recovery_phase(**args) == ' '.join(previous + replacement)
        assert attempt.exists() == (scenario != 'plan')
        assert complete.exists() == (scenario in ('complete', 'proxy-verified'))
        assert proxy.exists() == (scenario == 'proxy-verified')
        for path in (attempt, complete, proxy):
            if path.exists():
                assert path.read_bytes() == receipt
    else:
        with pytest.raises((RuntimeError, OSError)):
            prepare.external_certificate_recovery_phase(**args)
        assert not proxy.exists() and not complete.exists()


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'same-start',
        'earlier-start',
        'container-drift',
        'image-drift',
        'config-drift',
        'ca-drift',
        'invalid-time',
        'extra-field',
    ],
)
def test_external_restart_binding_requires_same_provider_and_later_start(scenario):
    before = {
        'target': 'kaori-app-target',
        'container_id': 'a' * 64,
        'image_id': 'sha256:' + 'b' * 64,
        'provider_image': 'registry.invalid/openbao@sha256:' + 'c' * 64,
        'source': 'd' * 40,
        'config_sha256': 'e' * 64,
        'ca_sha256': 'f' * 64,
        'started_at': '2026-12-03T10:00:00.123456789Z',
    }
    after = before | {'started_at': '2026-12-03T10:01:00.987654321Z'}
    changes = {
        'same-start': ('started_at', before['started_at']),
        'earlier-start': ('started_at', '2026-12-03T09:00:00Z'),
        'container-drift': ('container_id', '0' * 64),
        'image-drift': ('image_id', 'sha256:' + '0' * 64),
        'config-drift': ('config_sha256', '0' * 64),
        'ca-drift': ('ca_sha256', '0' * 64),
        'invalid-time': ('started_at', 'not-a-time'),
        'extra-field': ('unexpected', 'unexpected'),
    }
    if scenario == 'valid':
        prepare.qualify_external_restart_binding(before, after)
    else:
        key, value = changes[scenario]
        after[key] = value
        with pytest.raises(RuntimeError):
            prepare.qualify_external_restart_binding(before, after)


@pytest.mark.parametrize(
    'scenario', ['valid', 'missing-attempt', 'missing-complete', 'wrong-certificate', 'fixture-marker']
)
def test_external_negative_receipt_rejects_unbound_or_disposable_evidence(tmp_path, monkeypatch, scenario):
    import hashlib

    certificate = b'exact replacement receipt'
    receipt = prepare._external_instance_attempt_bytes(
        {
            'certificate_receipt_sha256': hashlib.sha256(certificate).hexdigest(),
            'proof': 'original-leaf-valid-before-and-denied-after-v1',
        }
    )
    (tmp_path / 'external-postgres-certificates-replaced.json').write_bytes(
        b'drift' if scenario == 'wrong-certificate' else certificate,
    )
    if scenario != 'missing-attempt':
        (tmp_path / 'external-postgres-negative-credentials-attempted.json').write_bytes(receipt)
    if scenario != 'missing-complete':
        (tmp_path / 'external-postgres-negative-credentials-verified.json').write_bytes(
            b'DISPOSABLE_RECOVERY_NEGATIVE_PROOF=PASS 2/2' if scenario == 'fixture-marker' else receipt,
        )
    monkeypatch.setattr(prepare, 'source_file', lambda path, private=False: path.read_bytes())
    if scenario == 'valid':
        assert prepare.verify_external_negative_credential_receipt(tmp_path) == hashlib.sha256(receipt).hexdigest()
    else:
        with pytest.raises((RuntimeError, OSError)):
            prepare.verify_external_negative_credential_receipt(tmp_path)


@pytest.mark.parametrize('scenario', ['valid', 'wrong-authority', 'negative-drift', 'container-drift', 'restart-drift'])
def test_external_runtime_candidate_requires_exact_completed_continuity(scenario):
    import hashlib

    authority = b'authority'
    cid, negative = 'a' * 64, 'b' * 64
    continuity = prepare._external_instance_attempt_bytes(
        {
            'authority_sha256': 'c' * 64 if scenario == 'wrong-authority' else hashlib.sha256(authority).hexdigest(),
            'negative_receipt_sha256': 'd' * 64 if scenario == 'negative-drift' else negative,
            'after': {'container_id': 'e' * 64 if scenario == 'container-drift' else cid},
        }
    )
    restarted = b'drift' if scenario == 'restart-drift' else continuity
    args = (authority, continuity, restarted, negative, cid)
    if scenario == 'valid':
        expected = hashlib.sha256(
            prepare._external_instance_attempt_bytes(
                {
                    'authority_sha256': hashlib.sha256(authority).hexdigest(),
                    'continuity_sha256': hashlib.sha256(continuity).hexdigest(),
                    'negative_receipt_sha256': negative,
                    'container_id': cid,
                }
            )
        ).hexdigest()
        assert prepare.external_runtime_candidate_digest(*args) == expected
    else:
        with pytest.raises(RuntimeError):
            prepare.external_runtime_candidate_digest(*args)


@pytest.mark.parametrize(
    ('project', 'database_dns'),
    [
        ('kaori-app-cloud-other', 'postgres'),
        ('kaori-app-cloud', 'db'),
        ('kaori-app-cloud', '-'),
        ('kaori-production', 'postgres'),
    ],
)
def test_shared_pki_rejects_unsupported_cloud_identity_before_writes(tmp_path, project, database_dns):
    import subprocess

    result = subprocess.run(
        [
            'bash',
            str(ROOT / 'scripts/setup/internal-pki.sh'),
            project,
            str(tmp_path / 'ca'),
            '-' if database_dns == '-' else str(tmp_path / 'postgres'),
            database_dns,
            str(tmp_path / 'openbao'),
            str(tmp_path / 'proxy'),
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ('project', 'database_dns'),
    [
        ('kaori-dev-fresh-pki', 'db'),
        ('kaori-app-uat-pki', 'postgres'),
        ('kaori-app-uat-pki', '-'),
        ('kaori-app-cloud', 'postgres'),
    ],
)
def test_shared_fresh_pki_real_certificates(tmp_path, project, database_dns):
    import shutil
    import subprocess

    if not shutil.which('openssl'):
        pytest.skip('host OpenSSL unavailable')
    ca = tmp_path / 'ca'
    pg = tmp_path / 'postgres'
    bao = tmp_path / 'openbao'
    proxy = tmp_path / 'proxy'
    args = [
        'bash',
        str(ROOT / 'scripts/setup/internal-pki.sh'),
        project,
        str(ca),
        '-' if database_dns == '-' else str(pg),
        database_dns,
        str(bao),
        str(proxy),
    ]
    subprocess.run(args, check=True)

    def verify(*options):
        return subprocess.run(
            ['openssl', 'verify', *options, '-CAfile', str(ca / 'ca.crt'), str(bao / 'server.crt')],
            capture_output=True,
            check=False,
        ).returncode

    assert verify('-purpose', 'sslserver', '-verify_hostname', 'secret-store') == 0
    assert verify('-purpose', 'sslserver', '-verify_hostname', 'wrong') != 0
    assert verify('-purpose', 'sslclient') != 0
    assert (ca / 'ca.key').stat().st_mode & 0o777 == 0o600
    for scope in ('registration', 'checkpoint'):
        subprocess.run(
            [
                'openssl',
                'verify',
                '-purpose',
                'sslclient',
                '-CAfile',
                str(ca / 'ca.crt'),
                str(proxy / scope / 'client.crt'),
            ],
            check=True,
        )
        assert (proxy / scope / 'client.key').stat().st_mode & 0o777 == 0o600
    assert (proxy / 'registration/client.key').read_bytes() != (proxy / 'checkpoint/client.key').read_bytes()
    if database_dns == '-':
        assert not pg.exists()
    else:
        subprocess.run(
            [
                'openssl',
                'verify',
                '-purpose',
                'sslserver',
                '-verify_hostname',
                database_dns,
                '-CAfile',
                str(ca / 'ca.crt'),
                str(pg / 'server.crt'),
            ],
            check=True,
        )
    original = (ca / 'ca.crt').read_bytes()
    assert subprocess.run(args, capture_output=True, check=False).returncode != 0
    assert (ca / 'ca.crt').read_bytes() == original


def test_fresh_customer_env_projection():
    customer, application = prepare.customer_config('kaori.test.internal', 'admin@test.internal')
    selected = prepare.parse_customer_env(customer)
    effective = prepare.parse_customer_env(application)
    assert selected['INVENTORY_WORKER_CONCURRENCY'] == effective['INVENTORY_WORKER_CONCURRENCY'] == '4'
    assert selected['REPORTS_WORKER_CONCURRENCY'] == effective['REPORTS_WORKER_CONCURRENCY'] == '2'
    assert selected['KAORI_PUBLIC_BASE_URL'] == effective['KAORI_PUBLIC_BASE_URL'] == 'https://kaori.test.internal'
    assert effective['APP_ENV'] == 'production' and 'APP_ENV' not in selected
    assert effective['REPORT_DOWNLOAD_CACHE_DIR'] == '/app/instance/report-download-cache'
    assert selected['REPORT_DOWNLOAD_CACHE_DIR'] == 'instance/report-download-cache'
    assert 'POSTGRES_PORT' not in effective
    modified = customer.replace('INVENTORY_WORKER_CONCURRENCY=4', 'INVENTORY_WORKER_CONCURRENCY=3')
    result, runtime = prepare.customer_config('kaori.test.internal', 'admin@test.internal', modified)
    assert prepare.parse_customer_env(result)['INVENTORY_WORKER_CONCURRENCY'] == '3'
    assert prepare.parse_customer_env(runtime)['INVENTORY_WORKER_CONCURRENCY'] == '3'


@pytest.mark.parametrize(
    'mutate',
    [
        lambda value: value + 'SECRET_KEY=forbidden\n',
        lambda value: value + 'APP_VERSION=v1.0.0\n',
        lambda value: value + 'ADMIN_EMAIL=duplicate@test.internal\n',
        lambda value: value.replace('REDIS_PORT=6379', 'REDIS_PORT=6380'),
        lambda value: value.replace('WAIT_FOR_DB=true', 'WAIT_FOR_DB=false'),
        lambda value: value.replace('PROXY_FIX_ENABLED=true', 'PROXY_FIX_ENABLED=false'),
        lambda value: value.replace('AUTOMATION_EXECUTION_ENABLED=false', 'AUTOMATION_EXECUTION_ENABLED=true'),
        lambda value: value.replace(
            'REPORT_DOWNLOAD_CACHE_DIR=instance/report-download-cache', 'REPORT_DOWNLOAD_CACHE_DIR=/tmp'
        ),
        lambda value: value.replace('INVENTORY_WORKER_CONCURRENCY=4', 'INVENTORY_WORKER_CONCURRENCY=$(id)'),
        lambda value: value.replace('ADMIN_EMAIL=admin@test.internal', 'ADMIN_EMAIL=other@test.internal'),
        lambda value: value.replace('ADMIN_USERNAME=super\n', ''),
    ],
)
def test_fresh_customer_env_refuses_unsafe_or_conflicting_input(mutate):
    customer, _ = prepare.customer_config('kaori.test.internal', 'admin@test.internal')
    with pytest.raises(RuntimeError):
        prepare.customer_config('kaori.test.internal', 'admin@test.internal', mutate(customer))


def test_local_customer_env_preserves_https_and_disables_forwarded_trust():
    product, runtime = prepare.customer_config(
        'kaori-app-uat-example.invalid',
        'admin@test.internal',
        local_port=5501,
    )
    for raw in (product, runtime):
        values = prepare.parse_customer_env(raw)
        assert values['KAORI_PUBLIC_BASE_URL'] == 'https://localhost:5501'
        assert values['TRUSTED_HOSTS'] == 'localhost,127.0.0.1'
        assert values['PROXY_FIX_ENABLED'] == 'false'


@pytest.mark.parametrize('port', [0, 80, 65536])
def test_invalid_local_port_fails_before_socket_or_docker(monkeypatch, port):
    from unittest.mock import Mock

    docker = Mock()
    monkeypatch.setattr(prepare, 'run', docker)
    with pytest.raises(RuntimeError, match='Local HTTPS port'):
        prepare.require_local_port(port)
    docker.assert_not_called()


def test_local_port_refuses_existing_docker_publication(monkeypatch):
    from unittest.mock import MagicMock, Mock

    probe = Mock()
    socket = MagicMock()
    socket.socket.return_value.__enter__ = Mock(return_value=probe)
    socket.socket.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(prepare, 'socket', socket)
    monkeypatch.setattr(prepare, 'run', lambda *_args: '127.0.0.1:5501->5000/tcp')
    with pytest.raises(RuntimeError, match='already published'):
        prepare.require_local_port(5501)
    probe.bind.assert_called_once_with(('127.0.0.1', 5501))


def test_install_images_include_verified_bundle_worker(monkeypatch):
    pin = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64
    images = ('ghcr.io/oxy7o/kaori@sha256:' + 'b' * 64,)
    calls = []

    def verified_bundle_command(*args):
        calls.append(args)
        return pin

    monkeypatch.setattr(prepare, 'run', verified_bundle_command)
    assert prepare.with_pinned_automation_worker(images) == (*images, pin)
    assert calls[0][-1] == 'worker-image'
    assert prepare.with_pinned_automation_worker((pin,)) == (pin,)
    monkeypatch.setattr(prepare, 'run', lambda *args: 'disabled')
    assert prepare.with_pinned_automation_worker(images) == images
    monkeypatch.setattr(prepare, 'run', lambda *args: 'ghcr.io/oxy7o/kaori-automation-worker:latest')
    with pytest.raises(RuntimeError, match='Worker image must be a first-party digest'):
        prepare.with_pinned_automation_worker(images)
