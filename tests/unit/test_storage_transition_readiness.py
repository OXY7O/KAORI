"""Requested target readiness cannot be substituted for active admission."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import transition_readiness as readiness


@pytest.fixture
def pending(monkeypatch):
    row = SimpleNamespace(requested_backend='local', requested_revision=None, target_readiness=None)
    target = SimpleNamespace(revision='a' * 32, verified_digest='b' * 64, root_dir='/managed')
    monkeypatch.setattr(readiness, '_locked_authority', Mock(return_value=row))
    monkeypatch.setattr(readiness, 'require_local_profile', Mock(return_value=target))
    probe = Mock()
    monkeypatch.setattr(readiness, '_probe', probe)
    monkeypatch.setattr(readiness, 'bound_estate_fingerprint', Mock(return_value='e' * 64))
    audit = Mock(return_value={'status': 'success'})
    monkeypatch.setattr(readiness, 'stage_operational_activity', audit)
    return row, target, probe, audit


def _stage():
    return readiness.stage_requested_target_readiness(
        'report',
        transition_id='c' * 32,
        expected_epoch=1,
        actor_id=1,
    )


def _require(epoch=1):
    return readiness.require_requested_target_readiness('report', transition_id='c' * 32, expected_epoch=epoch)


def test_fresh_receipt_matches_exact_transition(pending):
    row, _, probe, audit = pending
    receipt, feedback = _stage()
    assert receipt == row.target_readiness == _require()
    assert feedback == {'status': 'success'}
    probe.assert_called_once_with('report', ('local', 'a' * 32, 'b' * 64))
    audit.assert_called_once()


def test_failed_probe_never_stages_receipt(pending):
    row, _, probe, audit = pending
    probe.side_effect = RuntimeError('cleanup failed')
    with pytest.raises(RuntimeError):
        _stage()
    assert row.target_readiness is None
    audit.assert_not_called()


def test_changed_target_denied_before_receipt(pending):
    row, target, probe, audit = pending
    probe.side_effect = lambda *_: setattr(target, 'verified_digest', 'd' * 64)
    with pytest.raises(ValueError, match='changed'):
        _stage()
    assert row.target_readiness is None
    audit.assert_not_called()


@pytest.mark.parametrize('delta', [-600, 60])
def test_stale_or_future_proof_rejected(pending, delta):
    row, _, _, _ = pending
    _stage()
    row.target_readiness['verified_at'] = (datetime.now(UTC) + timedelta(seconds=delta)).isoformat()
    with pytest.raises(ValueError, match='stale'):
        _require()


def test_old_epoch_cannot_be_replayed(pending):
    _stage()
    with pytest.raises(ValueError, match='unqualified'):
        _require(epoch=2)


def test_existing_proof_not_silently_replaced(pending):
    _, _, probe, _ = pending
    _stage()
    with pytest.raises(ValueError, match='renewed'):
        _stage()
    probe.assert_called_once()


def test_changed_estate_denied_after_probe(pending):
    row, _, probe, audit = pending
    probe.side_effect = lambda *_: setattr(readiness.bound_estate_fingerprint, 'return_value', 'f' * 64)
    with pytest.raises(ValueError, match='changed'):
        _stage()
    assert row.target_readiness is None
    audit.assert_not_called()


def test_changed_estate_denies_existing_proof(pending):
    _stage()
    readiness.bound_estate_fingerprint.return_value = 'f' * 64
    with pytest.raises(ValueError, match='unqualified'):
        _require()
