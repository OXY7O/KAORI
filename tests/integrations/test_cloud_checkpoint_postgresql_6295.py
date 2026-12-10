"""Real PostgreSQL qualification of the proposed Cloud paired-checkpoint fence (#6295).

No live OpenBao, production database, recovery receipt or lifecycle mutation.
"""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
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
