"""Fleet admission remains durable and does not drop targets on internal defects."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.kubernetes.cluster import sync_jobs, sync_state


@pytest.fixture
def fleet(monkeypatch):
    clusters = [SimpleNamespace(id='a', name='Cluster A'), SimpleNamespace(id='b', name='Cluster B')]
    query = Mock()
    query.order_by.return_value.all.return_value = clusters
    column = Mock()
    monkeypatch.setattr(sync_jobs, 'Cluster', SimpleNamespace(query=query, id=column, name=column))
    resolver = Mock()
    monkeypatch.setattr(sync_jobs, 'connection_for_cluster', resolver)
    enqueue = Mock()
    monkeypatch.setattr(sync_jobs, 'enqueue_canonical_job', enqueue)
    return resolver, enqueue


def test_only_known_missing_binding_can_be_skipped(fleet):
    resolver, enqueue = fleet
    resolver.side_effect = [sync_jobs.KubernetesBindingUnavailable('missing'), object()]
    assert sync_jobs.build_fleet_inventory_targets(log_skipped=False) == [
        {'cluster_id': 'b', 'cluster_name': 'Cluster B'}
    ]
    assert resolver.call_count == 2
    enqueue.assert_not_called()


@pytest.mark.parametrize(
    'error,expected',
    [
        (sync_jobs.KubernetesBindingUnavailable('missing'), sync_jobs.NoEligibleInventoryTargets),
        (RuntimeError('internal resolver defect'), RuntimeError),
    ],
)
def test_fleet_does_not_dispatch_when_readiness_cannot_be_established(fleet, error, expected):
    resolver, enqueue = fleet
    resolver.side_effect = error
    with pytest.raises(expected) as caught:
        sync_jobs.enqueue_all_cluster_inventory_sync(requested_by_user_id=None)
    if expected is RuntimeError:
        assert caught.value is error
    enqueue.assert_not_called()


@pytest.mark.parametrize('has_durable_job', [True, False])
def test_durable_job_precedes_legacy_marker(monkeypatch, has_durable_job):
    query = Mock()
    query.filter.return_value.order_by.return_value.first.return_value = (
        SimpleNamespace(celery_task_id='durable-task') if has_durable_job else None
    )
    order = Mock()
    monkeypatch.setattr(
        sync_state, 'JobExecution', SimpleNamespace(query=query, operation='op', status=Mock(), created_at=order)
    )
    client = Mock()
    client.get.return_value = 'legacy-task'
    redis_client = Mock(return_value=client)
    monkeypatch.setattr(sync_state, '_redis_client', redis_client)
    assert sync_state.get_active_cluster_sync_task_id() == ('durable-task' if has_durable_job else 'legacy-task')
    if has_durable_job:
        redis_client.assert_not_called()
    else:
        client.get.assert_called_once_with(sync_state.CLUSTER_SYNC_LOCK_KEY)


@pytest.mark.parametrize('matched', [True, False])
def test_terminal_marker_refresh_uses_owner_only_expire_without_acquisition(monkeypatch, matched):
    redis_client = Mock()
    redis_client.eval.return_value = int(matched)
    monkeypatch.setattr(sync_state, '_redis_client', lambda: redis_client)
    monkeypatch.setattr(sync_state, '_completed_ttl_seconds', lambda: 60)
    assert sync_state.mark_cluster_sync_completed('terminal-task') is matched
    redis_client.eval.assert_called_once_with(
        sync_state._COMPARE_EXPIRE_SCRIPT, 1, sync_state.CLUSTER_SYNC_LOCK_KEY, 'terminal-task', '60'
    )
    assert "redis.call('get', KEYS[1]) == ARGV[1]" in sync_state._COMPARE_EXPIRE_SCRIPT
    redis_client.set.assert_not_called()
