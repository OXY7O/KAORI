"""Atomic selection receipts and retained-state recheck."""

from asyncio import CancelledError
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from flask import Flask

from app.artifact_storage import active_readiness, configuration, runtime_state, transition_coordinator
from app.artifact_storage.transition_readiness import _identity


def _receipt():
    return {
        'schema_version': 1,
        'domain': 'report',
        'backend': 's3',
        'revision': 'a' * 32,
        'target_revision': 'a' * 32,
        'target_digest': 'b' * 64,
        'epoch': 2,
        'transition_id': 'c' * 32,
        'estate_fingerprint': 'd' * 64,
        'prepared_fingerprint': _identity('report', 'c' * 32, 1, ('s3', 'a' * 32, 'b' * 64))['fingerprint'],
        'previous': {'source': 'legacy', 'backend': None, 'revision': None, 'target_digest': None},
    }


def test_shared_runtime_requires_exact_atomic_receipt():
    connection = MagicMock()
    row = {
        'active_source': 'committed',
        'active_backend': 's3',
        'active_revision': 'a' * 32,
        'phase': 'idle',
        'epoch': 2,
        'active_receipt': _receipt(),
    }
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = row
    selected = runtime_state.require_runtime_open(connection, 'report')
    assert selected.target_digest == 'b' * 64
    for change in (
        {'active_receipt': None},
        {'epoch': 3},
        {'phase': 'draining'},
        {'active_revision': 'f' * 32},
        {'active_receipt': {**_receipt(), 'prepared_fingerprint': 'f' * 64}},
    ):
        connection.execute.return_value.mappings.return_value.one_or_none.return_value = {**row, **change}
        with pytest.raises(runtime_state.StorageRuntimeFenced):
            runtime_state.require_runtime_open(connection, 'report')


@pytest.mark.parametrize(
    ('schema_version', 'estate_fingerprint'),
    [
        (1, None),
        (1, 'not-a-digest'),
        (1, 'A' * 64),
        (2, 'd' * 64),
        (3, None),
        (True, 'd' * 64),
    ],
)
def test_committed_receipt_rejects_invalid_estate_evidence(schema_version, estate_fingerprint):
    receipt = {**_receipt(), 'schema_version': schema_version, 'estate_fingerprint': estate_fingerprint}
    with pytest.raises(runtime_state.StorageRuntimeFenced, match='activation receipt is unqualified'):
        runtime_state.require_committed_selection('report', 's3', 'a' * 32, 2, receipt)


def test_atomic_selection_stages_selector_receipt_and_audit(monkeypatch):
    row = SimpleNamespace(
        active_source='legacy',
        active_backend=None,
        active_revision=None,
        active_receipt=None,
        requested_backend='s3',
        requested_revision='a' * 32,
        phase='draining',
        epoch=1,
        transition_id='c' * 32,
        target_readiness={},
    )
    proof = {
        'backend': 's3',
        'revision': 'a' * 32,
        'target_digest': 'b' * 64,
        'estate_fingerprint': 'd' * 64,
        'fingerprint': _receipt()['prepared_fingerprint'],
    }
    monkeypatch.setattr(transition_coordinator, '_locked_authority', Mock(return_value=row))
    monkeypatch.setattr(transition_coordinator, 'require_requested_target_readiness', Mock(return_value=proof))
    monkeypatch.setattr(transition_coordinator, 'bound_estate_fingerprint', Mock(return_value='d' * 64))
    audit = Mock()
    monkeypatch.setattr(transition_coordinator, 'stage_operational_activity', audit)
    receipt = transition_coordinator._stage_prepared_selection(
        'report',
        transition_id='c' * 32,
        expected_epoch=1,
        actor_id=1,
    )
    assert receipt == _receipt() == row.active_receipt
    assert row.active_source == 'committed' and row.phase == 'idle' and row.epoch == 2
    assert row.target_readiness is None and row.transition_id is None
    audit.assert_called_once()


def test_changed_retained_estate_does_not_select(monkeypatch):
    row = SimpleNamespace(active_source='legacy', phase='draining', epoch=1)
    monkeypatch.setattr(transition_coordinator, '_locked_authority', Mock(return_value=row))
    monkeypatch.setattr(
        transition_coordinator, 'require_requested_target_readiness', Mock(return_value={'estate_fingerprint': 'a'})
    )
    monkeypatch.setattr(transition_coordinator, 'bound_estate_fingerprint', Mock(return_value='b'))
    with pytest.raises(ValueError, match='Retained estate'):
        transition_coordinator._stage_prepared_selection(
            'report',
            transition_id='c' * 32,
            expected_epoch=1,
            actor_id=1,
        )
    assert row.active_source == 'legacy' and row.phase == 'draining'


