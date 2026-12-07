"""Policy writes distinguish pre-commit rejection from post-commit feedback."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError

from app.platform_operations.data_lifecycle import service


@pytest.fixture
def policy_scope(monkeypatch):
    fallback = SimpleNamespace(batch_size=100, retention_days=30, archive_retention_days=180, settings={})
    domain = SimpleNamespace(build_policy=lambda: fallback, cleanup_supported=True)
    session = Mock()
    update = Mock()
    feedback = Mock(return_value={'status': 'feedback'})
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(service, 'get_archive_domain', Mock(return_value=domain))
    monkeypatch.setattr(service, 'update_policy', update)
    monkeypatch.setattr(service, 'record_operational_activity', feedback)
    monkeypatch.setattr(service, 'url_for', lambda *args, **kwargs: '/data-lifecycle')
    with Flask(__name__).app_context():
        yield domain, session, update, feedback


def _submit():
    return service.update_lifecycle_policy(domain_name='job_execution', values={}, user_id=7)


def test_sql_failure_rolls_back_and_keeps_failure_feedback_redacted(policy_scope, caplog):
    _, session, update, feedback = policy_scope
    update.side_effect = OperationalError('private-sql', {}, RuntimeError('private-reason'))
    assert _submit() == {'status': 'feedback'}
    session.rollback.assert_called_once()
    assert feedback.call_args.kwargs['event_type'] == 'data_lifecycle_policy_update_failed'
    assert feedback.call_args.kwargs['metadata']['error_type'] == 'OperationalError'
    assert 'could not confirm' in feedback.call_args.kwargs['message']
    assert 'private-' not in repr(feedback.call_args)
    assert 'private-' not in caplog.text


def test_read_only_domain_rejects_hot_cleanup_without_writing(policy_scope):
    domain, session, update, feedback = policy_scope
    domain.cleanup_supported = False
    assert _submit() == {'status': 'feedback'}
    session.rollback.assert_called_once()
    update.assert_not_called()
    assert feedback.call_args.kwargs['status'] == 'error'


@pytest.mark.parametrize('error', [RuntimeError('unexpected'), CancelledError('interrupted')])
def test_unfinished_write_rolls_back_without_false_validation_feedback(policy_scope, error):
    _, session, update, feedback = policy_scope
    update.side_effect = error
    with pytest.raises(type(error)) as raised:
        _submit()
    assert raised.value is error
    session.rollback.assert_called_once()
    feedback.assert_not_called()


def test_postcommit_feedback_error_never_claims_write_failed(policy_scope):
    _, session, update, feedback = policy_scope
    error = RuntimeError('feedback unavailable')
    feedback.side_effect = [error, {'status': 'false failure'}]
    with pytest.raises(RuntimeError) as raised:
        _submit()
    assert raised.value is error
    update.assert_called_once()
    session.rollback.assert_not_called()
    feedback.assert_called_once()
    assert feedback.call_args.kwargs['event_type'] == 'data_lifecycle_policy_updated'
