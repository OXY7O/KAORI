"""Interrupted candidate submissions cannot leave staged work or replay a job."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from sqlalchemy.exc import OperationalError
from werkzeug.datastructures import MultiDict

from app.artifact_storage import runtime_lock
from app.reports.storage import configuration_service as service
from app.reports.storage import historical_recovery, jobs


class _Cancellation(BaseException):
    pass


@pytest.fixture
def submission(monkeypatch):
    order = Mock()
    order.actor.return_value = SimpleNamespace(id=7, auth_session_version=2)
    order.save.return_value = 'revision'
    order.stage_reconnect.return_value = 'reader-revision'
    order.audit.return_value = {'status': 'info'}
    order.verify_job.return_value = SimpleNamespace(job=SimpleNamespace(id=11), created=True)
    order.reconnect_job.return_value = SimpleNamespace(
        job=SimpleNamespace(id=12, requested_by_user_id=7, payload_json={'reconnect_report_id': 42}),
        created=True,
    )

    @contextmanager
    def lock(domain):
        order.fence_enter(domain)
        try:
            yield
        finally:
            order.fence_exit(domain)

    monkeypatch.setattr(service, 'db', SimpleNamespace(session=order.session))
    monkeypatch.setattr(service, '_candidate_actor', order.actor)
    monkeypatch.setattr(service, 'save_candidate', order.save)
    monkeypatch.setattr(service, 'stage_candidate_target', order.stage)
    monkeypatch.setattr(service, 'require_candidate_target', order.require)
    monkeypatch.setattr(service, 'stage_operational_activity', order.audit)
    monkeypatch.setattr(service, 'enqueue_report_storage_candidate_verification', order.verify_job)
    monkeypatch.setattr(service, 'development_report_storage', lambda: True)
    monkeypatch.setattr(runtime_lock, 'storage_runtime_lock', lock)
    monkeypatch.setattr(runtime_lock, 'runtime_selection', lambda _: SimpleNamespace(epoch=3))
    monkeypatch.setattr(historical_recovery, 'stage_reconnect', order.stage_reconnect)
    monkeypatch.setattr(jobs, 'enqueue_historical_report_reconnect', order.reconnect_job)
    return order


def _save():
    # Authorization and storage persistence are replaced by fixtures; no key material is used.
    field_names = (
        'csrf_token',
        'current_password',
        'revision',
        'endpoint_url',
        'bucket',
        'region',
        'prefix',
        'force_path_style',
        'access_key_id',
        'secret_access_key',
    )
    values = MultiDict((name, '') for name in field_names)
    return service.save_report_storage_candidate(actor_id=7, session_identifier='fixture', fresh=True, values=values)


def _verify():
    values = MultiDict({'csrf_token': '', 'current_password': '', 'revision': 'revision'})
    return service.submit_report_candidate_verification(
        actor_id=7,
        session_identifier='fixture',
        fresh=True,
        values=values,
    )


def _reconnect():
    values = MultiDict({'csrf_token': '', 'reconnect_scope': 'original'})
    return service.submit_historical_report_reconnect(
        actor_id=7,
        session_identifier='fixture',
        fresh=True,
        values=values,
        report_id=42,
    )


def test_candidate_save_commits_only_after_staged_audit(submission):
    assert _save() == {'status': 'info'}
    assert [step[0] for step in submission.mock_calls] == ['actor', 'save', 'audit', 'session.commit']
    submission.session.rollback.assert_not_called()
    submission.verify_job.assert_not_called()


@pytest.mark.parametrize('phase', ['actor', 'audit', 'commit'])
def test_candidate_submit_rolls_back_original_failure_before_dispatch(submission, phase):
    fault = OperationalError('fixture SQL', {}, OSError('database unavailable'))
    stage = submission.session.commit if phase == 'commit' else getattr(submission, phase)
    stage.side_effect = fault
    with pytest.raises(OperationalError) as captured:
        _verify()
    assert captured.value is fault
    submission.session.rollback.assert_called_once_with()
    submission.verify_job.assert_not_called()
    if phase != 'commit':
        submission.session.commit.assert_not_called()


@pytest.mark.parametrize('path', ['save', 'verify', 'reconnect'])
def test_cancellation_releases_incomplete_storage_submission(submission, path):
    stage = {'save': submission.save, 'verify': submission.stage, 'reconnect': submission.stage_reconnect}[path]
    stage.side_effect = _Cancellation('fixture canceled')
    operation = {'save': _save, 'verify': _verify, 'reconnect': _reconnect}[path]
    with pytest.raises(_Cancellation, match='fixture canceled'):
        operation()
    submission.session.commit.assert_not_called()
    submission.session.rollback.assert_called_once_with()
    submission.verify_job.assert_not_called()
    submission.reconnect_job.assert_not_called()
    if path == 'reconnect':
        assert submission.mock_calls[-2:] == [call.fence_exit('report'), call.session.rollback()]


@pytest.mark.parametrize('error_type', [RuntimeError, _Cancellation])
@pytest.mark.parametrize('path', ['verify', 'reconnect'])
def test_failure_after_commit_does_not_replay_dispatch_or_claim_success(submission, path, error_type):
    dispatch = submission.verify_job if path == 'verify' else submission.reconnect_job
    fault = error_type('fixture dispatch failure')
    dispatch.side_effect = fault
    operation = _verify if path == 'verify' else _reconnect
    with pytest.raises(error_type) as captured:
        operation()
    assert captured.value is fault
    dispatch.assert_called_once()
    submission.session.commit.assert_called_once_with()
    submission.session.rollback.assert_called_once_with()
    steps = [step[0] for step in submission.mock_calls]
    assert steps.index('session.commit') < steps.index(f'{path}_job') < steps.index('session.rollback')


def test_historical_reconnect_fences_exact_dispatch_and_checks_result(submission):
    assert _reconnect() == (7, 12)
    submission.reconnect_job.assert_called_once_with(
        report_id=42,
        scope='original',
        reader_revision='reader-revision',
        epoch=3,
        requested_by_user_id=7,
        auth_generation=2,
    )
    steps = [step[0] for step in submission.mock_calls]
    assert steps.index('audit') < steps.index('session.commit') < steps.index('reconnect_job')
    assert steps.index('fence_enter') < steps.index('reconnect_job') < steps.index('fence_exit')
    submission.session.rollback.assert_not_called()


def test_verification_submits_once_after_audited_target_commit(submission):
    assert _verify() == (7, 'revision', submission.verify_job.return_value.job, True)
    submission.verify_job.assert_called_once_with(revision='revision', requested_by_user_id=7)
    steps = [step[0] for step in submission.mock_calls]
    assert steps.index('stage') < steps.index('require') < steps.index('audit') < steps.index('session.commit')
    assert steps.index('session.commit') < steps.index('verify_job')
    submission.session.rollback.assert_not_called()


def test_mismatched_reconnect_receipt_is_not_accepted_or_redispatched(submission):
    submission.reconnect_job.return_value.job.payload_json = {'reconnect_report_id': 99}
    with pytest.raises(ValueError, match='Historical recovery was not queued'):
        _reconnect()
    submission.session.commit.assert_called_once_with()
    submission.reconnect_job.assert_called_once()
    assert submission.mock_calls[-2:] == [call.fence_exit('report'), call.session.rollback()]
