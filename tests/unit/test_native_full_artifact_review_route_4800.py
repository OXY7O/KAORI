"""Exact full artifact route and Violet role presentation."""

from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from flask import Flask
from jinja2 import Environment, FileSystemLoader, select_autoescape
from werkzeug.exceptions import HTTPException
from wtforms.validators import ValidationError

from app.infrastructure_automation import host_routes as routes
from app.infrastructure_automation import managed_native_full_artifact_review as owner
from app.infrastructure_automation import remote_combined_technical_review_ui as ui


@pytest.mark.parametrize(
    'mode', ['valid', 'stale', 'wrong', 'csrf', 'extra', 'foreign', 'disabled', 'external', 'source']
)
def test_route(monkeypatch, mode):
    app = Flask(__name__)
    calls = []
    monkeypatch.setattr(routes, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    monkeypatch.setattr(routes, 'review_enabled', lambda: mode != 'disabled')
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(
        routes, 'get_enrollment_connection', lambda cid: SimpleNamespace(id=cid, environment='development')
    )
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda _: mode != 'foreign')
    monkeypatch.setattr(
        routes,
        'current_user',
        SimpleNamespace(
            id=12, is_active=True, auth_source='ldap' if mode == 'external' else 'database', auth_session_version=3
        ),
    )
    monkeypatch.setattr(routes, 'login_fresh', lambda: mode != 'stale')
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *a, **kw: True)
    monkeypatch.setattr(routes, 'is_htmx_request', lambda: True)
    monkeypatch.setattr(routes, 'htmx_target', lambda: 'automation-combined-review-slot')
    monkeypatch.setattr(routes, 'url_for', lambda *a, **kw: '/review')

    def csrf(token):
        if mode == 'csrf':
            raise ValidationError('bad')

    monkeypatch.setattr(routes, 'validate_csrf', csrf)
    monkeypatch.setattr(ui, 'read_combined_review_source', lambda: None if mode == 'source' else object())

    def approve(**kw):
        calls.append(kw)
        if mode == 'wrong':
            raise ValueError('stale')

    monkeypatch.setattr(owner, 'approve_full_artifact_review', approve)
    data = {'csrf_token': 'fixture', 'guard': 'a' * 64}
    if mode == 'extra':
        data['actor_id'] = '99'
    with app.test_request_context('/approval', method='POST', data=data):
        if mode in ('csrf', 'extra', 'foreign', 'disabled', 'external'):
            with pytest.raises(HTTPException) as exc:
                unwrap(routes.native_full_artifact_approval)(2)
            assert exc.value.code == {'csrf': 400, 'extra': 400, 'foreign': 404, 'disabled': 404, 'external': 403}[mode]
            assert not calls
        else:
            result = unwrap(routes.native_full_artifact_approval)(2)
            if mode == 'valid':
                assert result.status_code == 303 and calls[0]['actor_id'] == 12
            else:
                assert result[1] == (403 if mode == 'stale' else 409) and 'HX-Redirect' not in result[2]
                assert len(calls) == int(mode == 'wrong')


@pytest.mark.parametrize(
    'role,state,editable',
    [
        ('owner', 'owner_required', True),
        ('checker', 'owner_required', False),
        ('checker', 'checker_required', True),
        ('owner', 'approved', False),
        ('checker', 'held', False),
    ],
)
@pytest.mark.parametrize('fresh', [True, False])
def test_artifact_card_exact_review_or_identity(role, state, editable, fresh):
    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'), autoescape=select_autoescape()
    )
    env.globals.update(url_for=lambda view, **kw: '/' + view + '?' + urlencode(kw), csrf_token=lambda: 'fixture')
    env.filters['user_datetime'] = lambda _: '2 Jan 2027 05:00 WIB'
    html = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        connection_id=2,
        posture=ui.unavailable().presentation(),
        owner_review=None,
        artifact_review=dict(
            state=state,
            role=role,
            guard='a' * 64 if editable else None,
            expires_at='2027-01-01T22:00:00+00:00',
            source='b' * 40,
            gate_image='sha256:' + 'c' * 64,
            controller_image='sha256:' + 'd' * 64,
            plan_fingerprint='e' * 64,
        ),
        fresh=fresh,
        feedback=None,
        confirm_ref=None,
        review_changed=False,
    )
    assert 'Full Preflight Artifact Review' in html
    assert ('native_full_artifact_approval?' in html) == (editable and fresh)
    if editable and fresh:
        assert 'name="guard"' in html and 'hx-sync="#automation-combined-review-slot:drop"' in html
    if editable and not fresh:
        assert 'review_kind=native-full-artifact' in html
    assert 'name="actor_id"' not in html and 'no host access' in html


def test_full_artifact_identity_confirmation_matches_only_exact_guard(monkeypatch):
    from app.access.authentication import routes as auth

    value = dict(connection_id=2, fingerprint='a' * 64, purpose='native_full_artifact_review')
    actor = SimpleNamespace(id=12)
    monkeypatch.setattr(auth, 'current_user', actor)

    def ref(cid, current):
        assert cid == 2 and current is actor
        return 'a' * 64

    monkeypatch.setattr(owner, 'confirmation_ref', ref)
    assert auth._valid_plan_confirmation(value)
    assert auth._plan_review_kind(value) == 'native-full-artifact'
    assert auth._review_confirmation_matches(value)
    assert not auth._review_confirmation_matches(dict(value, fingerprint='b' * 64))
