"""Owner-only modal action has exact CSRF/scope/identity boundary."""

from inspect import unwrap
from types import SimpleNamespace

import pytest
from flask import Flask
from werkzeug.exceptions import HTTPException
from wtforms.validators import ValidationError

from app.infrastructure_automation import host_routes as routes
from app.infrastructure_automation import managed_native_setup_review as owner
from app.infrastructure_automation import remote_combined_technical_review_ui as ui


@pytest.mark.parametrize(
    'mode', ['valid', 'stale', 'wrong-guard', 'bad-csrf', 'extra', 'foreign', 'disabled', 'external', 'source-missing']
)
def test_approval_route_exact_fresh_owner_or_clear_refusal(monkeypatch, mode):
    app = Flask(__name__)
    calls = []
    guard = 'a' * 64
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
    monkeypatch.setattr(routes, 'url_for', lambda *a, **kw: '/same-modal')
    monkeypatch.setattr(routes, 'is_htmx_request', lambda: True)
    monkeypatch.setattr(routes, 'htmx_target', lambda: 'automation-combined-review-slot')
    monkeypatch.setattr(routes, 'queue_transient_feedback', lambda **kw: calls.append(kw['title']))
    monkeypatch.setattr(ui, 'read_combined_review_source', lambda: None if mode == 'source-missing' else object())

    def csrf(value):
        if mode == 'bad-csrf' or value != 'token':
            raise ValidationError()

    monkeypatch.setattr(routes, 'validate_csrf', csrf)

    def approve(**kw):
        calls.append('approve')
        assert kw['actor_id'] == 12 and kw['connection_id'] == 2 and kw['auth_generation'] == 3
        if mode == 'wrong-guard':
            raise ValueError('fixture')
        assert kw['guard'] == guard
        return 'b' * 64

    monkeypatch.setattr(owner, 'approve_owner_review', approve)
    data = dict(csrf_token='token', guard='c' * 64 if mode == 'wrong-guard' else guard)
    if mode == 'extra':
        data['actor_id'] = '13'
    with app.test_request_context('/approval', method='POST', data=data):
        if mode in ('bad-csrf', 'extra', 'foreign', 'disabled', 'external'):
            with pytest.raises(HTTPException) as exc:
                unwrap(routes.native_source_setup_approval)(2)
            assert (
                exc.value.code
                == {'bad-csrf': 400, 'extra': 400, 'foreign': 404, 'disabled': 404, 'external': 403}[mode]
            )
            assert 'approve' not in calls
        else:
            response = unwrap(routes.native_source_setup_approval)(2)
            if mode == 'valid':
                assert response.status_code == 303 and calls == ['approve']
            else:
                assert response[1] == (403 if mode == 'stale' else 409)
                assert response[2]['X-Kaori-Combined-Review'] == (
                    'recent-sign-in-required' if mode == 'stale' else 'review-changed'
                )
                assert 'HX-Redirect' not in response[2]
                assert calls == (['approve'] if mode == 'wrong-guard' else [])
    assert calls.count('approve') <= 1


@pytest.mark.parametrize('state', ['reviewable', 'approved', 'held', 'sources_required'])
@pytest.mark.parametrize('fresh', [True, False])
def test_owner_card_has_no_duplicate_review_or_unbound_action(state, fresh):
    from pathlib import Path
    from urllib.parse import urlencode

    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'), autoescape=select_autoescape()
    )
    env.globals.update(url_for=lambda view, **kw: '/' + view + '?' + urlencode(kw), csrf_token=lambda: 'fixture-token')
    env.filters['user_datetime'] = lambda _: '01 Jan 2027 01:00 WIB'
    posture = ui.unavailable().presentation()
    data = dict(
        state=state,
        registered_count=1 if state != 'sources_required' else 0,
        remaining=('DNS Resolution', 'Network Policy', 'Privilege Eligibility'),
        guard='a' * 64 if state == 'reviewable' else None,
        expires_at='2026-12-31T18:00:00+00:00',
    )
    html = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        connection_id=2,
        posture=posture,
        owner_review=data,
        fresh=fresh,
        feedback=None,
        review_changed=False,
        confirm_ref=None,
    )
    assert html.count('data-kaori-native-owner-review') == 1
    assert ('Approve Setup' in html) == (state == 'reviewable' and fresh)
    assert ('review_kind=native-setup' in html) == (state == 'reviewable' and not fresh)
    assert 'name="actor_id"' not in html and 'name="intent_fingerprint"' not in html
    assert ('name="guard"' in html) == (state == 'reviewable' and fresh)
