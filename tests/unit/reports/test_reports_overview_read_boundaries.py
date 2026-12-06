"""Reports Overview keeps dependency and unexpected request failures distinct."""

from inspect import unwrap
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError
from werkzeug.exceptions import Forbidden

from app.reports import routes


@pytest.mark.parametrize(
    'error',
    [
        OperationalError('fixture-private-query', {}, RuntimeError('fixture-private-error')),
        OSError('fixture-private-path'),
    ],
)
def test_overview_dependency_failure_keeps_bounded_response(monkeypatch, error):
    monkeypatch.setattr(routes, 'get_reports_overview_payload', Mock(side_effect=error))
    unavailable = Mock(return_value=('unavailable', 503))
    monkeypatch.setattr(routes, 'render_reports_unavailable', unavailable)
    monkeypatch.setattr(routes, 'url_for', lambda *_args, **_kwargs: '/reports/')
    with Flask(__name__).test_request_context('/reports/'):
        assert unwrap(routes.overview)() == ('unavailable', 503)
    unavailable.assert_called_once()
    assert unavailable.call_args.kwargs['page_title'] == 'Reports Overview'
    assert 'fixture-private' not in repr(unavailable.call_args)


@pytest.mark.parametrize('error', [RuntimeError('fixture defect'), Forbidden()])
def test_overview_does_not_reclassify_unexpected_or_http_failures(monkeypatch, error):
    monkeypatch.setattr(routes, 'get_reports_overview_payload', Mock(side_effect=error))
    unavailable = Mock()
    monkeypatch.setattr(routes, 'render_reports_unavailable', unavailable)
    with Flask(__name__).test_request_context('/reports/'), pytest.raises(type(error)) as exc:
        unwrap(routes.overview)()
    assert exc.value is error
    unavailable.assert_not_called()


@pytest.mark.parametrize(('query', 'tab'), [('estate', 'estate'), ('invalid', 'coverage')])
def test_overview_preserves_success_and_tab_selection(monkeypatch, query, tab):
    payload = {'page_title': 'Reports Overview'}
    monkeypatch.setattr(routes, 'get_reports_overview_payload', Mock(return_value={}))
    normalize = Mock(return_value=payload)
    monkeypatch.setattr(routes, 'normalize_reports_overview_payload', normalize)
    render = Mock(return_value='rendered')
    monkeypatch.setattr(routes, 'render_template', render)
    with Flask(__name__).test_request_context(f'/reports/?tab={query}'):
        assert unwrap(routes.overview)() == 'rendered'
    normalize.assert_called_once_with({})
    render.assert_called_once_with('reports/overview/index.html', payload=payload, active_tab=tab)
