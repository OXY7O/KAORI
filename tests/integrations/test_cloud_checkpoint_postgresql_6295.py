"""Real PostgreSQL qualification of the proposed Cloud paired-checkpoint fence (#6295).

Synthetic PostgreSQL and optional isolated OpenBao only; no production or recovery receipt.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from uuid import uuid4

import pytest
import requests
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError

CI_DSN = 'postgresql://postgres:postgres@postgres:5432/kaori_test'


def _assert_lock_conflict(error):
    assert getattr(error.value.orig, 'pgcode', None) == '55P03'


@pytest.fixture
def checkpoint_databases():
    if (
        os.environ.get('APP_ENV') != 'testing'
        or os.environ.get('TEST_DATABASE_URL') != CI_DSN
        or os.environ.get('DATABASE_URL') != CI_DSN
    ):
        pytest.skip('Requires the exact isolated KAORI CI PostgreSQL fixture.')
    admin = create_engine(CI_DSN, isolation_level='AUTOCOMMIT', connect_args={'connect_timeout': 5})
    created = []
    engines = []
    suffix = uuid4().hex
    try:
        with admin.connect() as connection:
            assert connection.exec_driver_sql('SELECT current_database()').scalar_one() == 'kaori_test'
            for role in ('app', 'provider'):
                name = f'checkpoint_{role}_{suffix}'
                connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
                created.append(name)
                engines.append(create_engine(admin.url.set(database=name), connect_args={'connect_timeout': 5}))
        application, provider = engines
        with application.begin() as connection:
            connection.exec_driver_sql('CREATE TABLE public.checkpoint_fixture (id integer PRIMARY KEY, value integer)')
            connection.exec_driver_sql('INSERT INTO public.checkpoint_fixture VALUES (1, 1)')
        with provider.begin() as connection:
            connection.exec_driver_sql(
                'CREATE TABLE public.openbao_kv_store ('
                'parent_path text COLLATE "C" NOT NULL, path text COLLATE "C", '
                'key text COLLATE "C", value bytea, PRIMARY KEY (path, key))'
            )
            connection.exec_driver_sql(
                "INSERT INTO public.openbao_kv_store VALUES ('fixture/', 'fixture/key', 'key', decode('01', 'hex'))"
            )
        yield application, provider
    finally:
        for engine in engines:
            engine.dispose()
        try:
            with admin.connect() as connection:
                for name in reversed(created):
                    connection.exec_driver_sql(f'DROP DATABASE "{name}"')
        finally:
            admin.dispose()


def test_provider_fence_excludes_writes_and_preserves_read_access(checkpoint_databases):
    application, provider = checkpoint_databases
    # The synthetic application lock represents the drained/excluded writer boundary.
    # The provider lock is the candidate mechanism; it must never require unseal custody.
    with application.connect() as app_fence, provider.connect() as provider_fence:
        with app_fence.begin(), provider_fence.begin():
            for connection in (app_fence, provider_fence):
                connection.exec_driver_sql("SET LOCAL idle_in_transaction_session_timeout = '30s'")
                connection.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
            app_fence.exec_driver_sql('LOCK TABLE public.checkpoint_fixture IN SHARE MODE NOWAIT')
            provider_fence.exec_driver_sql('LOCK TABLE public.openbao_kv_store IN SHARE MODE NOWAIT')
            with application.connect() as app_reader, provider.connect() as provider_reader:
                assert app_reader.exec_driver_sql('SELECT value FROM public.checkpoint_fixture').scalar_one() == 1
                assert (
                    provider_reader.exec_driver_sql(
                        "SELECT encode(value, 'hex') FROM public.openbao_kv_store"
                    ).scalar_one()
                    == '01'
                )
            for engine, statement in (
                (application, 'UPDATE public.checkpoint_fixture SET value = 2'),
                (provider, "UPDATE public.openbao_kv_store SET value = decode('02', 'hex')"),
            ):
                with engine.connect() as writer:
                    with pytest.raises(DBAPIError) as error, writer.begin():
                        writer.exec_driver_sql("SET LOCAL lock_timeout = '100ms'")
                        writer.exec_driver_sql(statement)
                    _assert_lock_conflict(error)
            assert app_fence.exec_driver_sql('SELECT value FROM public.checkpoint_fixture').scalar_one() == 1
            assert (
                provider_fence.exec_driver_sql("SELECT encode(value, 'hex') FROM public.openbao_kv_store").scalar_one()
                == '01'
            )
    with provider.begin() as writer:
        writer.exec_driver_sql("UPDATE public.openbao_kv_store SET value = decode('02', 'hex')")
        assert writer.exec_driver_sql("SELECT encode(value, 'hex') FROM public.openbao_kv_store").scalar_one() == '02'


def test_provider_fence_fails_closed_on_existing_writer(checkpoint_databases):
    _, provider = checkpoint_databases
    with provider.connect() as writer, provider.connect() as fence:
        with writer.begin():
            writer.exec_driver_sql("UPDATE public.openbao_kv_store SET value = decode('02', 'hex')")
            with pytest.raises(DBAPIError) as error, fence.begin():
                fence.exec_driver_sql('LOCK TABLE public.openbao_kv_store IN SHARE MODE NOWAIT')
            _assert_lock_conflict(error)
        with fence.begin():
            fence.exec_driver_sql('LOCK TABLE public.openbao_kv_store IN SHARE MODE NOWAIT')


def test_provider_fence_rollback_releases_writer(checkpoint_databases):
    _, provider = checkpoint_databases
    with provider.connect() as fence:
        transaction = fence.begin()
        fence.exec_driver_sql('LOCK TABLE public.openbao_kv_store IN SHARE MODE NOWAIT')
        transaction.rollback()
        with provider.begin() as writer:
            writer.exec_driver_sql("SET LOCAL lock_timeout = '100ms'")
            writer.exec_driver_sql("UPDATE public.openbao_kv_store SET value = decode('03', 'hex')")
            assert (
                writer.exec_driver_sql("SELECT encode(value, 'hex') FROM public.openbao_kv_store").scalar_one() == '03'
            )


def test_exported_snapshot_is_not_shared_across_application_and_provider_databases(checkpoint_databases):
    application, provider = checkpoint_databases
    with application.connect() as exporter, provider.connect() as importer:
        with exporter.begin():
            exporter.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            snapshot = exporter.exec_driver_sql('SELECT pg_export_snapshot()').scalar_one()
            with pytest.raises(DBAPIError, match='different database'), importer.begin():
                importer.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                importer.exec_driver_sql('SET TRANSACTION SNAPSHOT %s', (snapshot,))


@pytest.mark.parametrize('loss', ['terminated', 'idle-timeout'])
def test_provider_fence_loss_releases_writer_and_invalidates_owner(checkpoint_databases, loss):
    _, provider = checkpoint_databases
    with provider.connect() as fence:
        transaction = fence.begin()
        try:
            pid = fence.exec_driver_sql('SELECT pg_backend_pid()').scalar_one()
            fence.exec_driver_sql('LOCK TABLE public.openbao_kv_store IN SHARE MODE NOWAIT')
            if loss == 'terminated':
                with provider.begin() as controller:
                    assert controller.exec_driver_sql('SELECT pg_terminate_backend(%s)', (pid,)).scalar_one()
            else:
                fence.exec_driver_sql("SET LOCAL idle_in_transaction_session_timeout = '1s'")

            # Either loss releases the lock without consent from the original
            # owner. A succeeding writer is not proof of a completed capture.
            with provider.begin() as writer:
                writer.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
                writer.exec_driver_sql("SET LOCAL statement_timeout = '8s'")
                writer.exec_driver_sql("UPDATE public.openbao_kv_store SET value = decode('04', 'hex')")
                assert (
                    writer.exec_driver_sql("SELECT encode(value, 'hex') FROM public.openbao_kv_store").scalar_one()
                    == '04'
                )

            # A completion check must use the original transaction/session,
            # not a fresh connection that could silently reacquire a lock.
            with pytest.raises(DBAPIError) as error:
                fence.exec_driver_sql('SELECT 1')
            assert error.value.connection_invalidated
        finally:
            transaction.rollback()


CHECKPOINT_PROVIDER_URL = 'http://checkpoint-openbao:8200/v1'
CHECKPOINT_RESTORE_URL = 'http://checkpoint-openbao-restore:8200/v1'
CHECKPOINT_PROVIDER_DSN = 'postgresql://postgres:postgres@checkpoint-postgres:5432/checkpoint_fixture'


class _CheckpointReadTimeout(RuntimeError):
    """Sanitized read-timeout evidence from the disposable provider."""


def _checkpoint_api(method, path, *, token=None, payload=None, expected=200, timeout=3, phase='setup', restored=False):
    url = CHECKPOINT_RESTORE_URL if restored else CHECKPOINT_PROVIDER_URL
    # Never include response bodies, tokens or init/unseal material in test failures.
    try:
        with requests.Session() as session:
            session.trust_env = False
            headers = {'X-Vault-Token': token} if token else {}
            response = session.request(
                method,
                f'{url}/{path}',
                headers=headers,
                json=payload,
                timeout=timeout,
                allow_redirects=False,
            )
    except requests.ReadTimeout:
        raise _CheckpointReadTimeout(f'Disposable OpenBao {phase}: {method} {path} timed out ({timeout}s)') from None
    except requests.Timeout:
        pytest.fail(f'Disposable OpenBao {phase}: {method} {path} timed out ({timeout}s)', pytrace=False)
    except requests.RequestException:
        pytest.fail(f'Disposable OpenBao {phase}: {method} {path} transport failure', pytrace=False)
    if response.status_code != expected:
        pytest.fail(f'Disposable OpenBao {phase}: {method} {path}: HTTP {response.status_code}', pytrace=False)
    return response.json() if expected in (200, 503) else None


def _wait_for_virgin_provider():
    deadline = monotonic() + 45
    while monotonic() < deadline:
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(
                    f'{CHECKPOINT_PROVIDER_URL}/sys/health',
                    timeout=2,
                    allow_redirects=False,
                )
        except requests.RequestException:
            sleep(0.5)
            continue
        if response.status_code == 501:
            if response.json().get('initialized') is not False:
                pytest.fail('Disposable provider is not virgin', pytrace=False)
            return
        if response.status_code in (200, 429, 472, 473, 503):
            pytest.fail('Refusing an already initialized provider fixture', pytrace=False)
        sleep(0.5)
    pytest.fail('Disposable OpenBao did not reach virgin readiness', pytrace=False)


def _initialize_checkpoint_provider():
    _wait_for_virgin_provider()
    material = _checkpoint_api('PUT', 'sys/init', payload={'secret_shares': 1, 'secret_threshold': 1})
    root = material['root_token']
    share = material['keys_base64'][0]

    def unseal_restore():
        return _checkpoint_api(
            'PUT', 'sys/unseal', payload={'key': share}, restored=True, phase='original-synthetic-custody'
        )

    def seal_restore():
        # This root exists only in the disposable synthetic fixture. The
        # fixed restored origin, not the source, is the only seal target.
        _checkpoint_api('PUT', 'sys/seal', token=root, expected=204, restored=True, phase='seal-recovered-copy')

    try:
        unsealed = _checkpoint_api('PUT', 'sys/unseal', payload={'key': share})
        if unsealed.get('sealed') is not False:
            pytest.fail('Disposable OpenBao did not unseal', pytrace=False)
        _checkpoint_api('POST', 'sys/mounts/checkpoint', token=root, payload={'type': 'kv'}, expected=204)
        _checkpoint_api(
            'POST',
            'sys/mounts/checkpoint-versioned',
            token=root,
            payload={'type': 'kv', 'options': {'version': '2'}},
            expected=204,
        )
        _checkpoint_api(
            'PUT',
            'sys/policies/acl/checkpoint-fixture',
            token=root,
            payload={
                'policy': (
                    'path "checkpoint/*" { capabilities = ["create", "read", "update"] }\n'
                    'path "checkpoint-versioned/data/physical-continuity" { capabilities = ["create", "read", "update"] }'
                )
            },
            expected=204,
        )
        scoped = _checkpoint_api(
            'POST',
            'auth/token/create',
            token=root,
            payload={'policies': ['checkpoint-fixture'], 'no_default_policy': True, 'ttl': '5m'},
        )
        return scoped['auth']['client_token'], unseal_restore, seal_restore
    finally:
        material.clear()


def _assert_active_provider(cluster=None, *, phase='setup', restored=False):
    health = _checkpoint_api('GET', 'sys/health', phase=phase, restored=restored)
    assert health['initialized'] is True
    assert health['sealed'] is False
    assert health['version'] == '2.7.3'
    assert health['cluster_id']
    if cluster is not None:
        assert health['cluster_id'] == cluster
    return health['cluster_id']


@pytest.fixture(scope='module')
def checkpoint_provider_runtime():
    """One virgin synthetic provider per isolated CI project; never retain custody."""
    if os.environ.get('KAORI_CI_OPENBAO_CHECKPOINT') != '1':
        pytest.skip('Requires explicit disposable OpenBao CI runtime.')
    assert os.environ.get('APP_ENV') == 'testing'
    assert os.environ.get('TEST_DATABASE_URL') == CI_DSN
    assert os.environ.get('DATABASE_URL') == CI_DSN
    engine = create_engine(CHECKPOINT_PROVIDER_DSN, connect_args={'connect_timeout': 5})
    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql('SELECT current_database()').scalar_one() == 'checkpoint_fixture'
            assert connection.exec_driver_sql('SELECT count(*) FROM public.openbao_kv_store').scalar_one() == 0
        token, unseal_restore, seal_restore = _initialize_checkpoint_provider()
        cluster = _assert_active_provider()
        yield engine, token, cluster, unseal_restore, seal_restore
    finally:
        engine.dispose()


def test_openbao_rejects_share_fence_continuity_when_writer_is_waiting(checkpoint_provider_runtime):
    """Negative qualification: a healthy provider can lose authenticated read availability."""
    engine, token, cluster, _, _ = checkpoint_provider_runtime
    path = 'checkpoint/fixture'
    _checkpoint_api('POST', path, token=token, payload={'value': 'before'}, expected=204)
    assert _checkpoint_api('GET', path, token=token, phase='before-fence')['data']['value'] == 'before'
    with ThreadPoolExecutor(max_workers=1) as executor, engine.connect() as fence:
        transaction = fence.begin()
        try:
            fence.exec_driver_sql("SET LOCAL transaction_timeout = '12s'")
            fence.exec_driver_sql("SET LOCAL idle_in_transaction_session_timeout = '12s'")
            fence.exec_driver_sql("SET LOCAL statement_timeout = '3s'")
            fence.exec_driver_sql('LOCK TABLE public.openbao_kv_store IN SHARE MODE NOWAIT')
            deadline = monotonic() + 10
            _assert_active_provider(cluster, phase='fenced-before-writer')
            readback = _checkpoint_api('GET', path, token=token, phase='fenced-before-writer')
            assert readback['data']['value'] == 'before'
            writer = executor.submit(
                _checkpoint_api, 'POST', path, token=token, payload={'value': 'after'}, expected=204, timeout=15
            )
            while monotonic() < deadline:
                assert not writer.done(), 'Provider write completed before fence release'
                waiting = fence.exec_driver_sql(
                    'SELECT EXISTS (SELECT 1 FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid '
                    "WHERE l.relation = 'public.openbao_kv_store'::regclass AND NOT l.granted "
                    "AND l.mode = 'RowExclusiveLock' AND a.usename = 'checkpoint_provider')"
                ).scalar_one()
                if waiting:
                    break
                sleep(0.05)
            else:
                pytest.fail('Provider write did not demonstrate PostgreSQL lock contention')
            _assert_active_provider(cluster, phase='fenced-with-waiting-writer')
            # Direct storage reads remain possible, but the actual provider
            # cannot meet its authenticated read deadline while a write waits.
            with engine.connect() as reader:
                reader.exec_driver_sql("SET LOCAL statement_timeout = '1s'")
                assert reader.exec_driver_sql('SELECT count(*) FROM public.openbao_kv_store').scalar_one() > 0
            with pytest.raises(_CheckpointReadTimeout, match='fenced-with-waiting-writer'):
                _checkpoint_api('GET', path, token=token, phase='fenced-with-waiting-writer')
            # A passing rejection test is not a provider continuity receipt.
            assert not writer.done(), 'Provider write completed while fenced'
            assert monotonic() < deadline
            assert fence.exec_driver_sql(
                'SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = pg_backend_pid() '
                "AND relation = 'public.openbao_kv_store'::regclass AND granted AND mode = 'ShareLock')"
            ).scalar_one()
        finally:
            transaction.rollback()
        writer.result(timeout=16)
    _assert_active_provider(cluster, phase='after-release')
    assert _checkpoint_api('GET', path, token=token, phase='after-release')['data']['value'] == 'after'


def test_openbao_preserves_authenticated_operations_during_physical_backup(checkpoint_provider_runtime):
    """Require successful actual provider operations inside an observed streaming interval."""
    engine, token, cluster, unseal_restore, seal_restore = checkpoint_provider_runtime
    path = 'checkpoint-versioned/data/physical-continuity'
    witness = uuid4().hex
    application = create_engine(
        CHECKPOINT_PROVIDER_DSN.replace('/checkpoint_fixture', '/checkpoint_app_fixture'),
        connect_args={'connect_timeout': 5},
    )
    initial_version = _write_checkpoint_version(path, token, 'before', phase='before-physical-capture')
    assert initial_version == 1
    _assert_checkpoint_version(path, token, initial_version, 'before', phase='before-physical-capture')

    try:
        _assert_physical_capture_witness(
            engine, application, token, cluster, path, witness, unseal_restore, seal_restore
        )
    finally:
        application.dispose()

    _assert_active_provider(cluster, phase='after-physical-capture')


def _assert_physical_capture_witness(engine, application, token, cluster, path, witness, unseal_restore, seal_restore):
    with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as observer:
        observer.exec_driver_sql("SET statement_timeout = '3s'")
        source_started = observer.exec_driver_sql('SELECT pg_postmaster_start_time()').scalar_one()

        def state():
            return observer.exec_driver_sql('SELECT state FROM physical_fixture.continuity WHERE id = 1').scalar_one()

        def active_backup():
            return observer.exec_driver_sql(
                "SELECT pid FROM pg_stat_progress_basebackup WHERE phase = 'streaming database files'"
            ).scalar_one_or_none()

        assert state() == 'idle'
        observer.exec_driver_sql("UPDATE physical_fixture.continuity SET state = 'requested' WHERE id = 1")
        deadline = monotonic() + 30
        while monotonic() < deadline:
            backup = active_backup()
            if backup is not None:
                break
            sleep(0.05)
        else:
            pytest.fail('Actual provider physical backup did not begin streaming', pytrace=False)

        for sample in range(3):
            assert active_backup() == backup, 'Physical backup ended before provider observation'
            _assert_active_provider(cluster, phase='physical-capture')
            assert active_backup() == backup
            value = f'{witness}-{sample}'
            version = _write_checkpoint_version(path, token, value, phase='physical-capture')
            assert version == sample + 2
            assert active_backup() == backup
            _assert_checkpoint_version(path, token, version, value, phase='physical-capture')
            assert active_backup() == backup, 'Physical backup ended before authenticated read completed'
            sleep(0.1)

        assert active_backup() == backup
        with application.begin() as connection:
            connection.exec_driver_sql("SET LOCAL statement_timeout = '3s'")
            assert (
                connection.exec_driver_sql(
                    'UPDATE public.provider_observation SET witness = %s, provider_version = %s WHERE id = 1',
                    (value, version),
                ).rowcount
                == 1
            )
        assert active_backup() == backup
        assert (
            observer.exec_driver_sql(
                "UPDATE physical_fixture.continuity SET state = 'observed', witness = %s, provider_version = %s "
                "WHERE id = 1 AND state = 'requested'",
                (value, version),
            ).rowcount
            == 1
        )
        assert active_backup() == backup
        deadline = monotonic() + 180
        while monotonic() < deadline:
            _assert_active_provider(cluster, phase='physical-capture-verification')
            _assert_checkpoint_version(path, token, version, value, phase='physical-capture-verification')
            if state() == 'restore-ready':
                break
            sleep(0.5)
        else:
            pytest.fail('Actual provider physical archive verification did not complete', pytrace=False)

        restored_version = observer.exec_driver_sql(
            'SELECT provider_version FROM physical_fixture.continuity WHERE id = 1'
        ).scalar_one()
        assert restored_version == version
        _prove_restored_provider(token, cluster, path, restored_version, value, unseal_restore, seal_restore)
        assert observer.exec_driver_sql('SELECT pg_postmaster_start_time()').scalar_one() == source_started
        assert observer.exec_driver_sql('SELECT pg_is_in_recovery()').scalar_one() is False
        assert (
            observer.exec_driver_sql(
                "UPDATE physical_fixture.continuity SET state = 'restored-proven' "
                "WHERE id = 1 AND state = 'restore-ready'"
            ).rowcount
            == 1
        )
        deadline = monotonic() + 30
        while monotonic() < deadline:
            if state() == 'verified':
                assert observer.exec_driver_sql('SELECT pg_postmaster_start_time()').scalar_one() == source_started
                _assert_active_provider(cluster, phase='source-after-copy-cleanup')
                return
            sleep(0.1)
        pytest.fail('Restore worker did not verify cleanup', pytrace=False)


def _wait_for_sealed_restore():
    deadline = monotonic() + 30
    with requests.Session() as session:
        session.trust_env = False
        while monotonic() < deadline:
            try:
                response = session.get(f'{CHECKPOINT_RESTORE_URL}/sys/health', timeout=2, allow_redirects=False)
            except requests.RequestException:
                sleep(0.25)
                continue
            if response.status_code != 503:
                pytest.fail(f'Restored provider must start initialized and sealed (HTTP {response.status_code})')
            health = response.json()
            assert health.get('initialized') is True
            assert health.get('sealed') is True
            return
    pytest.fail('Restored provider did not reach sealed readiness', pytrace=False)


def _write_checkpoint_version(path, token, value, *, phase, restored=False):
    written = _checkpoint_api(
        'POST', path, token=token, payload={'data': {'value': value}}, phase=phase, restored=restored
    )
    version = written['data']['version']
    assert type(version) is int and version > 0
    return version


def _assert_checkpoint_version(path, token, version, value, *, phase, restored=False):
    selected = _checkpoint_api('GET', f'{path}?version={version}', token=token, phase=phase, restored=restored)['data']
    assert selected['metadata']['version'] == version, 'Provider did not return the selected fixture version'
    assert selected['data']['value'] == value, 'Provider did not return the selected fixture witness'


def _prove_restored_provider(token, cluster, path, version, value, unseal_restore, seal_restore):
    _wait_for_sealed_restore()
    future = _write_checkpoint_version(path, token, 'after', phase='source-only')
    assert future == version + 1
    _assert_checkpoint_version(path, token, future, 'after', phase='source-only')
    assert unseal_restore().get('sealed') is False, 'Restored provider did not unseal with original synthetic custody'
    _assert_active_provider(cluster, phase='recovered-identity', restored=True)
    _checkpoint_api('GET', path, expected=403, phase='recovered-no-token', restored=True)
    _assert_checkpoint_version(path, token, version, value, phase='recovered-exact-version', restored=True)
    _checkpoint_api(
        'GET', f'{path}?version={future}', token=token, expected=404, phase='recovered-future-absent', restored=True
    )
    _assert_checkpoint_version(path, token, future, 'after', phase='source-still-diverged')

    # Both copies must be genuinely independent, not merely answering from
    # the same restored version. The same KV version can carry different
    # synthetic witnesses after the fork without crossing storage boundaries.
    recovered = _write_checkpoint_version(path, token, 'recovered-only', phase='copy-write', restored=True)
    assert recovered == future
    _assert_checkpoint_version(path, token, recovered, 'recovered-only', phase='copy-read', restored=True)
    _assert_checkpoint_version(path, token, future, 'after', phase='source-excludes-copy-write')
    clone_only = _write_checkpoint_version(path, token, 'copy-next', phase='copy-next', restored=True)
    assert clone_only == future + 1
    _assert_checkpoint_version(path, token, clone_only, 'copy-next', phase='copy-next-read', restored=True)
    _checkpoint_api('GET', f'{path}?version={clone_only}', token=token, expected=404, phase='source-excludes-copy-next')
    _assert_active_provider(cluster, phase='source-during-copy-proof')

    # A sealed copy cannot serve authenticated reads; the source remains
    # available and writable without changing source custody.
    seal_restore()
    _wait_for_sealed_restore()
    _checkpoint_api('GET', path, token=token, expected=503, phase='sealed-copy-denial', restored=True)
    _assert_active_provider(cluster, phase='source-after-copy-seal')
    source_next = _write_checkpoint_version(path, token, 'source-after-seal', phase='source-after-copy-seal')
    assert source_next == clone_only
    _assert_checkpoint_version(path, token, source_next, 'source-after-seal', phase='source-after-copy-seal')
