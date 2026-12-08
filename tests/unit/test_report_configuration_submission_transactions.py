"""Report configuration rollback keeps committed state and dispatcher authority."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from redis.exceptions import RedisError
from werkzeug.datastructures import MultiDict
from wtforms.validators import ValidationError

from app.reports.storage import configuration_service as service
from app.reports.storage import local_configuration


@pytest.fixture
def report_request(monkeypatch):
    session = Mock()
    actor = SimpleNamespace(id=17, auth_session_version=8, has_permission=lambda _perm: True)
    steps = {
        'actor': Mock(return_value=actor),
        'policy': Mock(
            return_value=SimpleNamespace(revision=2, schedule_timezone='UTC', pdf_classification='internal')
        ),
        'audit': Mock(return_value={'status': 'success'}),
        'dispatch': Mock(return_value=SimpleNamespace(job=SimpleNamespace(id=29))),
    }
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    for field, key in {
        '_candidate_actor': 'actor',
        'stage_report_domain_policy': 'policy',
        'stage_operational_activity': 'audit',
        'enqueue_report_storage_recovery': 'dispatch',
    }.items():
        monkeypatch.setattr(service, field, steps[key])
    monkeypatch.setattr(service, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(service, 'runtime_status_selection', lambda _: SimpleNamespace(source='committed', epoch=19))
    monkeypatch.setattr(service, 'configuration_presentation', lambda _: {'epoch': 19, 'job_active': False})
    monkeypatch.setattr(service, 'save_candidate', lambda _: 'test-revision')
    monkeypatch.setattr(service, 'stage_candidate_target', Mock(return_value=True))
    monkeypatch.setattr(local_configuration, 'validate_local_directory_boundary', Mock())
    actor_args = {'actor_id': 17, 'session_identifier': '17:8', 'fresh': True}
    return (
        session,
        steps,
        {
            'local': lambda: service.submit_report_local_configuration(
                **actor_args,
                values=MultiDict(
                    {
                        'csrf_token': 'test',
                        'revision': '',
                        'epoch': '19',
                        'backend': 'local',
                        'simple_configuration': 'true',
                        'local_path': '/managed/reports',
                    }
                ),
                has_files=False,
            ),
            's3': lambda: service.submit_report_s3_configuration(
                **actor_args,
                values=MultiDict(
                    {
                        'csrf_token': 'test',
                        'revision': '',
                        'epoch': '19',
                        'endpoint_url': 'https://storage.example.invalid',
                        'bucket': 'reports',
                        'region': 'us-east-1',
                        'prefix': 'reports',
                        'force_path_style': 'true',
                        'access_key_id': 'synthetic-access',
                        'secret_access_key': 'synthetic-secret',
                        'trust_mode': 'system',
                        'configure_and_verify': 'true',
                    }
                ),
                load_uploaded_ca=lambda: None,
            ),
            'policy': lambda: service.save_report_policy_configuration(
                **actor_args,
                values=MultiDict(
                    {
                        'csrf_token': 'test',
                        'current_password': 'synthetic',
                        'revision': '1',
                        'schedule_timezone': 'UTC',
                        'pdf_classification': 'internal',
                    }
                ),
            ),
        },
    )


@pytest.mark.parametrize('flow,step,commits', [('local', 'dispatch', 1), ('s3', 'dispatch', 1), ('policy', 'audit', 0)])
@pytest.mark.parametrize('error', [TypeError('internal'), CancelledError('interrupted')])
def test_unfinished_submission_rolls_back_without_false_operator_failure(report_request, flow, step, commits, error):
    session, steps, calls = report_request
    steps[step].side_effect = error
    with pytest.raises(type(error)) as raised:
        calls[flow]()
    assert raised.value is error
    steps[step].assert_called_once()
    session.rollback.assert_called_once_with()
    assert session.commit.call_count == commits


@pytest.mark.parametrize('flow', ['local', 's3'])
def test_expected_dispatch_failure_preserves_audit_and_stage(report_request, flow):
    session, steps, calls = report_request
    error = RedisError('private-endpoint-details')

    def fail_dispatch(**_kwargs):
        session.commit.assert_called_once_with()
        steps['audit'].assert_called_once()
        raise error

    steps['dispatch'].side_effect = fail_dispatch
    with pytest.raises(service.ReportStorageSubmissionError) as raised:
        calls[flow]()
    assert raised.value.stage == 'dispatch'
    assert raised.value.error is error
    assert 'private-endpoint-details' not in str(raised.value)
    session.rollback.assert_called_once_with()
    steps['dispatch'].assert_called_once()


def test_csrf_rejection_keeps_authorization_stage_without_mutation(report_request):
    session, steps, calls = report_request
    steps['actor'].side_effect = ValidationError('synthetic CSRF denial')
    with pytest.raises(service.ReportStorageSubmissionError) as raised:
        calls['policy']()
    assert raised.value.stage == 'authorization'
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    steps['policy'].assert_not_called()
