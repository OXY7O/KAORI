"""Report registry list/detail and schedule pages qualify dependency failures."""

from inspect import unwrap
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError
from werkzeug.exceptions import Forbidden, NotFound

from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.reports.generated import routes as generated
from app.reports.schedules import routes as schedules

READ_ROUTES = [
    pytest.param(
        generated,
        'generated_reports',
        'get_generated_reports_payload',
        'Generated Reports',
        'reports/generated/index.html',
        (),
        id='generated-list',
    ),
    pytest.param(
        generated,
        'generated_report_detail',
        'get_report_detail_payload',
        'Report Detail',
        'reports/generated/detail.html',
        (17,),
        id='generated-detail',
    ),
    pytest.param(
        schedules,
        'schedules',
        'get_report_schedules_payload',
        'Report Schedules',
        'reports/schedules/index.html',
        (),
        id='schedules',
    ),
]


@pytest.mark.parametrize(('module', 'route', 'loader', 'title', 'template', 'args'), READ_ROUTES)
@pytest.mark.parametrize('error_kind', ['database', 'filesystem', 'unexpected', 'forbidden', 'not_found'])
def test_registry_read_error_is_not_misclassified(
    monkeypatch, module, route, loader, title, template, args, error_kind
):
    errors = {
        'database': OperationalError('fixture-private-query', {}, RuntimeError('fixture-private-detail')),
        'filesystem': OSError('fixture-private-path'),
        'unexpected': RuntimeError('fixture defect'),
        'forbidden': Forbidden(),
        'not_found': NotFound(),
    }
    error = errors[error_kind]
    monkeypatch.setattr(module, loader, Mock(side_effect=error))
    monkeypatch.setattr(module, 'url_for', lambda *_args, **_kwargs: '/reports/generated')
    fallback = Mock(return_value=('unavailable', 503))
    monkeypatch.setattr(module, 'render_reports_unavailable', fallback)
    route_fn = unwrap(getattr(module, route))

    with Flask(__name__).test_request_context('/reports/?next=/reports/generated'):
        if error_kind in {'database', 'filesystem'}:
            assert route_fn(*args) == ('unavailable', 503)
            fallback.assert_called_once()
            assert fallback.call_args.kwargs['page_title'] == title
            assert 'fixture-private' not in repr(fallback.call_args)
        else:
            with pytest.raises(type(error)) as caught:
                route_fn(*args)
            assert caught.value is error
            fallback.assert_not_called()


@pytest.mark.parametrize(('module', 'route', 'loader', 'title', 'template', 'args'), READ_ROUTES)
def test_registry_read_keeps_template_and_payload(monkeypatch, module, route, loader, title, template, args):
    payload = {'page_title': title}
    monkeypatch.setattr(module, loader, Mock(return_value=payload))
    monkeypatch.setattr(module, 'url_for', lambda *_args, **_kwargs: '/reports/generated')
    render = Mock(return_value='rendered')
    monkeypatch.setattr(module, 'render_template', render)

    with Flask(__name__).test_request_context('/reports/?next=/reports/generated&revision_page=2'):
        assert unwrap(getattr(module, route))(*args) == 'rendered'

    render.assert_called_once_with(template, payload=payload)
    if args:
        assert payload['registry_return_url'] == '/reports/generated'
        assert payload['historical_reconnect_job'] is None
        getattr(module, loader).assert_called_once_with(17, revision_page='2')


@pytest.mark.parametrize('error_type', [StorageRuntimeBusy, StorageRuntimeFenced])
@pytest.mark.parametrize(
    ('route', 'loader', 'title', 'args'),
    [
        ('generated_reports', 'get_generated_reports_payload', 'Generated Reports', ()),
        ('generated_report_detail', 'get_report_detail_payload', 'Report Detail', (17,)),
    ],
)
def test_registry_storage_authority_failure_keeps_bounded_response(monkeypatch, error_type, route, loader, title, args):
    monkeypatch.setattr(generated, loader, Mock(side_effect=error_type('fixture-private-authority')))
    monkeypatch.setattr(generated, 'url_for', lambda *_args, **_kwargs: '/reports/generated')
    fallback = Mock(return_value=('unavailable', 503))
    monkeypatch.setattr(generated, 'render_reports_unavailable', fallback)

    with Flask(__name__).test_request_context('/reports/?next=/reports/generated'):
        assert unwrap(getattr(generated, route))(*args) == ('unavailable', 503)

    assert fallback.call_args.kwargs['page_title'] == title
    assert 'fixture-private' not in repr(fallback.call_args)
