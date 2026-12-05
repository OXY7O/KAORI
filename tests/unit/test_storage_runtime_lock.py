"""Storage operation ownership survives ORM commits and fails closed on contention."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import Flask

from app.artifact_storage import runtime_lock
from app.platform_operations.jobs import dispatcher
from app.platform_operations.jobs.constants import STORAGE_DISPATCH_GUARD_EXTENSION


@pytest.fixture
def postgres(monkeypatch):
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.scalar.return_value = True
    engine = MagicMock()
    engine.dialect.name = 'postgresql'
    engine.connect.return_value = connection
    monkeypatch.setattr(runtime_lock, 'db', SimpleNamespace(engine=engine))
    monkeypatch.setattr(
        runtime_lock,
        'require_runtime_open',
        MagicMock(
            return_value=runtime_lock.RuntimeSelection('legacy', None, None, 4),
        ),
    )
    return engine, connection


def test_shared_lock_uses_dedicated_session_and_reuses_nested_calls(postgres):
    engine, connection = postgres
    with runtime_lock.storage_runtime_lock('report'):
        with runtime_lock.storage_runtime_lock('report'):
            assert connection.execute.call_count == 1
        assert connection.execute.call_count == 1
    engine.connect.assert_called_once()
    calls = connection.execute.call_args_list
    assert len(calls) == 2
    assert 'pg_try_advisory_lock_shared' in str(calls[0].args[0])
    assert 'pg_advisory_unlock_shared' in str(calls[1].args[0])
    assert calls[0].args[1] == calls[1].args[1] == {'key': 'kaori:storage-runtime:report'}
    assert connection.commit.call_count == 3


def test_exclusive_lock_is_not_shared_and_cannot_nest(postgres):
    _, connection = postgres
    with runtime_lock.storage_runtime_lock('archive', exclusive=True):
        with pytest.raises(runtime_lock.StorageRuntimeBusy):
            with runtime_lock.storage_runtime_lock('archive'):
                pytest.fail('Nested operation entered')
    assert 'pg_try_advisory_lock(' in str(connection.execute.call_args_list[0].args[0])
    assert 'pg_advisory_unlock(' in str(connection.execute.call_args_list[1].args[0])


def test_contention_does_not_run_operation_or_unlock_foreign_owner(postgres):
    _, connection = postgres
    connection.execute.return_value.scalar.return_value = False
    with pytest.raises(runtime_lock.StorageRuntimeBusy):
        with runtime_lock.storage_runtime_lock('report'):
            pytest.fail('Contended operation entered')
    assert connection.execute.call_count == 1


def test_failure_releases_and_clears_context(postgres):
    _, connection = postgres
    with pytest.raises(ValueError, match='operation failed'):
        with runtime_lock.storage_runtime_lock('report'):
            raise ValueError('operation failed')
    with runtime_lock.storage_runtime_lock('report'):
        pass
    assert connection.execute.call_count == 4


def test_uncertain_unlock_invalidates_connection(postgres):
    _, connection = postgres
    connection.execute.return_value.scalar.side_effect = [True, False]
    with pytest.raises(runtime_lock.StorageRuntimeBusy, match='ownership was lost'):
        with runtime_lock.storage_runtime_lock('report'):
            pass
    connection.invalidate.assert_called_once()


def test_sqlite_rejects_transition_and_reuses_nested_operation(monkeypatch):
    monkeypatch.setattr(
        runtime_lock,
        'db',
        SimpleNamespace(
            engine=SimpleNamespace(dialect=SimpleNamespace(name='sqlite')),
        ),
    )
    with runtime_lock.storage_runtime_lock('report'):
        with runtime_lock.storage_runtime_lock('report'):
            with pytest.raises(runtime_lock.StorageRuntimeBusy):
                with runtime_lock.storage_runtime_lock('archive', exclusive=True):
                    pytest.fail('SQLite transition entered')
    with pytest.raises(runtime_lock.StorageRuntimeBusy, match='requires PostgreSQL'):
        with runtime_lock.storage_runtime_lock('archive', exclusive=True):
            pytest.fail('SQLite transition entered')


def test_decorator_preserves_result_and_operation_ownership(postgres):
    _, connection = postgres

    @runtime_lock.storage_operation('report')
    def operation(value: int) -> int:
        assert connection.execute.call_count == 1
        return value + 1

    assert operation(3) == 4
    assert connection.execute.call_count == 2
    assert operation.__name__ == 'operation'


def test_uncertain_acquisition_invalidates_connection(postgres):
    _, connection = postgres
    connection.execute.side_effect = OSError('connection lost')
    with pytest.raises(OSError, match='connection lost'):
        with runtime_lock.storage_runtime_lock('archive'):
            pytest.fail('Uncertain operation entered')
    connection.invalidate.assert_called_once()
    assert connection.execute.call_count == 1


def test_uncertain_acquisition_commit_invalidates_connection(postgres):
    _, connection = postgres
    connection.commit.side_effect = OSError('commit lost')
    with pytest.raises(OSError, match='commit lost'):
        with runtime_lock.storage_runtime_lock('archive'):
            pytest.fail('Uncertain operation entered')
    connection.invalidate.assert_called_once()
    assert connection.execute.call_count == 1


def test_durable_fence_is_checked_after_shared_acquisition_and_releases_on_denial(postgres):
    _, connection = postgres
    runtime_lock.require_runtime_open.side_effect = RuntimeError('Transition pending')
    with pytest.raises(RuntimeError, match='Transition pending'):
        with runtime_lock.storage_runtime_lock('report'):
            pytest.fail('Fenced operation entered')
    runtime_lock.require_runtime_open.assert_called_once_with(connection, 'report')
    assert connection.execute.call_count == 2
    connection.rollback.assert_called_once()


def test_exclusive_owner_can_inspect_pending_state(postgres):
    with runtime_lock.storage_runtime_lock('archive', exclusive=True):
        runtime_lock.require_exclusive_runtime_lock('archive')
        with pytest.raises(runtime_lock.StorageRuntimeBusy):
            runtime_lock.require_exclusive_runtime_lock('report')
    runtime_lock.require_runtime_open.assert_not_called()
    with pytest.raises(runtime_lock.StorageRuntimeBusy):
        runtime_lock.require_exclusive_runtime_lock('archive')


def test_selection_snapshot_is_scoped_to_operation(postgres):
    with runtime_lock.storage_runtime_lock('report'):
        assert runtime_lock.runtime_selection('report').epoch == 4
        with runtime_lock.storage_runtime_lock('report'):
            assert runtime_lock.runtime_selection('report').source == 'legacy'
    with pytest.raises(runtime_lock.StorageRuntimeBusy):
        runtime_lock.runtime_selection('report')


def test_explicit_pair_lock_holds_both_domains(postgres):
    _, connection = postgres
    with runtime_lock.storage_runtime_pair_lock():
        runtime_lock.require_exclusive_runtime_lock('report')
        runtime_lock.require_exclusive_runtime_lock('archive')
        with pytest.raises(runtime_lock.StorageRuntimeBusy):
            with runtime_lock.storage_runtime_lock('report'):
                pytest.fail('Shared operation entered paired drain')
    assert [call.args[1]['key'] for call in connection.execute.call_args_list] == [
        'kaori:storage-runtime:archive',
        'kaori:storage-runtime:report',
        'kaori:storage-runtime:report',
        'kaori:storage-runtime:archive',
    ]
    with pytest.raises(runtime_lock.StorageRuntimeBusy):
        runtime_lock.require_exclusive_runtime_lock('report')


def test_pair_contention_releases_first_domain(postgres):
    _, connection = postgres
    connection.execute.return_value.scalar.side_effect = [True, False, True]
    with pytest.raises(runtime_lock.StorageRuntimeBusy):
        with runtime_lock.storage_runtime_pair_lock():
            pytest.fail('Partial pair entered')
    assert [call.args[1]['key'] for call in connection.execute.call_args_list] == [
        'kaori:storage-runtime:archive',
        'kaori:storage-runtime:report',
        'kaori:storage-runtime:archive',
    ]


@pytest.mark.parametrize(
    ('job_type', 'scope_key', 'domains'),
    [
        ('report_generation', 'cluster', ['report']),
        ('report_schedule', 'due', ['report']),
        ('report_storage', 's3-candidate', ['report']),
        ('data_lifecycle', 'generated_report', ['report', 'archive']),
        ('data_lifecycle', 'operational_activity', ['archive']),
        ('data_lifecycle', 's3', ['archive']),
        ('inventory', 'cluster', []),
    ],
)
def test_canonical_storage_dispatch_uses_shared_domain_ownership(postgres, job_type, scope_key, domains):
    _, connection = postgres
    with runtime_lock.storage_job_dispatch_guard(job_type, scope_key):
        for domain in domains:
            runtime_lock.require_runtime_lock(domain)
        assert connection.execute.call_count == len(domains)
    assert [call.args[1]['key'] for call in connection.execute.call_args_list] == [
        f'kaori:storage-runtime:{domain}' for domain in [*domains, *reversed(domains)]
    ]


def test_canonical_dispatch_denied_while_storage_fenced(postgres):
    _, connection = postgres
    runtime_lock.require_runtime_open.side_effect = runtime_lock.StorageRuntimeFenced('Transition pending')
    with pytest.raises(runtime_lock.StorageJobDispatchDeferred, match='dispatch deferred'):
        with runtime_lock.storage_job_dispatch_guard('report_generation', 'cluster'):
            pytest.fail('Fenced producer entered')
    assert connection.execute.call_count == 2


def test_dispatch_uncertain_unlock_is_not_classified_as_deferred(postgres):
    _, connection = postgres
    connection.execute.return_value.scalar.side_effect = [True, False]
    with pytest.raises(runtime_lock.StorageRuntimeBusy, match='ownership was lost'):
        with runtime_lock.storage_job_dispatch_guard('report_generation', 'cluster'):
            pass
    connection.invalidate.assert_called_once()


def test_dispatcher_requires_storage_guard_before_publication(monkeypatch):
    app = Flask(__name__)
    create_job = MagicMock()
    task = MagicMock()
    monkeypatch.setattr(dispatcher, 'create_or_attach_job', create_job)
    monkeypatch.setattr(dispatcher, 'require_generic_job_creation', MagicMock())
    with app.app_context():
        with pytest.raises(RuntimeError, match='Storage dispatch admission is not initialized'):
            dispatcher.enqueue_canonical_job(
                task=task,
                task_kwargs={},
                job_type='report_generation',
                operation='generate',
                queue_name='reports',
                workload_class='standard',
                requested_by_user_id=None,
                resource_group=None,
                parameters={},
            )
        with dispatcher.storage_job_dispatch_guard('inventory', 'cluster'):
            pass
    create_job.assert_not_called()
    task.apply_async.assert_not_called()


def test_dispatcher_delegates_to_exact_storage_guard(postgres):
    _, connection = postgres
    app = Flask(__name__)
    app.extensions[STORAGE_DISPATCH_GUARD_EXTENSION] = runtime_lock.storage_job_dispatch_guard
    with app.app_context():
        with dispatcher.storage_job_dispatch_guard('data_lifecycle', 'generated_report'):
            runtime_lock.require_runtime_lock('report')
            runtime_lock.require_runtime_lock('archive')
        runtime_lock.require_runtime_open.side_effect = runtime_lock.StorageRuntimeFenced('Transition pending')
        with pytest.raises(runtime_lock.StorageJobDispatchDeferred, match='dispatch deferred'):
            with dispatcher.storage_job_dispatch_guard('report_generation', None):
                pytest.fail('Fenced producer entered')
    assert connection.execute.call_count == 6
