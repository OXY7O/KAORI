"""Consolidated preparation and committed identity regressions."""

from asyncio import CancelledError
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import active_readiness, transition_coordinator, transition_intent
from app.artifact_storage.runtime_state import RuntimeSelection


def test_committed_fingerprint_is_epoch_and_revision_scoped(monkeypatch):
    profile = SimpleNamespace(revision='a' * 32, verified_digest='b' * 64)
    monkeypatch.setattr(active_readiness, 'require_local_profile', lambda *_: profile)
    selected = RuntimeSelection('committed', 'local', None, 1)
    before = active_readiness.committed_fingerprint('report', selected, 'local')
    assert before != active_readiness.committed_fingerprint(
        'report', RuntimeSelection('committed', 'local', None, 2), 'local'
    )
    profile.revision = 'c' * 32
    assert before != active_readiness.committed_fingerprint('report', selected, 'local')
    with pytest.raises(ValueError):
        active_readiness.committed_fingerprint('report', selected, 's3')


def test_fenced_status_does_not_consult_legacy():
    result = active_readiness.committed_report_status(RuntimeSelection('fenced', 's3', None, 3), 's3')
    assert result['write_available'] is False and result['read_available'] is False


@pytest.fixture
def preparation(monkeypatch):
    db = Mock()
    db.session.new = db.session.dirty = db.session.deleted = []
    monkeypatch.setattr(transition_coordinator, 'db', db)
    monkeypatch.setattr(transition_coordinator, 'storage_runtime_lock', lambda *a, **kw: nullcontext())
    monkeypatch.setattr(transition_coordinator, 'require_transition_quiescence', Mock())
    monkeypatch.setattr(transition_coordinator, 'stage_transition_intent', Mock(return_value=('a' * 32, {})))
    monkeypatch.setattr(transition_coordinator, '_registry_rows', Mock(return_value=[]))
    monkeypatch.setattr(transition_coordinator, 'stage_managed_local_profile', Mock())
    monkeypatch.setattr(
        transition_coordinator, 'stage_initial_artifact_bindings', Mock(return_value=({'reference_count': 0}, {}))
    )
    monkeypatch.setattr(transition_coordinator, 'stage_requested_target_readiness', Mock())
    monkeypatch.setattr(
        transition_coordinator, 'require_requested_target_readiness', Mock(return_value={'verified': True})
    )
    failure = Mock()
    monkeypatch.setattr(transition_coordinator, 'stage_transition_failure', failure)
    return db, failure


def _prepare():
    return transition_coordinator.prepare_initial_transition(
        'report',
        backend='local',
        revision=None,
        retained_s3_revision=None,
        expected_epoch=0,
        actor_id=1,
    )


def test_preparation_commits_intent_and_evidence_without_activation(preparation):
    db, failure = preparation
    result = _prepare()
    assert result['outcome'] == 'prepared_not_activated' and result['phase'] == 'draining'
    assert db.session.commit.call_count == 2
    failure.assert_not_called()


def test_failure_preserves_durable_fence(preparation):
    db, failure = preparation
    transition_coordinator.stage_requested_target_readiness.side_effect = RuntimeError('probe failed')
    with pytest.raises(RuntimeError, match='probe failed'):
        _prepare()
    db.session.rollback.assert_called_once()
    failure.assert_called_once_with('report', transition_id='a' * 32, expected_epoch=1, actor_id=1)
    assert db.session.commit.call_count == 2


