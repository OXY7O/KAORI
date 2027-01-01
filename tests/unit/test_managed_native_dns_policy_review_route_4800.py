"""Native DNS policy modal action has exact CSRF/scope/identity boundary."""

from inspect import unwrap
from types import SimpleNamespace

import pytest
from flask import Flask
from werkzeug.exceptions import HTTPException
from wtforms.validators import ValidationError

from app.infrastructure_automation import host_routes as routes
from app.infrastructure_automation import managed_native_dns_policy_review as owner
from app.infrastructure_automation import remote_combined_technical_review_ui as ui


@pytest.mark.parametrize(
    'mode',
    [
        'valid',
        'valid-declare',
        'valid-refresh',
        'missing-row',
        'duplicate-reference',
        'stale',
        'wrong-guard',
        'bad-csrf',
        'extra',
        'foreign',
        'disabled',
        'external',
        'source-missing',
    ],
)
def test_dns_approval_route_exact_fresh_actor_or_clear_refusal(monkeypatch, mode):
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
        assert kw['guard_value'] == guard
        if mode == 'valid-declare':
            assert kw['provider_policy_reference'] == 'policy-ref'
            assert kw['rows'] == [
                dict(asset_id='a', name='a.example.test', expected_ipv4=None),
                dict(asset_id='b', name='b.example.test', expected_ipv4='192.0.2.1'),
                dict(asset_id='c', name='c.example.test', expected_ipv4=None),
            ]
        else:
            assert kw['provider_policy_reference'] is None and kw['rows'] is None
        return 'b' * 64

    def refresh(**kw):
        calls.append('refresh')
        assert kw['actor_id'] == 12 and kw['auth_generation'] == 3 and kw['guard_value'] == guard
        assert 'provider_policy_reference' not in kw and 'rows' not in kw

    monkeypatch.setattr(owner, 'approve_dns_policy_review', approve)
    monkeypatch.setattr(owner, 'request_dns_policy_refresh', refresh)
    data = dict(csrf_token='token', operation='confirm', guard='c' * 64 if mode == 'wrong-guard' else guard)
    if mode == 'valid-refresh':
        data['operation'] = 'refresh'
    if mode in ('valid-declare', 'missing-row', 'duplicate-reference'):
        data.update(
            operation='declare',
            provider_policy_reference='policy-ref',
            asset_id=['a', 'b', 'c'],
            dns_name=['a.example.test', 'b.example.test', 'c.example.test'],
            expected_ipv4=['', '192.0.2.1', ''],
        )
        if mode == 'missing-row':
            data['asset_id'].pop()
        if mode == 'duplicate-reference':
            data['provider_policy_reference'] = ['policy-ref', 'other']
    if mode == 'extra':
        data['actor_id'] = '13'
    with app.test_request_context('/approval', method='POST', data=data):
        if mode in ('bad-csrf', 'extra', 'foreign', 'disabled', 'external', 'missing-row', 'duplicate-reference'):
            with pytest.raises(HTTPException) as exc:
                unwrap(routes.native_dns_policy_approval)(2)
            assert (
                exc.value.code
                == {
                    'bad-csrf': 400,
                    'extra': 400,
                    'foreign': 404,
                    'disabled': 404,
                    'external': 403,
                    'missing-row': 400,
                    'duplicate-reference': 400,
                }[mode]
            )
            assert 'approve' not in calls
        else:
            response = unwrap(routes.native_dns_policy_approval)(2)
            if mode in ('valid', 'valid-declare', 'valid-refresh'):
                assert response.status_code == 303 and calls == ['refresh' if mode == 'valid-refresh' else 'approve']
            else:
                assert response[1] == (403 if mode == 'stale' else 409)
                assert response[2]['X-Kaori-Combined-Review'] == (
                    'recent-sign-in-required' if mode == 'stale' else 'review-changed'
                )
                assert 'HX-Redirect' not in response[2]
                assert calls == (['approve'] if mode == 'wrong-guard' else [])
    assert calls.count('approve') <= 1


