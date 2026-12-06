"""Archive Storage candidate metadata retains expected dependency failure recovery."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError

from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.platform_operations.data_lifecycle import storage_candidate


@pytest.mark.parametrize(
    'error',
    [
        OperationalError('fixture-query', {}, RuntimeError('fixture-db')),
        StorageRuntimeBusy('fixture busy'),
        StorageRuntimeFenced('fixture fenced'),
    ],
)
def test_expected_archive_metadata_failure_rolls_back(monkeypatch, error):
    session = Mock()
    monkeypatch.setattr(storage_candidate, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(storage_candidate, 'candidate_presentation', Mock(side_effect=error))
    with Flask(__name__).app_context():
        assert storage_candidate.load_archive_candidate_presentation() is None
    session.rollback.assert_called_once_with()


def test_unexpected_archive_metadata_failure_reaches_request_owner(monkeypatch):
    session = Mock()
    monkeypatch.setattr(storage_candidate, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(
        storage_candidate, 'candidate_presentation', Mock(side_effect=RuntimeError('fixture defect'))
    )
    with Flask(__name__).app_context(), pytest.raises(RuntimeError, match='fixture defect'):
        storage_candidate.load_archive_candidate_presentation()
    session.rollback.assert_not_called()


def test_archive_metadata_success_preserves_projection(monkeypatch):
    session = Mock()
    monkeypatch.setattr(storage_candidate, 'db', SimpleNamespace(session=session))
    candidate = {'revision': 'fixture-revision', 'status': 'Verification required'}
    monkeypatch.setattr(storage_candidate, 'candidate_presentation', Mock(return_value=candidate))
    with Flask(__name__).app_context():
        assert storage_candidate.load_archive_candidate_presentation() is candidate
    session.rollback.assert_not_called()
