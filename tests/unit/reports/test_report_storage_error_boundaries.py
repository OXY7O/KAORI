"""Fault-path contracts for Report Storage metadata and application submission."""

from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError

from app.artifact_storage import configuration
from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.reports.storage import database_candidate, routes, service, verification
from app.reports.storage.configuration_service import ReportStorageSubmissionError

_METADATA_READERS = (
    (service.load_report_candidate_metadata, database_candidate, 'candidate_presentation', None),
    (service.load_report_local_apply_metadata, configuration, 'configuration_presentation', {}),
    (service.load_report_recovery_metadata, service, 'runtime_status_selection', None),
)


@pytest.mark.parametrize(('read', 'owner', 'dependency', 'fallback'), _METADATA_READERS)
@pytest.mark.parametrize(
    'error',
    [
        OperationalError('fixture-query', {}, RuntimeError('fixture-db')),
        StorageRuntimeBusy('fixture busy'),
        StorageRuntimeFenced('fixture fenced'),
    ],
)
def test_expected_metadata_failure_rolls_back_and_preserves_unavailability(
    monkeypatch, read, owner, dependency, fallback, error
):
    session = Mock()
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(owner, dependency, Mock(side_effect=error))
    assert read() == fallback
    session.rollback.assert_called_once_with()


@pytest.mark.parametrize(('read', 'owner', 'dependency', 'fallback'), _METADATA_READERS)
def test_unexpected_metadata_failure_reaches_request_owner(monkeypatch, read, owner, dependency, fallback):
    monkeypatch.setattr(owner, dependency, Mock(side_effect=RuntimeError('fixture defect')))
    with pytest.raises(RuntimeError, match='fixture defect'):
        read()


@pytest.mark.parametrize(
    ('route_name', 'submit_name', 'event_type'),
    [
        ('_configure_development_s3', 'submit_report_s3_configuration', 'report_storage_database_candidate'),
        ('save_report_domain_policy', 'save_report_policy_configuration', 'report_domain_policy'),
        ('apply_database_storage_recovery', 'submit_report_local_configuration', 'report_storage_transition'),
    ],
)
def test_wrapped_submission_failure_keeps_bounded_feedback(monkeypatch, route_name, submit_name, event_type):
    app = Flask(__name__)
    app.config['SECRET_KEY'] = 'fixture-only'
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(routes, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(routes, 'url_for', lambda *_args, **_kwargs: '/reports/storage')
    audit = Mock()
    monkeypatch.setattr(routes, 'record_operational_activity', audit)
    submit = Mock(side_effect=ReportStorageSubmissionError('authorization', RuntimeError('fixture-private-detail')))
    monkeypatch.setattr(routes, submit_name, submit)
    with app.test_request_context('/reports/storage', method='POST'):
        response = unwrap(getattr(routes, route_name))()
    assert response.status_code == 303
    submit.assert_called_once()
    audit.assert_called_once()
    assert audit.call_args.kwargs['event_type'] == event_type
    assert audit.call_args.kwargs['status'] == 'error'
    assert 'fixture-private-detail' not in repr(audit.call_args)


def test_local_presubmission_database_failure_retains_bounded_feedback(monkeypatch):
    app = Flask(__name__)
    app.config['SECRET_KEY'] = 'fixture-only'
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(routes, 'url_for', lambda *_args, **_kwargs: '/reports/storage')
    error = OperationalError('fixture-private-query', {}, RuntimeError('fixture-private-error'))
    monkeypatch.setattr(routes, 'storage_configuration_available', Mock(side_effect=error))
    submit = Mock()
    monkeypatch.setattr(routes, 'submit_report_local_configuration', submit)
    audit = Mock()
    monkeypatch.setattr(routes, 'record_operational_activity', audit)
    with app.test_request_context('/reports/storage', method='POST'):
        response = unwrap(routes.apply_database_storage_recovery)()
    assert response.status_code == 303
    submit.assert_not_called()
    assert audit.call_args.kwargs['status'] == 'error'
    assert 'fixture-private' not in repr(audit.call_args)


@pytest.mark.parametrize(
    ('changes', 'allowed'),
    [
        ({}, True),
        ({'requested_by_user_id': 2}, False),
        ({'job_type': 'other'}, False),
        ({'operation': 'verify_backend'}, False),
        ({'scope_key': 'other'}, False),
        ({'payload_json': {'reconnect_report_id': 3}}, False),
    ],
)
def test_configuration_job_read_preserves_actor_and_operation_scope(monkeypatch, changes, allowed):
    fields = {
        'requested_by_user_id': 1,
        'job_type': 'report_storage',
        'operation': 'recover_same_target',
        'scope_key': 's3-recovery',
        'payload_json': {},
    }
    job = SimpleNamespace(**(fields | changes))
    session = Mock()
    session.get.return_value = job
    monkeypatch.setattr(verification, 'db', SimpleNamespace(session=session))
    assert service.get_report_configuration_job(10, actor_id=1) is (job if allowed else None)
    session.get.assert_called_once_with(verification.JobExecution, 10)
