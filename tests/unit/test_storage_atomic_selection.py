"""Atomic selection receipts and retained-state recheck."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from app.artifact_storage import active_readiness, runtime_state, transition_coordinator
from app.artifact_storage.transition_readiness import _identity


def _receipt():
    return {
        'schema_version': 1, 'domain': 'report', 'backend': 's3', 'revision': 'a' * 32,
        'target_revision': 'a' * 32, 'target_digest': 'b' * 64, 'epoch': 2,
        'transition_id': 'c' * 32, 'estate_fingerprint': 'd' * 64,
        'prepared_fingerprint': _identity('report', 'c' * 32, 1, ('s3', 'a' * 32, 'b' * 64))['fingerprint'],
        'previous': {'source': 'legacy', 'backend': None, 'revision': None, 'target_digest': None},
    }


def test_shared_runtime_requires_exact_atomic_receipt():
    connection = MagicMock()
    row = {'active_source': 'committed', 'active_backend': 's3', 'active_revision': 'a' * 32,
           'phase': 'idle', 'epoch': 2, 'active_receipt': _receipt()}
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = row
    selected = runtime_state.require_runtime_open(connection, 'report')
    assert selected.target_digest == 'b' * 64
    for change in (
        {'active_receipt': None}, {'epoch': 3}, {'phase': 'draining'}, {'active_revision': 'f' * 32},
        {'active_receipt': {**_receipt(), 'prepared_fingerprint': 'f' * 64}},
    ):
        connection.execute.return_value.mappings.return_value.one_or_none.return_value = {**row, **change}
        with pytest.raises(runtime_state.StorageRuntimeFenced):
            runtime_state.require_runtime_open(connection, 'report')


def test_atomic_selection_stages_selector_receipt_and_audit(monkeypatch):
    row = SimpleNamespace(active_source='legacy', active_backend=None, active_revision=None, active_receipt=None,
                          requested_backend='s3', requested_revision='a' * 32, phase='draining', epoch=1,
                          transition_id='c' * 32, target_readiness={})
    proof = {'backend': 's3', 'revision': 'a' * 32, 'target_digest': 'b' * 64,
             'estate_fingerprint': 'd' * 64, 'fingerprint': _receipt()['prepared_fingerprint']}
    monkeypatch.setattr(transition_coordinator, '_locked_authority', Mock(return_value=row))
    monkeypatch.setattr(transition_coordinator, 'require_requested_target_readiness', Mock(return_value=proof))
    monkeypatch.setattr(transition_coordinator, 'bound_estate_fingerprint', Mock(return_value='d' * 64))
    audit = Mock()
    monkeypatch.setattr(transition_coordinator, 'stage_operational_activity', audit)
    receipt = transition_coordinator._stage_prepared_selection(
        'report', transition_id='c' * 32, expected_epoch=1, actor_id=1,
    )
    assert receipt == _receipt() == row.active_receipt
    assert row.active_source == 'committed' and row.phase == 'idle' and row.epoch == 2
    assert row.target_readiness is None and row.transition_id is None
    audit.assert_called_once()


def test_changed_retained_estate_does_not_select(monkeypatch):
    row = SimpleNamespace(active_source='legacy', phase='draining', epoch=1)
    monkeypatch.setattr(transition_coordinator, '_locked_authority', Mock(return_value=row))
    monkeypatch.setattr(transition_coordinator, 'require_requested_target_readiness', Mock(return_value={'estate_fingerprint': 'a'}))
    monkeypatch.setattr(transition_coordinator, 'bound_estate_fingerprint', Mock(return_value='b'))
    with pytest.raises(ValueError, match='Retained estate'):
        transition_coordinator._stage_prepared_selection(
            'report', transition_id='c' * 32, expected_epoch=1, actor_id=1,
        )
    assert row.active_source == 'legacy' and row.phase == 'draining'


def test_failed_committed_recovery_requalifies_previous_target(monkeypatch):
    row = SimpleNamespace(
        active_source='committed', active_backend='s3', active_revision='a' * 32, active_receipt=_receipt(),
        phase='failed', epoch=4, transition_id='f' * 32, requested_backend='local', requested_revision=None,
        target_readiness=None,
    )
    db = Mock()
    db.session.new = db.session.dirty = db.session.deleted = []
    monkeypatch.setattr(transition_coordinator, 'db', db)
    monkeypatch.setattr(transition_coordinator, 'storage_runtime_lock', lambda *a, **kw: nullcontext())
    monkeypatch.setattr(transition_coordinator, '_locked_state', Mock(return_value=row))
    monkeypatch.setattr(transition_coordinator, 'bound_estate_fingerprint', Mock(return_value='d' * 64))
    monkeypatch.setattr(active_readiness, '_profile', Mock(return_value=('s3', 'a' * 32, 'b' * 64)))
    probe = Mock()
    monkeypatch.setattr(transition_coordinator, '_probe', probe)
    monkeypatch.setattr(transition_coordinator, 'stage_operational_activity', Mock())
    receipt = transition_coordinator.recover_failed_committed_transition(
        'report', transition_id='f' * 32, expected_epoch=4, actor_id=1,
    )
    assert row.phase == 'idle' and row.epoch == 5 and row.active_receipt == receipt
    assert row.active_backend == 's3' and row.active_revision == 'a' * 32
    assert row.transition_id is None and receipt['previous'] == _receipt()['previous']
    probe.assert_called_once_with('report', ('s3', 'a' * 32, 'b' * 64))
    db.session.commit.assert_called_once()


def test_failed_legacy_recovery_is_not_implicit(monkeypatch):
    row = SimpleNamespace(active_source='legacy', phase='failed', transition_id='f' * 32, active_receipt=None)
    db = Mock()
    db.session.new = db.session.dirty = db.session.deleted = []
    monkeypatch.setattr(transition_coordinator, 'db', db)
    monkeypatch.setattr(transition_coordinator, 'storage_runtime_lock', lambda *a, **kw: nullcontext())
    monkeypatch.setattr(transition_coordinator, '_locked_state', Mock(return_value=row))
    probe = Mock()
    monkeypatch.setattr(transition_coordinator, '_probe', probe)
    with pytest.raises(ValueError, match='unqualified'):
        transition_coordinator.recover_failed_committed_transition(
            'report', transition_id='f' * 32, expected_epoch=4, actor_id=1,
        )
    probe.assert_not_called()
    db.session.commit.assert_not_called()
