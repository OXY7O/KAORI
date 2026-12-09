"""Restricted bootstrap session regression (#5581)."""

from types import SimpleNamespace

import pytest
from flask import Flask

from app.extensions import login


@pytest.fixture
def app(monkeypatch):
    app = Flask(__name__)
    app.add_url_rule('/initial', 'settings.initial_password', lambda: 'replace', methods=['GET', 'POST'])
    app.add_url_rule('/logout', 'auth.logout', lambda: 'logout', methods=['POST'])
    app.add_url_rule('/protected', 'protected', lambda: 'protected', methods=['GET', 'POST'])
    app.add_url_rule('/health/live', 'health.live', lambda: 'live')
    app.add_url_rule('/health/ready', 'health.ready', lambda: 'ready')
    monkeypatch.setattr(login, 'current_user', SimpleNamespace(is_authenticated=True, must_change_password=True))
    login.register_initial_password_gate(app)
    return app


def test_initial_password_restricts_direct_navigation(app):
    client = app.test_client()
    redirect_response = client.get('/protected')
    assert redirect_response.location == '/initial'
    assert 'no-store' in redirect_response.headers['Cache-Control']
    assert client.post('/protected').status_code == 403
    assert client.get('/protected', headers={'Accept': 'application/json'}).status_code == 403
    response = client.get('/protected', headers={'HX-Request': 'true'})
    assert response.status_code == 403
    assert response.headers['HX-Redirect'] == '/initial'
    assert client.get('/initial').status_code == 200
    assert client.post('/logout').status_code == 200


def test_existing_account_is_not_restricted(app, monkeypatch):
    monkeypatch.setattr(login, 'current_user', SimpleNamespace(is_authenticated=True, must_change_password=False))
    assert app.test_client().get('/protected').data == b'protected'


def test_public_health_probes_are_not_session_admission_surfaces(app, monkeypatch):
    class UnexpectedUserLoad:
        @property
        def is_authenticated(self):
            raise AssertionError('public health probe attempted to load session user')

    monkeypatch.setattr(login, 'current_user', UnexpectedUserLoad())
    client = app.test_client()
    assert client.get('/health/live').data == b'live'
    assert client.get('/health/ready').data == b'ready'
