from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from flask import Flask
from flask_login import LoginManager

from app.access.activity_audit import routes


def _client(monkeypatch, permissions):
    app = Flask(__name__)
    app.config['TESTING'] = True
    actor = SimpleNamespace(is_authenticated=True, has_permission=permissions.__contains__)
    login_manager = LoginManager(app)
    login_manager.request_loader(lambda request: actor)
    app.register_blueprint(routes.bp, url_prefix='/audit', name_prefix='access')
    return app.test_client()


def test_administrative_redirect_does_not_materialize_evidence(monkeypatch):
    client = _client(monkeypatch, {'activity_audit.view', 'jobs.view'})

    def fail_if_called(**kwargs):
        raise AssertionError('The destination, not the redirect, should load records.')

    monkeypatch.setattr(routes, 'build_administrative_evidence_context', fail_if_called)
    response = client.get('/audit/administrative-evidence?admin_search=backup&admin_page=2')
    assert response.status_code == 302
    params = parse_qs(urlsplit(response.location).query)
    assert params['view'] == ['administrative']
    assert params['admin_scope'] == ['automatic-jobs']
    assert params['admin_search'] == ['backup']
    assert params['admin_page'] == ['2']


def test_administrative_redirect_rejects_unavailable_scope(monkeypatch):
    client = _client(monkeypatch, {'activity_audit.view', 'jobs.view'})
    response = client.get('/audit/administrative-evidence?admin_scope=tenant-sync')
    assert response.status_code == 403


def test_administrative_partial_loads_evidence(monkeypatch):
    client = _client(monkeypatch, {'activity_audit.view', 'jobs.view'})
    calls = []
    evidence = {'scope': 'automatic-jobs'}
    monkeypatch.setattr(
        routes, 'build_administrative_evidence_context', lambda **kwargs: calls.append(kwargs) or evidence
    )
    monkeypatch.setattr(routes, 'render_template', lambda name, **ctx: ctx['administrative_evidence']['scope'])
    response = client.get('/audit/administrative-evidence', headers={'HX-Request': 'true'})
    assert response.status_code == 200
    assert response.get_data(as_text=True) == 'automatic-jobs'
    assert len(calls) == 1