@pytest.mark.parametrize(
    'role,state,editable',
    [
        ('owner', 'owner_required', True),
        ('checker', 'owner_required', False),
        ('checker', 'checker_required', True),
        ('owner', 'checker_required', False),
        ('owner', 'approved', False),
        ('checker', 'held', False),
        ('owner', 'expired', True),
        ('checker', 'expired', False),
        ('owner', 'refresh_requested', False),
    ],
)
@pytest.mark.parametrize('fresh', [True, False])
def test_dns_card_exact_review_or_confirm_identity(role, state, editable, fresh):
    from pathlib import Path
    from urllib.parse import urlencode

    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'), autoescape=select_autoescape()
    )
    env.globals.update(url_for=lambda view, **kw: '/' + view + '?' + urlencode(kw), csrf_token=lambda: 'fixture-token')
    env.filters['user_datetime'] = lambda _: '1 Jan 2027 01:00 WIB'
    html = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        connection_id=2,
        posture=ui.unavailable().presentation(),
        owner_review=None,
        dns_review=dict(
            state=state,
            role=role,
            targets=[dict(asset_id='a', alias='host-a')],
            rows=[],
            provider_policy_reference=None,
            guard='a' * 64 if editable else None,
            expires_at='2027-01-01T01:00:00+00:00',
        ),
        fresh=fresh,
        feedback=None,
        review_changed=False,
        confirm_ref=None,
    )
    assert html.count('data-kaori-native-dns-policy-review') == 1
    assert ('Record DNS Policy' in html) == (editable and fresh and role == 'owner' and state == 'owner_required')
    assert ('Request Fresh Review' in html) == (editable and fresh and state == 'expired')
    assert ('Confirm Independent DNS Review' in html) == (editable and fresh and role == 'checker')
    assert ('review_kind=native-dns' in html) == (editable and not fresh)
    assert 'name="actor_id"' not in html and 'name="key_creation_authorized"' not in html


@pytest.mark.parametrize('role,expected', [('owner', True), ('checker', True), ('neither', False)])
def test_native_dns_policy_confirm_identity_preliminary_role_permission(monkeypatch, role, expected):
    from app.access.authentication import routes as auth
    from app.infrastructure_automation import managed_native_setup_review as setup
    from app.infrastructure_automation import remote_job_review

    common = setup._REQUIRED - {'secrets_pki.request_credential_issuer'}
    permission = {
        'owner': {'secrets_pki.request_credential_issuer'},
        'checker': {'secrets_pki.approve_credential_issuer'},
        'neither': set(),
    }[role]
    monkeypatch.setattr(auth, 'current_user', SimpleNamespace(has_permission=(common | permission).__contains__))
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    assert auth._active_combined_review_participant({'purpose': 'native_dns_policy_review'}) is expected
    # Existing single-owner source setup is not widened.
    assert auth._active_combined_review_participant({'purpose': 'native_source_setup_review'}) is (role == 'owner')


@pytest.mark.parametrize('role,code', [('owner', 404), ('checker', 404), ('neither', 403)])
def test_dns_review_route_admits_either_role_to_exact_service_guard(monkeypatch, role, code):
    from app.access.rbac import decorators
    from app.infrastructure_automation import managed_native_setup_review as setup

    app = Flask(__name__)
    app.config['LOGIN_DISABLED'] = True
    keys = (setup._REQUIRED - {'secrets_pki.request_credential_issuer'}) | {
        'owner': {'secrets_pki.request_credential_issuer'},
        'checker': {'secrets_pki.approve_credential_issuer'},
        'neither': set(),
    }[role]
    monkeypatch.setattr(decorators, 'current_user', SimpleNamespace(has_permission=keys.__contains__))
    # The actual decorated entry point reaches its local review gate only
    # for one of the two permitted role classes; exact actor is locked in service.
    monkeypatch.setattr(routes, 'review_enabled', lambda: False)
    with app.test_request_context('/approval', method='POST'):
        with pytest.raises(HTTPException) as exc:
            routes.native_dns_policy_approval(2)
        assert exc.value.code == code
