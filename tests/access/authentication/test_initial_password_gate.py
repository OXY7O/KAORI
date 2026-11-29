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
    monkeypatch.setattr(login, 'current_user', SimpleNamespace(is_authenticated=True, must_change_password=True))
    login.register_initial_password_gate(app)
    return app


def test_initial_password_restricts_direct_navigation(app):
    client = app.test_client()
    assert client.get('/protected').location == '/initial'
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
