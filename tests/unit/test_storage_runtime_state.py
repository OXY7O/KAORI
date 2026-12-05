"""Persistent authority must not implicitly activate or fall back."""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from app.artifact_storage import runtime_state, transition_intent


@pytest.mark.parametrize(
    'state',
    [
        None,
        {'active_source': 'legacy', 'active_backend': None, 'active_revision': None, 'phase': 'draining'},
        {'active_source': 'legacy', 'active_backend': None, 'active_revision': None, 'phase': 'failed'},
        {'active_source': 'committed', 'active_backend': 'local', 'active_revision': None, 'phase': 'idle'},
        {'active_source': 'committed', 'active_backend': 's3', 'active_revision': 'a' * 32, 'phase': 'idle'},
    ],
)
def test_legacy_runtime_denies_unadmitted_authority(state):
    connection = MagicMock()
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = state
    with pytest.raises(runtime_state.StorageRuntimeFenced):
        runtime_state.require_legacy_runtime_open(connection, 'report')


def test_legacy_runtime_reads_domain_specific_committed_state():
    connection = MagicMock()
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = {
        'active_source': 'legacy',
        'active_backend': None,
        'active_revision': None,
        'phase': 'idle',
        'epoch': 4,
    }
    assert runtime_state.require_legacy_runtime_open(connection, 'archive') == runtime_state.RuntimeSelection(
        'legacy',
        None,
        None,
        4,
    )
    assert connection.execute.call_args.args[1] == {'domain': 'archive'}


@pytest.fixture
def intent(monkeypatch):
    row = SimpleNamespace(
        active_source='legacy',
        phase='idle',
        epoch=0,
        transition_id=None,
        requested_backend=None,
        requested_revision=None,
        updated_at=None,
        active_backend=None,
        active_revision=None,
        target_readiness=None,
        active_receipt=None,
    )
    session = MagicMock()
    session.scalars.return_value.one_or_none.return_value = row
    monkeypatch.setattr(transition_intent, 'db', SimpleNamespace(session=session))
    lock = Mock()
    monkeypatch.setattr(transition_intent, 'require_exclusive_runtime_lock', lock)
    verify = Mock()
    monkeypatch.setattr(transition_intent, 'require_verified_committed_generation', verify)
    audit = Mock(return_value={'status': 'info'})
    monkeypatch.setattr(transition_intent, 'stage_operational_activity', audit)
    return row, session, lock, verify, audit


def test_stage_exact_revision_without_activating_or_committing(intent):
    row, session, lock, verify, audit = intent
    token, feedback = transition_intent.stage_transition_intent(
        'report',
        backend='s3',
        revision='a' * 32,
        expected_epoch=0,
        actor_id=1,
    )
    lock.assert_called_once_with('report')
    verify.assert_called_once_with('report', 'a' * 32)
    assert row.phase == 'draining' and row.epoch == 1 and row.transition_id == token
    assert row.active_source == 'legacy' and row.active_backend is None
    assert feedback == {'status': 'info'}
    assert audit.call_args.kwargs['metadata']['transition_id'] == token
    session.commit.assert_not_called()


def test_abort_exact_pending_intent_and_reject_stale_replay(intent):
    row, session, _, _, _ = intent
    token, _ = transition_intent.stage_transition_intent(
        'archive',
        backend='local',
        revision=None,
        expected_epoch=0,
        actor_id=1,
    )
    transition_intent.stage_pre_activation_abort(
        'archive',
        transition_id=token,
        expected_epoch=1,
        actor_id=1,
    )
    assert row.phase == 'idle' and row.epoch == 2 and row.transition_id is None
    with pytest.raises(ValueError):
        transition_intent.stage_pre_activation_abort(
            'archive',
            transition_id=token,
            expected_epoch=1,
            actor_id=1,
        )
    session.commit.assert_not_called()


def test_abort_cannot_clear_failed_state(intent):
    row, _, _, _, _ = intent
    row.phase, row.transition_id = 'failed', 'a' * 32
    with pytest.raises(ValueError):
        transition_intent.stage_pre_activation_abort(
            'archive',
            transition_id=row.transition_id,
            expected_epoch=0,
            actor_id=1,
        )
    assert row.phase == 'failed'


def test_unverified_revision_does_not_stage_intent(intent):
    row, _, _, verify, audit = intent
    verify.side_effect = ValueError('Unverified')
    with pytest.raises(ValueError, match='Unverified'):
        transition_intent.stage_transition_intent(
            'report',
            backend='s3',
            revision='a' * 32,
            expected_epoch=0,
            actor_id=1,
        )
    assert row.phase == 'idle' and row.epoch == 0
    audit.assert_not_called()


def test_failed_transition_retains_target_and_cannot_be_aborted(intent):
    row, session, _, _, audit = intent
    token, _ = transition_intent.stage_transition_intent(
        'report',
        backend='s3',
        revision='a' * 32,
        expected_epoch=0,
        actor_id=1,
    )
    transition_intent.stage_transition_failure(
        'report',
        transition_id=token,
        expected_epoch=1,
        actor_id=1,
    )
    assert row.phase == 'failed' and row.epoch == 2
    assert row.requested_revision == 'a' * 32 and row.transition_id == token
    assert audit.call_args.kwargs['status'] == 'error'
    with pytest.raises(ValueError):
        transition_intent.stage_pre_activation_abort(
            'report',
            transition_id=token,
            expected_epoch=2,
            actor_id=1,
        )
    session.commit.assert_not_called()


def test_abort_denies_prepared_target_receipt(intent):
    row, session, _, _, _ = intent
    token, _ = transition_intent.stage_transition_intent(
        'report',
        backend='local',
        revision=None,
        expected_epoch=0,
        actor_id=1,
    )
    row.target_readiness = {'verified': True}
    with pytest.raises(ValueError, match='cannot be aborted'):
        transition_intent.stage_pre_activation_abort(
            'report',
            transition_id=token,
            expected_epoch=1,
            actor_id=1,
        )
    assert row.phase == 'draining'
    session.commit.assert_not_called()
