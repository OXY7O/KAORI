"""Archive Storage HTTP submission consumes the application error contract."""

from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.platform_operations.data_lifecycle import routes
from app.platform_operations.data_lifecycle.service import ArchiveStorageSubmissionError


@pytest.fixture
def submission_app(monkeypatch):
    app = Flask(__name__)
    app.config['SECRET_KEY'] = 'fixture-only'
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(routes, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(routes, 'url_for', lambda *_args, **_kwargs: '/archive/storage')
    audit = Mock()
    monkeypatch.setattr(routes, 'record_operational_activity', audit)
    return app, audit


@pytest.mark.parametrize(
    ('route_name', 'submit_name', 'event_type'),
    [
        ('apply_local_storage', 'submit_archive_local_configuration', 'archive_storage_transition'),
        ('save_storage_candidate', 'save_archive_storage_configuration', 'archive_storage_database_candidate'),
        ('verify_storage_candidate', 'submit_archive_candidate_verification', 'archive_storage_database_candidate'),
        ('save_storage_candidate', 'dispatch_archive_candidate_configuration', 'archive_storage_database_candidate'),
    ],
)
@pytest.mark.parametrize('unexpected', [False, True])
def test_archive_submission_failure_boundary(
    monkeypatch, submission_app, route_name, submit_name, event_type, unexpected
):
    app, audit = submission_app
    private_error = RuntimeError('fixture-private-detail')
    stage = 'dispatch' if submit_name == 'dispatch_archive_candidate_configuration' else 'authorization'
    error = private_error if unexpected else ArchiveStorageSubmissionError(stage, private_error)
    submit = Mock(side_effect=error)
    monkeypatch.setattr(routes, submit_name, submit)
    if stage == 'dispatch':
        monkeypatch.setattr(
            routes,
            'save_archive_storage_configuration',
            Mock(return_value=(1, 2, 'fixture-revision', True, True, 3)),
        )
    with app.test_request_context('/archive/storage', method='POST'):
        if unexpected:
            with pytest.raises(RuntimeError, match='fixture-private-detail'):
                unwrap(getattr(routes, route_name))()
        else:
            response = unwrap(getattr(routes, route_name))()
            assert response.status_code == 303
            assert response.headers['Cache-Control'] == 'no-store, max-age=0'
    submit.assert_called_once()
    if unexpected:
        audit.assert_not_called()
    else:
        audit.assert_called_once()
        assert audit.call_args.kwargs['event_type'] == event_type
        assert audit.call_args.kwargs['status'] == 'error'
        assert 'fixture-private-detail' not in repr(audit.call_args)
        if stage == 'dispatch':
            assert audit.call_args.kwargs['metadata']['revision'] == 'fixture-revision'
            assert audit.call_args.kwargs['metadata']['outcome'] == 'dispatch_failed'
            assert 'Configuration is saved; active storage is unchanged.' in audit.call_args.kwargs['message']
