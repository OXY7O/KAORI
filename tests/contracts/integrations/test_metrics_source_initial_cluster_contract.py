from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from werkzeug.exceptions import NotFound

from app.integrations.observability.metrics_source.application import registration_web


@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_missing_initial_cluster_stops_scoped_registration(monkeypatch, method):
    app = Flask(__name__)
    register = Mock(return_value=('unexpected registration', None))
    monkeypatch.setattr(registration_web, '_provider_or_404', Mock())
    monkeypatch.setattr(registration_web, 'get_cluster_by_id', Mock(return_value=None))
    monkeypatch.setattr(registration_web, 'MetricsSourceForm', Mock())
    monkeypatch.setattr(registration_web, 'render_template', Mock())
    monkeypatch.setattr(registration_web, '_register_submitted_source', register)
    params = {'query_string': {'cluster_id': 'removed'}} if method == 'GET' else {'data': {'cluster_id': 'removed'}}

    with app.test_request_context(method=method, **params), pytest.raises(NotFound):
        registration_web.new_instance_response(provider_key='prometheus')

    register.assert_not_called()


@pytest.mark.parametrize('cluster_id', ['', 'existing'])
def test_registration_preserves_optional_cluster_scope(monkeypatch, cluster_id):
    app = Flask(__name__)
    cluster = SimpleNamespace(id=cluster_id) if cluster_id else None
    lookup = Mock(return_value=cluster)
    register = Mock(return_value=('registered', None))
    monkeypatch.setattr(registration_web, '_provider_or_404', Mock())
    monkeypatch.setattr(registration_web, 'get_cluster_by_id', lookup)
    monkeypatch.setattr(registration_web, 'MetricsSourceForm', Mock())
    monkeypatch.setattr(registration_web, '_register_submitted_source', register)

    with app.test_request_context(method='POST', data={'cluster_id': cluster_id}):
        assert registration_web.new_instance_response(provider_key='prometheus') == 'registered'

    if cluster_id:
        lookup.assert_called_once_with(cluster_id)
    else:
        lookup.assert_not_called()
    assert register.call_args.kwargs['initial_cluster'] is cluster