@pytest.fixture
def interrupted_fenced_commit(monkeypatch):
    events = []
    cancellation = CancelledError('storage commit interrupted')

    @contextmanager
    def scope(domain, *, exclusive):
        assert domain == 'report' and exclusive
        events.append('lock')
        try:
            yield
        finally:
            events.append('unlock')

    def interrupt():
        events.append('commit_attempt')
        raise cancellation

    db = Mock()
    db.session.new = db.session.dirty = db.session.deleted = []
    db.session.commit.side_effect = interrupt
    db.session.rollback.side_effect = lambda: events.append('rollback')
    monkeypatch.setattr(transition_coordinator, 'db', db)
    monkeypatch.setattr(transition_coordinator, 'storage_runtime_lock', scope)
    return events, cancellation


@pytest.mark.parametrize('operation', ['renew', 'select'])
def test_prepared_selection_interruption_rolls_back_before_unlock(monkeypatch, interrupted_fenced_commit, operation):
    events, cancellation = interrupted_fenced_commit
    receipt = _receipt()
    row = SimpleNamespace(target_readiness=receipt)
    monkeypatch.setattr(transition_coordinator, '_locked_authority', Mock(return_value=row))
    monkeypatch.setattr(
        transition_coordinator, 'bound_estate_fingerprint', Mock(return_value=receipt['estate_fingerprint'])
    )
    monkeypatch.setattr(transition_coordinator, 'stage_requested_target_readiness', Mock(return_value=(receipt, None)))
    monkeypatch.setattr(transition_coordinator, '_stage_prepared_selection', Mock(return_value=receipt))
    monkeypatch.setattr(transition_coordinator, 'require_transition_quiescence', Mock())
    target = (
        transition_coordinator.renew_prepared_transition
        if operation == 'renew'
        else transition_coordinator.commit_prepared_selection
    )
    with pytest.raises(CancelledError) as raised:
        target('report', transition_id='c' * 32, expected_epoch=1, actor_id=1)
    assert raised.value is cancellation
    assert events == ['lock', 'commit_attempt', 'rollback', 'unlock']


@pytest.mark.parametrize(
    ('phase', 'epoch', 'recover'),
    [
        ('failed', 4, transition_coordinator.recover_failed_committed_transition),
        ('draining', 3, transition_coordinator.recover_interrupted_committed_transition),
    ],
)
def test_committed_recovery_interruption_rolls_back_before_unlock(
    monkeypatch, interrupted_fenced_commit, phase, epoch, recover
):
    events, cancellation = interrupted_fenced_commit
    row = SimpleNamespace(
        active_source='committed',
        active_backend='s3',
        active_revision='a' * 32,
        active_receipt=_receipt(),
        phase=phase,
        transition_id='f' * 32,
    )
    monkeypatch.setattr(transition_coordinator, '_locked_state', Mock(return_value=row))
    monkeypatch.setattr(transition_coordinator, 'bound_estate_fingerprint', Mock(return_value='d' * 64))
    monkeypatch.setattr(active_readiness, '_profile', Mock(return_value=('s3', 'a' * 32, 'b' * 64)))
    monkeypatch.setattr(transition_coordinator, '_probe', Mock())
    monkeypatch.setattr(transition_coordinator, 'stage_operational_activity', Mock())
    with pytest.raises(CancelledError) as raised:
        recover('report', transition_id='f' * 32, expected_epoch=epoch, actor_id=1)
    assert raised.value is cancellation
    assert events == ['lock', 'commit_attempt', 'rollback', 'unlock']


@pytest.mark.parametrize(
    ('phase', 'epoch', 'recover'),
    [
        ('failed', 4, transition_coordinator.recover_failed_committed_transition),
        ('draining', 3, transition_coordinator.recover_interrupted_committed_transition),
    ],
)
def test_committed_recovery_requalifies_previous_target(monkeypatch, phase, epoch, recover):
    row = SimpleNamespace(
        active_source='committed',
        active_backend='s3',
        active_revision='a' * 32,
        active_receipt=_receipt(),
        phase=phase,
        epoch=epoch,
        transition_id='f' * 32,
        requested_backend='local',
        requested_revision=None,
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
            'report',
            transition_id='f' * 32,
            expected_epoch=4,
            actor_id=1,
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
        active_source='committed',
        active_backend='s3',
        active_revision='a' * 32,
        active_receipt=_receipt(),
        phase='draining',
        transition_id='f' * 32,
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
            'report',
            transition_id='f' * 32,
            expected_epoch=4,
            actor_id=1,
        )
    probe.assert_not_called()
    db.session.commit.assert_not_called()


def _fresh_authority():
    return SimpleNamespace(
        active_source='legacy',
        active_backend=None,
        active_revision=None,
        active_receipt=None,
        phase='idle',
        epoch=0,
        target_readiness=None,
        transition_id=None,
        requested_backend=None,
        requested_revision=None,
    )


