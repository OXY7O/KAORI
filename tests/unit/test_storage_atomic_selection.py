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


@pytest.mark.parametrize(('phase', 'epoch', 'recover'), [
    ('failed', 4, transition_coordinator.recover_failed_committed_transition),
    ('draining', 3, transition_coordinator.recover_interrupted_committed_transition),
])
def test_committed_recovery_requalifies_previous_target(monkeypatch, phase, epoch, recover):
    row = SimpleNamespace(
        active_source='committed', active_backend='s3', active_revision='a' * 32, active_receipt=_receipt(),
        phase=phase, epoch=epoch, transition_id='f' * 32, requested_backend='local', requested_revision=None,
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
    receipt = recover('report', transition_id='f' * 32, expected_epoch=epoch, actor_id=1)
    assert row.phase == 'idle' and row.epoch == epoch + 1 and row.active_receipt == receipt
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


@pytest.mark.parametrize('domain', ['report', 'archive'])
@pytest.mark.parametrize('existing', [True, False])
def test_committed_local_target_qualification(monkeypatch, domain, existing):
    row = SimpleNamespace(active_backend='s3', active_receipt=_receipt())
    db = Mock()
    db.session.get.return_value = object() if existing else None
    monkeypatch.setattr(transition_coordinator, 'db', db)
    stage = Mock()
    require = Mock()
    monkeypatch.setattr(transition_coordinator, 'stage_managed_local_profile', stage)
    monkeypatch.setattr(transition_coordinator, 'require_local_profile', require)
    transition_coordinator._qualify_committed_local_target(domain, row, actor_id=1)
    require.assert_called_once_with(domain)
    if existing:
        stage.assert_not_called()
        db.session.flush.assert_not_called()
    else:
        stage.assert_called_once_with(domain, actor_id=1, managed_only=True)
        db.session.flush.assert_called_once()


@pytest.mark.parametrize(('backend', 'prior'), [('local', 's3'), ('s3', 'local')])
def test_missing_current_or_previous_local_profile_cannot_be_recreated(monkeypatch, backend, prior):
    row = SimpleNamespace(active_backend=backend, active_receipt={'previous': {'backend': prior}})
    db = Mock()
    db.session.get.return_value = None
    monkeypatch.setattr(transition_coordinator, 'db', db)
    stage = Mock()
    monkeypatch.setattr(transition_coordinator, 'stage_managed_local_profile', stage)
    with pytest.raises(ValueError, match='Previously selected Local profile'):
        transition_coordinator._qualify_committed_local_target('report', row, actor_id=1)
    stage.assert_not_called()


def test_interrupted_recovery_denies_inexact_epoch(monkeypatch):
    row = SimpleNamespace(
        active_source='committed', active_backend='s3', active_revision='a' * 32,
        active_receipt=_receipt(), phase='draining', transition_id='f' * 32,
    )
    db = Mock()
    db.session.new = db.session.dirty = db.session.deleted = []
    monkeypatch.setattr(transition_coordinator, 'db', db)
    monkeypatch.setattr(transition_coordinator, 'storage_runtime_lock', lambda *a, **kw: nullcontext())
    monkeypatch.setattr(transition_coordinator, '_locked_state', Mock(return_value=row))
    probe = Mock()
    monkeypatch.setattr(transition_coordinator, '_probe', probe)
    with pytest.raises(ValueError, match='unqualified'):
        transition_coordinator.recover_interrupted_committed_transition(
            'report', transition_id='f' * 32, expected_epoch=4, actor_id=1,
        )
    probe.assert_not_called()
    db.session.commit.assert_not_called()