@pytest.mark.parametrize('source', ['initial', 'committed'])
@pytest.mark.parametrize('phase', ['intent', 'qualification', 'failure_record'])
def test_cancelled_preparation_releases_transaction_before_unlock(preparation, monkeypatch, source, phase):
    db, failure = preparation
    events = []
    cancellation = CancelledError('storage preparation interrupted')

    @contextmanager
    def scope(domain, *, exclusive):
        assert domain == 'report' and exclusive
        events.append('lock')
        try:
            yield
        finally:
            events.append('unlock')

    def interrupt():
        raise cancellation

    def commit():
        events.append('commit_attempt')
        if phase == 'intent' or (phase == 'failure_record' and events.count('commit_attempt') == 2):
            interrupt()

    def stage_readiness(*args, **kwargs):
        events.append('qualify')
        if phase == 'qualification':
            interrupt()
        raise OSError('qualification failed')

    monkeypatch.setattr(transition_coordinator, 'storage_runtime_lock', scope)
    monkeypatch.setattr(
        transition_coordinator,
        '_locked_state',
        Mock(return_value=SimpleNamespace(active_source='committed', active_receipt={})),
    )
    monkeypatch.setattr(transition_coordinator, 'bound_estate_fingerprint', Mock(return_value='estate'))
    transition_coordinator.stage_requested_target_readiness.side_effect = stage_readiness
    db.session.commit.side_effect = commit
    db.session.rollback.side_effect = lambda: events.append('rollback')
    failure.side_effect = lambda *args, **kwargs: events.append('record_failure')

    with pytest.raises(CancelledError) as raised:
        if source == 'initial':
            _prepare()
        else:
            transition_coordinator.prepare_committed_transition(
                'report', backend='s3', revision='b' * 32, expected_epoch=0, actor_id=1
            )
    assert raised.value is cancellation
    expected = {
        'intent': ['commit_attempt', 'rollback'],
        'qualification': ['commit_attempt', 'qualify', 'rollback'],
        'failure_record': ['commit_attempt', 'qualify', 'rollback', 'record_failure', 'commit_attempt', 'rollback'],
    }
    assert events == ['lock', *expected[phase], 'unlock']
    if phase == 'failure_record':
        failure.assert_called_once_with('report', transition_id='a' * 32, expected_epoch=1, actor_id=1)
    else:
        failure.assert_not_called()


@pytest.mark.parametrize('observations', [(7,), (None, 7), (None, None, 'archive')])
def test_non_quiescent_operation_estate_denied(monkeypatch, observations):
    session = Mock()
    session.scalar.side_effect = observations
    monkeypatch.setattr(transition_intent, 'db', SimpleNamespace(session=session))
    with pytest.raises(ValueError, match='not quiescent'):
        transition_intent.require_transition_quiescence()
    assert session.scalar.call_count == len(observations)


def test_quiescent_operation_estate_admitted(monkeypatch):
    session = Mock()
    session.scalar.side_effect = [None, None, None]
    monkeypatch.setattr(transition_intent, 'db', SimpleNamespace(session=session))
    transition_intent.require_transition_quiescence()
    assert session.scalar.call_count == 3


def test_preparation_rejects_active_estate_before_intent(preparation):
    db, failure = preparation
    transition_coordinator.require_transition_quiescence.side_effect = ValueError('Operation estate is not quiescent.')
    with pytest.raises(ValueError, match='not quiescent'):
        _prepare()
    transition_coordinator.stage_transition_intent.assert_not_called()
    failure.assert_not_called()
    db.session.commit.assert_not_called()
    db.session.rollback.assert_called_once()


def test_commit_rechecks_estate_after_staging(monkeypatch):
    db = Mock()
    db.session.new = db.session.dirty = db.session.deleted = []
    monkeypatch.setattr(transition_coordinator, 'db', db)
    monkeypatch.setattr(transition_coordinator, 'storage_runtime_lock', lambda *a, **kw: nullcontext())
    monkeypatch.setattr(
        transition_coordinator,
        'require_transition_quiescence',
        Mock(
            side_effect=[None, ValueError('Operation estate is not quiescent.')],
        ),
    )
    stage = Mock(return_value={'domain': 'report'})
    monkeypatch.setattr(transition_coordinator, '_stage_prepared_selection', stage)
    with pytest.raises(ValueError, match='not quiescent'):
        transition_coordinator.commit_prepared_selection(
            'report',
            transition_id='a' * 32,
            expected_epoch=1,
            actor_id=1,
        )
    stage.assert_called_once()
    db.session.commit.assert_not_called()
    db.session.rollback.assert_called_once()