@pytest.fixture
def fresh_local_bootstrap(monkeypatch, tmp_path):
    app = Flask(__name__, instance_path=str(tmp_path))
    authorities = {domain: _fresh_authority() for domain in ('archive', 'report')}
    db = Mock()
    db.session.get.return_value = SimpleNamespace(is_super_admin=True, is_active=True, is_external=False)
    db.session.scalar.return_value = None
    db.session.execute.return_value.first.return_value = None
    monkeypatch.setattr(configuration, 'db', db)
    monkeypatch.setattr(configuration, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(configuration, 'require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(configuration, '_locked_state', lambda domain, epoch: authorities[domain])
    monkeypatch.setattr(configuration, 'stage_operational_activity', Mock())

    def stage(domain, value, *, actor_id, fresh_bootstrap):
        assert fresh_bootstrap is True and actor_id == 1
        assert Path(value) == tmp_path / 'artifact-storage' / domain
        return SimpleNamespace(revision=('a' if domain == 'archive' else 'b') * 32, verified_digest='c' * 64)

    profile = Mock(side_effect=stage)
    monkeypatch.setattr(configuration, 'stage_configured_local_profile', profile)
    with app.app_context():
        yield authorities, db, profile, tmp_path


def test_fresh_storage_stages_both_exact_receipts_without_committing(fresh_local_bootstrap):
    authorities, db, profile, _ = fresh_local_bootstrap
    configuration.stage_fresh_local_storage(actor_id=1)
    assert profile.call_count == 2
    for domain, row in authorities.items():
        assert row.active_source == 'committed' and row.active_backend == 'local' and row.epoch == 1
        selected = runtime_state.require_committed_selection(domain, 'local', None, 1, row.active_receipt)
        assert selected.source == 'committed' and selected.target_digest == 'c' * 64
    db.session.commit.assert_not_called()


def test_fresh_storage_rejects_nonempty_registry_before_profile_io(fresh_local_bootstrap):
    _, db, profile, _ = fresh_local_bootstrap
    db.session.execute.return_value.first.return_value = object()
    with pytest.raises(ValueError, match='empty artifact and job registry'):
        configuration.stage_fresh_local_storage(actor_id=1)
    profile.assert_not_called()


def test_fresh_storage_rejects_preexisting_authority_before_profile_io(fresh_local_bootstrap):
    authorities, _, profile, _ = fresh_local_bootstrap
    authorities['report'].active_source = 'committed'
    with pytest.raises(ValueError, match='virgin storage authority'):
        configuration.stage_fresh_local_storage(actor_id=1)
    profile.assert_not_called()


def test_fresh_storage_rejects_existing_files_before_profile_io(fresh_local_bootstrap):
    _, _, profile, root = fresh_local_bootstrap
    destination = root / 'artifact-storage' / 'report'
    destination.mkdir(parents=True)
    artifact = destination / 'existing'
    artifact.write_bytes(b'keep')
    with pytest.raises(ValueError, match='empty managed domain directory'):
        configuration.stage_fresh_local_storage(actor_id=1)
    profile.assert_not_called()
    assert artifact.read_bytes() == b'keep'


@pytest.mark.parametrize(
    ('backend', 'previous', 'expected'),
    [
        ('local', None, True),
        ('s3', None, False),
        ('local', {'config_fingerprint': 'exact', 'source': 'manual_verification_failure'}, False),
        ('s3', {'config_fingerprint': 'exact', 'source': 'manual_verification_failure'}, False),
        (
            'local',
            {
                'config_fingerprint': 'changed',
                'source': 'periodic',
                'write_available': True,
                'readback_verified': True,
                'cleanup_confirmed': True,
            },
            False,
        ),
        (
            's3',
            {
                'config_fingerprint': 'exact',
                'source': 'manual_verification',
                'write_available': True,
                'readback_verified': True,
                'cleanup_confirmed': True,
            },
            True,
        ),
    ],
)
def test_committed_periodic_readiness_initializes_only_local(monkeypatch, backend, previous, expected):
    from app.artifact_storage import runtime_lock
    from app.bootstrap.storage_operations import register_storage_operations
    from app.reports.storage import state

    monkeypatch.setattr(runtime_lock, 'storage_runtime_lock', lambda domain: nullcontext())
    monkeypatch.setattr(state, 'get_shared_report_storage_status', Mock(return_value=previous))
    selected = runtime_state.RuntimeSelection(
        'committed', backend, None if backend == 'local' else 'a' * 32, 1, 'b' * 64
    )
    monkeypatch.setattr(active_readiness, 'runtime_selection', Mock(return_value=selected))
    monkeypatch.setattr(active_readiness, '_profile', Mock(return_value=(backend, 'a' * 32, 'b' * 64)))
    monkeypatch.setattr(active_readiness, 'committed_fingerprint', Mock(return_value='exact'))
    probe = Mock(return_value={'readiness': {'available': True}})
    monkeypatch.setattr(active_readiness, 'verify_committed_report_readiness', probe)
    app = Flask(__name__)
    register_storage_operations(app)
    with app.app_context():
        assert active_readiness.renew_committed_report_readiness()['available'] is expected
    if expected:
        probe.assert_called_once_with(source='periodic')
    else:
        probe.assert_not_called()
