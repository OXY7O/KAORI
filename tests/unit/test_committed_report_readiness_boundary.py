"""Committed Report read receipts: distinguish dependency failures from defects."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.artifact_storage import active_readiness
from app.artifact_storage.report_operations import ReportStorageOperationsUnavailable
from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import RuntimeSelection


@pytest.fixture
def read_status(monkeypatch: pytest.MonkeyPatch) -> Mock:
    read = Mock()
    monkeypatch.setattr(active_readiness, 'committed_fingerprint', Mock(return_value='fixture-fingerprint'))
    monkeypatch.setattr(active_readiness, 'require_report_operations', lambda: SimpleNamespace(get_shared_status=read))
    return read


def _status(*, expected: str | None = None) -> dict:
    return active_readiness.committed_report_status(
        RuntimeSelection('committed', 'local', None, 7),
        'local',
        expected_fingerprint=expected,
    )


@pytest.mark.parametrize('error_type', [RedisError, SQLAlchemyError, StorageRuntimeBusy, OSError, ValueError])
def test_expected_failure_stays_unavailable_and_sanitized(read_status: Mock, error_type: type[Exception]) -> None:
    read_status.side_effect = error_type('private fixture diagnostics')
    result = _status()
    assert result['state'] == 'unavailable'
    assert result['available'] is result['read_available'] is result['write_available'] is False
    assert 'private fixture diagnostics' not in str(result)
    read_status.assert_called_once_with('local')


def test_unexpected_failure_is_not_mislabeled_as_storage_unavailability(read_status: Mock) -> None:
    fault = AttributeError('synthetic implementation defect')
    read_status.side_effect = fault
    with pytest.raises(AttributeError) as raised:
        _status()
    assert raised.value is fault


@pytest.mark.parametrize('fingerprint_matches', [False, True])
def test_committed_receipt_must_match_exact_fingerprint(read_status: Mock, fingerprint_matches: bool) -> None:
    receipt = {
        'config_fingerprint': 'fixture-fingerprint' if fingerprint_matches else 'different',
        'source': 'manual_verification',
        'readback_verified': True,
        'cleanup_confirmed': True,
        'write_available': True,
        'read_available': True,
        'available': True,
        'state': 'ready',
    }
    read_status.return_value = receipt
    result = _status()
    if fingerprint_matches:
        assert result is receipt
    else:
        assert result['state'] == 'unavailable' and result['write_available'] is False


def test_mismatched_caller_fingerprint_stops_before_lookup(read_status: Mock) -> None:
    with pytest.raises(RuntimeError, match='identity changed'):
        _status(expected='old')
    read_status.assert_not_called()


def test_unregistered_operations_returns_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(active_readiness, 'committed_fingerprint', Mock(return_value='fixture-fingerprint'))
    with Flask(__name__).app_context():
        with pytest.raises(ReportStorageOperationsUnavailable):
            active_readiness.require_report_operations()
        result = _status()
    assert result['state'] == 'unavailable' and result['write_available'] is False
