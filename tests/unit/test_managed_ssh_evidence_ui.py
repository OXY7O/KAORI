"""Managed SSH UI includes only the next safe action and no manual token/CLI."""

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader


@pytest.mark.parametrize(
    'state,label,button',
    [
        ('requestable', 'Ready to Prepare', 'Prepare Evidence'),
        ('preparing', 'Preparing Evidence', 'Check Status'),
        ('ready', 'Evidence Ready', ''),
        ('access_required', 'Access Preparation Required', 'Review Access Records'),
        ('unavailable', 'Preparation Unavailable', 'Check Status'),
        ('held', 'Review Required', 'Check Status'),
    ],
)
def test_modal_content_state_has_one_action_and_no_manual_secret_fields(state, label, button):
    root = Path(__file__).resolve().parents[2] / 'app/templates'
    env = Environment(loader=FileSystemLoader(str(root)), autoescape=True)
    env.globals.update(url_for=lambda *a, **kw: '/prepare-evidence', csrf_token=lambda: 'csrf-fixture')
    env.filters['user_datetime'] = str
    html = env.get_template('infrastructure_automation/_managed_ssh_evidence_content.html').render(
        view={'state': state, 'guard': 'a' * 64, 'count': 6, 'expires_at': 'fixture-time'}, connection_id=2
    )
    assert label in html
    assert ('Prepare Evidence' in html) == (state == 'requestable')
    assert ('Check Status' in html) == (button == 'Check Status')
    assert ('Review Access Records' in html) == (button == 'Review Access Records')
    assert 'controller status' not in html.lower()
    if state == 'access_required':
        assert 'automatically' in html.lower()
    assert ('name="guard"' in html) == (state == 'requestable')
    assert ('6/6' in html) == (state == 'ready')
    assert 'private key' not in html.lower() and 'terminal' not in html.lower()
    assert 'credential evidence does not grant access' in html.lower()


@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_missing_controller_marker_returns_safe_ui_without_request(monkeypatch, method):
    from inspect import unwrap
    from types import SimpleNamespace

    from flask import Flask

    from app.infrastructure_automation import host_routes as routes

    app = Flask(__name__)
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'controller_marker', lambda _: None)
    monkeypatch.setattr(routes, 'get_enrollment_connection', lambda _: object())
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda _: True)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(routes, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    monkeypatch.setattr(routes, 'managed_ssh_view', lambda **kw: {'state': 'requestable', 'guard': 'a' * 64})
    monkeypatch.setattr(routes, 'validate_csrf', lambda _: None)
    monkeypatch.setattr(routes, 'render_template', lambda name, **kw: kw['view'])
    monkeypatch.setattr(routes, 'url_for', lambda *a, **kw: '/credential-evidence')

    def denied(**kw):
        pytest.fail('Missing controller must not issue a request')

    monkeypatch.setattr(routes, 'request_managed_evidence', denied)
    with app.test_request_context(
        '/credential-evidence',
        method=method,
        data={'csrf_token': 'fixture', 'guard': 'a' * 64} if method == 'POST' else None,
    ):
        result = unwrap(routes.managed_ssh_evidence)(2)
        if method == 'GET':
            assert result == {'state': 'unavailable'}
        else:
            assert result.status_code == 303
