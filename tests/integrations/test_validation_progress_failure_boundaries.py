"""Validation progress dependency faults and worker cleanup boundaries."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from celery.exceptions import CeleryError
from kombu.exceptions import EncodeError
from kombu.exceptions import OperationalError as KombuOperationalError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.integrations.validation import tasks


@pytest.fixture
def progress_dependencies(monkeypatch):
    session = Mock()
    monkeypatch.setattr(tasks, 'db', SimpleNamespace(session=session))
    running = Mock()
    update = Mock()
    metadata = Mock()
    monkeypatch.setattr(tasks, 'mark_job_running', running)
    monkeypatch.setattr(tasks, 'update_job_progress', update)
    monkeypatch.setattr(tasks, '_store_metadata_safely', metadata)
    task = SimpleNamespace(request=SimpleNamespace(id='fixture-task'), update_state=Mock())
    return session, running, update, metadata, task


def test_initial_database_failure_preserves_advisory_progress(progress_dependencies):
    session, running, update, metadata, task = progress_dependencies
    running.side_effect = SQLAlchemyError('fixture database unavailable')
    tasks._store_progress(task, {'progress_current': 1, 'progress_total': 3})
    session.rollback.assert_called_once_with()
    update.assert_not_called()
    task.update_state.assert_called_once()
    metadata.assert_called_once()


@pytest.mark.parametrize(
    'error',
    [
        CeleryError('fixture backend'),
        EncodeError('fixture encoding'),
        KombuOperationalError('fixture broker'),
        RedisError('fixture redis'),
        SQLAlchemyError('fixture database'),
        OSError('fixture transport'),
    ],
)
@pytest.mark.parametrize('phase', [False, True])
def test_expected_backend_fault_preserves_metadata(progress_dependencies, error, phase):
    session, _running, update, metadata, task = progress_dependencies
    task.update_state.side_effect = error
    if phase:
        tasks._update_worker_phase(task, current=1, total=3, message='fixture progress')
        session.rollback.assert_called_once_with()
    else:
        tasks._store_progress(task, {'progress_current': 1, 'progress_total': 3})
        session.rollback.assert_not_called()
    update.assert_called_once()
    metadata.assert_called_once()


@pytest.mark.parametrize('phase', [False, True])
@pytest.mark.parametrize('dependency', ['database', 'backend'])
def test_unexpected_progress_fault_reaches_worker_owner(progress_dependencies, phase, dependency):
    _session, _running, update, metadata, task = progress_dependencies
    failing = update if dependency == 'database' else task.update_state
    failing.side_effect = LookupError('fixture implementation defect')
    with pytest.raises(LookupError, match='fixture implementation defect'):
        if phase:
            tasks._update_worker_phase(task, current=1, total=3, message='fixture progress')
        else:
            tasks._store_progress(task, {'progress_current': 1, 'progress_total': 3})
    metadata.assert_not_called()


@pytest.mark.parametrize(
    ('worker_name', 'operation', 'extra'),
    [
        ('validate_integration_instance', 'full_validation', {}),
        ('validate_integration_binding', 'binding_validation', {'binding_id': 7}),
        ('refresh_integration_runtime_instance', 'runtime_refresh', {}),
    ],
)
def test_initial_progress_defect_finalizes_and_releases_without_provider_call(
    monkeypatch, worker_name, operation, extra
):
    session = Mock()
    monkeypatch.setattr(tasks, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(tasks, '_canceled_before_worker_start', lambda _task_id: False)
    monkeypatch.setattr(tasks, '_store_progress', Mock(side_effect=LookupError('fixture implementation defect')))
    monkeypatch.setattr(tasks, '_persist_failure_observation', Mock())
    monkeypatch.setattr(tasks, '_record_completion', Mock(return_value=None))
    monkeypatch.setattr(tasks, '_store_metadata_safely', Mock())
    finalize = Mock(return_value={'status': 'error'})
    release = Mock()
    provider = Mock()
    monkeypatch.setattr(tasks, 'final_payload', finalize)
    monkeypatch.setattr(tasks, '_release_job_safely', release)
    monkeypatch.setattr(tasks, 'get_integration', provider)
    worker = getattr(tasks, worker_name)
    worker.push_request(id='fixture-task')
    try:
        result = worker.run(
            integration_type='metrics_source',
            integration_instance_id=1,
            requested_by_user_id=None,
            **extra,
        )
    finally:
        worker.pop_request()
    assert result == {'status': 'error'}
    session.rollback.assert_called_once_with()
    provider.assert_not_called()
    finalize.assert_called_once()
    assert finalize.call_args.kwargs['status'] == 'error'
    release.assert_called_once()
    assert release.call_args.kwargs['operation'] == operation
    assert release.call_args.kwargs['task_id'] == 'fixture-task'
