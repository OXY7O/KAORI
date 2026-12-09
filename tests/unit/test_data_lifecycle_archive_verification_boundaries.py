"""Manual Archive verification distinguishes integrity from feedback delivery."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError
from flask import Flask
from redis.exceptions import RedisError
from sqlalchemy.exc import OperationalError

from app.platform_operations.data_lifecycle import service
from app.platform_operations.data_lifecycle.retention.archive_reader import ArchiveVerificationError


@pytest.fixture
def verification(monkeypatch):
    archive = SimpleNamespace(domain='generated_report')
    session = Mock()
    session.get.return_value = archive
    verify = Mock(return_value={'archive_id': 'archive-id', 'status': 'verified'})
    feedback = Mock(return_value={'status': 'feedback'})
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(service, 'verify_archive_artifact', verify)
    monkeypatch.setattr(service, 'record_operational_activity', feedback)
    monkeypatch.setattr(service, 'url_for', lambda *args, **kwargs: '/data-lifecycle')
    with Flask(__name__).app_context():
        yield session, verify, feedback


def _verify():
    return service.verify_lifecycle_archive(archive_id='archive-id', user_id=7)


@pytest.mark.parametrize(
    'error',
    [
        ArchiveVerificationError('private-evidence'),
        OperationalError('private-sql', {}, RuntimeError('private-reason')),
        PermissionError('private-path'),
        LookupError('private-archive-id'),
        RuntimeError('private-storage-configuration'),
        RedisError('private-runtime-url'),
        ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'private-object-key'}}, 'GetObject'),
    ],
)
def test_expected_failure_rolls_back_before_redacted_feedback(verification, error, caplog):
    session, verify, feedback = verification
    verify.side_effect = error

    def check_feedback(**kwargs):
        session.rollback.assert_called_once()
        assert kwargs['event_type'] == 'data_lifecycle_archive_verification_failed'
        assert kwargs['metadata']['error_type'] == type(error).__name__
        assert 'private-' not in repr(kwargs)
        return {'status': 'feedback'}

    feedback.side_effect = check_feedback
    assert _verify() == {'status': 'feedback'}
    verify.assert_called_once_with('archive-id')
    feedback.assert_called_once()
    assert 'private-' not in caplog.text


@pytest.mark.parametrize('error', [TypeError('unexpected'), CancelledError('interrupted')])
def test_unfinished_verification_rolls_back_without_false_outcome(verification, error):
    session, verify, feedback = verification
    verify.side_effect = error
    with pytest.raises(type(error)) as raised:
        _verify()
    assert raised.value is error
    session.rollback.assert_called_once_with()
    feedback.assert_not_called()


def test_postcommit_feedback_error_is_not_reported_as_verification_failure(verification):
    session, verify, feedback = verification
    error = OperationalError('postcommit-feedback', {}, RuntimeError())
    feedback.side_effect = [error, {'status': 'false failure'}]
    with pytest.raises(OperationalError) as raised:
        _verify()
    assert raised.value is error
    verify.assert_called_once_with('archive-id')
    session.rollback.assert_not_called()
    feedback.assert_called_once()
    assert feedback.call_args.kwargs['event_type'] == 'data_lifecycle_archive_verified'


def test_success_keeps_verified_archive_evidence(verification):
    session, verify, feedback = verification
    assert _verify() == {'status': 'feedback'}
    verify.assert_called_once_with('archive-id')
    session.rollback.assert_not_called()
    feedback.assert_called_once()
    assert feedback.call_args.kwargs['metadata'] == {
        'archive_id': 'archive-id',
        'status': 'verified',
        'feedback_delivery': 'toast',
    }
