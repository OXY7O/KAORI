"""Supplemental inventory sync reads preserve durable job evidence on expected faults."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from redis.exceptions import RedisError

from app.kubernetes.cluster import individual_sync_state, sync_state


@pytest.fixture(params=[sync_state, individual_sync_state], ids=['fleet', 'individual'])
def sync_module(request):
    return request.param


@pytest.fixture
def polling_app():
    app = Flask(__name__)
    app.config['REDIS_URL'] = 'redis://fixture.invalid'
    app.extensions['celery'] = SimpleNamespace(
        AsyncResult=lambda _task_id: SimpleNamespace(state='PENDING', info={}, result=None)
    )
    return app


@pytest.fixture
def durable_job(monkeypatch, sync_module):
    job = SimpleNamespace(
        celery_task_id='fixture-task',
        status='running',
        payload_json={'_progress': {'percent': 40, 'stage': 'Inventory'}},
        queued_at=None,
        started_at=None,
        completed_at=None,
        requested_by_user_id=7,
        scope_key='fixture-cluster',
        progress_message='Committed progress',
        progress_current=2,
        progress_total=5,
        result_summary_json=None,
    )
    model = Mock()
    model.query.filter_by.return_value.first.return_value = job
    monkeypatch.setattr(sync_module, 'JobExecution', model)
    return job


@pytest.mark.parametrize(
    'error',
    [
        RedisError('fixture Redis failure'),
        sync_state.ClusterSyncMetadataUnavailable('fixture unavailable configuration'),
        UnicodeDecodeError('utf-8', bytes([255]), 0, 1, 'fixture decode failure'),
    ],
)
def test_snapshot_expected_supplemental_read_fault_keeps_durable_progress(
    monkeypatch, sync_module, polling_app, durable_job, error
):
    monkeypatch.setattr(sync_module, '_redis_client', Mock(side_effect=error))
    build = (
        sync_state.build_cluster_sync_snapshot
        if sync_module is sync_state
        else individual_sync_state.build_individual_sync_snapshot
    )
    with polling_app.app_context():
        snapshot = build('fixture-task')
    assert snapshot['celery_state'] == 'PROGRESS'
    assert snapshot['is_active'] is True
    assert snapshot['progress_percent'] == 40
    assert snapshot['requested_by_user_id'] == 7
    assert snapshot['message'] == 'Committed progress'


def test_snapshot_unexpected_fault_reaches_request_owner(monkeypatch, sync_module, polling_app, durable_job):
    monkeypatch.setattr(sync_module, '_redis_client', Mock(side_effect=LookupError('fixture defect')))
    build = (
        sync_state.build_cluster_sync_snapshot
        if sync_module is sync_state
        else individual_sync_state.build_individual_sync_snapshot
    )
    with polling_app.app_context(), pytest.raises(LookupError, match='fixture defect'):
        build('fixture-task')


def test_missing_redis_configuration_is_typed(sync_module, polling_app):
    polling_app.config.pop('REDIS_URL')
    with polling_app.app_context(), pytest.raises(sync_state.ClusterSyncMetadataUnavailable):
        sync_module._redis_client()


def test_invalid_redis_configuration_is_typed(monkeypatch, sync_module, polling_app):
    monkeypatch.setattr(sync_module.Redis, 'from_url', Mock(side_effect=ValueError('fixture invalid URL')))
    with polling_app.app_context(), pytest.raises(sync_state.ClusterSyncMetadataUnavailable):
        sync_module._redis_client()


@pytest.mark.parametrize('unexpected', [False, True])
def test_fleet_legacy_lock_lookup_failure(monkeypatch, unexpected):
    model = Mock()
    model.query.filter.return_value.order_by.return_value.first.return_value = None
    monkeypatch.setattr(sync_state, 'JobExecution', model)
    error = LookupError('fixture defect') if unexpected else RedisError('fixture unavailable')
    monkeypatch.setattr(sync_state, '_redis_client', Mock(side_effect=error))
    if unexpected:
        with pytest.raises(LookupError, match='fixture defect'):
            sync_state.get_active_cluster_sync_task_id()
    else:
        assert sync_state.get_active_cluster_sync_task_id() is None


@pytest.mark.parametrize('unexpected', [False, True])
def test_individual_tracking_retains_durable_task_on_redis_failure(monkeypatch, unexpected):
    model = Mock()
    query = model.query.join.return_value.filter.return_value.order_by.return_value.limit.return_value
    query.all.return_value = [SimpleNamespace(celery_task_id='fixture-task')]
    monkeypatch.setattr(individual_sync_state, 'JobExecution', model)
    monkeypatch.setattr(individual_sync_state, 'JobExecutionSubscriber', Mock())
    error = LookupError('fixture defect') if unexpected else RedisError('fixture unavailable')
    monkeypatch.setattr(individual_sync_state, '_redis_client', Mock(side_effect=error))
    if unexpected:
        with pytest.raises(LookupError, match='fixture defect'):
            individual_sync_state.get_tracked_individual_sync_task_ids(7)
    else:
        assert individual_sync_state.get_tracked_individual_sync_task_ids(7) == ['fixture-task']
