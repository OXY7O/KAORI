"""Report Storage read fallback preserves typed dependencies and recovery."""

from asyncio import CancelledError
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError
from werkzeug.exceptions import Forbidden, NotFound

from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.reports.storage import routes, service
from app.reports.storage.errors import ReportStorageConfigurationUnavailable, ReportStorageUnavailable

DEPENDENCY_ERRORS = [
    OperationalError('fixture-private-statement', {}, RuntimeError('fixture-private-detail')),
    OSError('fixture-private-path'),
    ReportStorageUnavailable('fixture-private-provider'),
    StorageRuntimeBusy('fixture-private-busy'),
    StorageRuntimeFenced('fixture-private-fenced'),
    ReportStorageConfigurationUnavailable('fixture-private-config'),
]


def _stub_workspace_failure(monkeypatch, error):
    monkeypatch.setattr(routes, 'load_report_storage_workspace', Mock(side_effect=error))
    monkeypatch.setattr(routes, 'url_for', lambda *_args, **_kwargs: '/reports/storage')
    monkeypatch.setattr(routes, 'storage_configuration_available', lambda: False)


@pytest.mark.parametrize('error', DEPENDENCY_ERRORS)
def test_storage_dependency_failure_keeps_bounded_fallback(monkeypatch, error):
    _stub_workspace_failure(monkeypatch, error)
    recovery = {'candidate_editable': True}
    monkeypatch.setattr(routes, '_development_storage_recovery_context', Mock(return_value=recovery))
    fallback = Mock(return_value=('unavailable', 503))
    monkeypatch.setattr(routes, 'render_reports_unavailable', fallback)
    with Flask(__name__).test_request_context('/reports/storage'):
        assert unwrap(routes.storage)() == ('unavailable', 503)
    assert fallback.call_args.kwargs['page_title'] == 'Reports Storage'
    assert fallback.call_args.kwargs['recovery_context'] is recovery
    assert 'fixture-private' not in repr(fallback.call_args)


@pytest.mark.parametrize(
    'error', [ValueError('fixture defect'), RuntimeError('fixture defect'), Forbidden(), NotFound()]
)
def test_storage_does_not_reclassify_unexpected_or_http_failures(monkeypatch, error):
    _stub_workspace_failure(monkeypatch, error)
    recovery = Mock()
    fallback = Mock()
    monkeypatch.setattr(routes, '_development_storage_recovery_context', recovery)
    monkeypatch.setattr(routes, 'render_reports_unavailable', fallback)
    with Flask(__name__).test_request_context('/reports/storage'), pytest.raises(type(error)) as caught:
        unwrap(routes.storage)()
    assert caught.value is error
    fallback.assert_not_called()
    recovery.assert_not_called()


def test_storage_expected_failure_keeps_htmx_recovery_with_no_store(monkeypatch):
    _stub_workspace_failure(monkeypatch, StorageRuntimeFenced('fixture-private-fenced'))
    recovery = {'candidate_selected_backend': 's3'}
    monkeypatch.setattr(routes, '_development_storage_recovery_context', Mock(return_value=recovery))
    render = Mock(return_value='recovery fragment')
    monkeypatch.setattr(routes, 'render_template', render)
    with Flask(__name__).test_request_context(
        '/reports/storage?workspace=overview&configure_backend=s3',
        headers={'HX-Request': 'true', 'HX-Target': 'report-database-candidate-title-content'},
    ):
        response = unwrap(routes.storage)()
    assert response.status_code == 200
    assert response.get_data(as_text=True) == 'recovery fragment'
    assert 'no-store' in response.headers['Cache-Control']
    render.assert_called_once_with('components/storage_candidate_form.html', **recovery)


@pytest.mark.parametrize('error', [CancelledError(), RuntimeError('unexpected'), Forbidden(), *DEPENDENCY_ERRORS])
def test_workspace_read_cleans_incomplete_database_work_but_preserves_http_control(monkeypatch, error):
    rollback = Mock()
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=SimpleNamespace(rollback=rollback)))
    monkeypatch.setattr(service, 'get_report_storage_payload', Mock(side_effect=error))

    with pytest.raises(type(error)) as caught:
        service.load_report_storage_workspace(workspace='overview')

    assert caught.value is error
    assert rollback.call_count == (0 if isinstance(error, Forbidden) else 1)


@pytest.mark.parametrize('error', [RuntimeError('metadata defect'), Forbidden()])
def test_recovery_form_never_swallows_unexpected_metadata_faults(monkeypatch, error):
    monkeypatch.setattr(routes, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(is_external=False))
    monkeypatch.setattr(routes, 'load_report_recovery_metadata', Mock(side_effect=error))
    with Flask(__name__).test_request_context('/reports/storage'), pytest.raises(type(error)) as caught:
        routes._development_storage_recovery_context(None, None)
    assert caught.value is error


def test_recovery_metadata_rolls_back_dependency_failure_without_logging_sql(monkeypatch, caplog):
    from app.artifact_storage import configuration

    rollback = Mock()
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=SimpleNamespace(rollback=rollback)))
    monkeypatch.setattr(service, 'runtime_status_selection', lambda _: SimpleNamespace(source='legacy'))
    monkeypatch.setattr(configuration, 'configuration_presentation', Mock(side_effect=DEPENDENCY_ERRORS[0]))
    assert service.load_report_recovery_metadata() is None
    rollback.assert_called_once()
    assert 'Report storage recovery controls could not be loaded' in caplog.text
    assert 'fixture-private' not in caplog.text
