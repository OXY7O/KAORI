"""Read-only Report Templates dependency and request failure contracts."""

from inspect import unwrap
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError
from werkzeug.exceptions import Forbidden

from app.reports.report_templates import routes


def test_template_database_failure_preserves_bounded_unavailable_response(monkeypatch):
    error = OperationalError('fixture-private-query', {}, RuntimeError('fixture-private-error'))
    monkeypatch.setattr(routes, 'get_report_templates_payload', Mock(side_effect=error))
    unavailable = Mock(return_value=('unavailable', 503))
    monkeypatch.setattr(routes, 'render_reports_unavailable', unavailable)
    monkeypatch.setattr(routes, 'url_for', lambda *_args, **_kwargs: '/reports/templates')
    with Flask(__name__).test_request_context('/reports/templates'):
        assert unwrap(routes.report_templates)() == ('unavailable', 503)
    unavailable.assert_called_once()
    assert unavailable.call_args.kwargs['page_title'] == 'Report Templates'
    assert 'fixture-private' not in repr(unavailable.call_args)


@pytest.mark.parametrize('error', [RuntimeError('fixture defect'), Forbidden()])
def test_template_unexpected_and_http_failures_reach_request_owner(monkeypatch, error):
    monkeypatch.setattr(routes, 'get_report_templates_payload', Mock(side_effect=error))
    unavailable = Mock()
    monkeypatch.setattr(routes, 'render_reports_unavailable', unavailable)
    with Flask(__name__).test_request_context('/reports/templates'), pytest.raises(type(error)) as exc:
        unwrap(routes.report_templates)()
    assert exc.value is error
    unavailable.assert_not_called()
