"""Archive configuration requests keep completed writes separate from failures."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from redis.exceptions import RedisError
from werkzeug.datastructures import MultiDict
from wtforms.validators import ValidationError

from app.platform_operations.data_lifecycle import service


@pytest.fixture
def archive_request(monkeypatch):
    session = Mock()
    actor = SimpleNamespace(id=17, auth_session_version=8)
    job = SimpleNamespace(id=29)
    steps = {
        'actor': Mock(return_value=actor),
        'target': Mock(return_value=True),
        'local': Mock(return_value='/managed/archive'),
        'dispatch': Mock(return_value=(job, True)),
        'candidate_dispatch': Mock(return_value=(job, True)),
        'audit': Mock(),
    }
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=session))
    for field, key in {
        '_storage_candidate_actor': 'actor',
        'stage_candidate_target': 'target',
        'validate_managed_local_directory': 'local',
        '_enqueue_archive_configuration': 'dispatch',
        '_enqueue_storage_candidate_verification': 'candidate_dispatch',
        'stage_operational_activity': 'audit',
    }.items():
        monkeypatch.setattr(service, field, steps[key])
    monkeypatch.setattr(service, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(service, '_archive_configuration_epoch', lambda _: 4)
    monkeypatch.setattr(service, 'save_candidate', lambda _: 'test-revision')
    monkeypatch.setattr(service, 'require_candidate_target', lambda _: None)

    actor_args = {'actor_id': 17, 'session_identifier': '17:8', 'fresh': True}
    return (
        session,
        steps,
        {
            'local': lambda: service.submit_archive_local_configuration(
                **actor_args,
                values=MultiDict({'csrf_token': 'test', 'epoch': '4', 'local_path': '/managed/archive'}),
                has_files=False,
            ),
            'save': lambda: service.save_archive_storage_configuration(
                **actor_args,
                values=MultiDict(
                    {
                        'csrf_token': 'test',
                        'revision': '',
                        'endpoint_url': 'https://storage.example.invalid',
                        'bucket': 'archives',
                        'region': 'us-east-1',
                        'prefix': 'archive',
                        'force_path_style': 'true',
                        'access_key_id': 'synthetic-access',
                        'secret_access_key': 'synthetic-secret',
                        'trust_mode': 'system',
                        'configure_and_verify': 'true',
                    }
                ),
                has_files=False,
                load_uploaded_ca=lambda: None,
            ),
            'dispatch': lambda: service.dispatch_archive_candidate_configuration(
                actor_id=17, generation=8, revision='test-revision', activate=False, epoch=None
            ),
            'verify': lambda: service.submit_archive_candidate_verification(
                **actor_args,
                values=MultiDict({'csrf_token': 'test', 'revision': 'test-revision', 'simple_configuration': 'true'}),
            ),
        },
    )


@pytest.mark.parametrize(
    'flow,step,commits',
    [
        ('local', 'local', 0),
        ('save', 'target', 0),
        ('dispatch', 'candidate_dispatch', 0),
        ('verify', 'candidate_dispatch', 1),
    ],
)
@pytest.mark.parametrize('error', [TypeError('internal'), CancelledError('interrupted')])
def test_unfinished_submission_rolls_back_without_guessing_outcome(archive_request, flow, step, commits, error):
    session, steps, calls = archive_request
    steps[step].side_effect = error
    with pytest.raises(type(error)) as raised:
        calls[flow]()
    assert raised.value is error
    steps[step].assert_called_once()
    session.rollback.assert_called_once_with()
    assert session.commit.call_count == commits
    if flow in {'local', 'save'}:
        steps['audit'].assert_not_called()
        steps['dispatch'].assert_not_called()
        steps['candidate_dispatch'].assert_not_called()


def test_known_verify_dispatch_failure_retains_committed_audit_and_stage(archive_request):
    session, steps, calls = archive_request
    error = RedisError('private-broker-location')

    def interrupted_dispatch(*_args):
        session.commit.assert_called_once_with()
        steps['audit'].assert_called_once()
        raise error

    steps['candidate_dispatch'].side_effect = interrupted_dispatch
    with pytest.raises(service.ArchiveStorageSubmissionError) as raised:
        calls['verify']()
    assert raised.value.stage == 'dispatch'
    assert raised.value.error is error
    assert 'private-broker-location' not in str(raised.value)
    session.rollback.assert_called_once_with()
    steps['candidate_dispatch'].assert_called_once()


def test_csrf_failure_remains_an_authorization_rejection(archive_request):
    session, steps, calls = archive_request
    steps['actor'].side_effect = ValidationError('synthetic CSRF rejection')
    with pytest.raises(service.ArchiveStorageSubmissionError) as raised:
        calls['save']()
    assert raised.value.stage == 'authorization'
    steps['target'].assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
