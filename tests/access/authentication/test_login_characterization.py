from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import url_for

from app import create_app
from app.access.authentication import routes as auth_routes
from app.access.authentication.bot_protection.service import BotPolicyMode, BotPolicyState
from app.access.authentication.lockout_policy import LockoutMode
from app.access.authentication.login_protection import LoginRequestProtection
from app.access.authentication.results import AuthResult
from app.bootstrap import presentation as bootstrap_presentation


def _browser_provider(provider_key: str, display_name: str) -> SimpleNamespace:
    return SimpleNamespace(
        provider_key=provider_key,
        key=provider_key,
        display_name=display_name,
    )


@pytest.fixture()
def app(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        auth_routes,
        'check_authentication_database_readiness',
        lambda: SimpleNamespace(ready=True, setup_required=False, missing_tables=()),
    )
    monkeypatch.setattr(auth_routes, 'enabled_sso_providers', lambda: [])
    monkeypatch.setattr(
        auth_routes, 'check_login_request', lambda _username: LoginRequestProtection(LockoutMode.DISABLED, 1)
    )
    monkeypatch.setattr(
        auth_routes,
        'bot_policy_state',
        lambda: BotPolicyState(BotPolicyMode.DISABLED, 'cloudflare_turnstile', None, None, False),
    )
    monkeypatch.setattr(bootstrap_presentation, 'pop_operational_feedback', lambda: None)
    return create_app('testing')


def test_login_page_renders_compact_authentication_surface(app) -> None:
    client = app.test_client()
    with app.test_request_context():
        login_url = url_for('auth.login')

    response = client.get(login_url)
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'Secure Platform Access' in html
    assert 'Welcome Back' in html
    assert 'Remember Me' in html
    assert 'Authentication Activity Is Recorded for Audit' in html
    assert 'auth_login.js' in html


def test_invalid_credentials_return_generic_failure_without_account_disclosure(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit_events: list[tuple[str, str]] = []
    feedback: list[str] = []
    monkeypatch.setattr(
        auth_routes,
        'authenticate',
        lambda _username, _password, **_kwargs: AuthResult(False, 'invalid_credentials', source='database'),
    )
    monkeypatch.setattr(
        auth_routes,
        '_record_result',
        lambda username, result: audit_events.append((username, result.reason)),
    )
    monkeypatch.setattr(
        auth_routes,
        'queue_transient_feedback',
        lambda **payload: feedback.append(str(payload['message'])),
    )

    with app.test_request_context():
        login_url = url_for('auth.login')
    response = app.test_client().post(login_url, data={'username': 'admin', 'password': 'wrong-password'})

    assert response.status_code == 200
    assert audit_events == [('admin', 'invalid_credentials')]
    assert feedback
    assert all('provider' not in message.lower() for message in feedback)
    assert all('role' not in message.lower() for message in feedback)


def test_unsafe_next_target_is_not_reflected_into_login_form(app) -> None:
    with app.test_request_context():
        login_url = url_for('auth.login')
    response = app.test_client().get(login_url, query_string={'next': 'https://example.invalid/phish'})
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'https://example.invalid/phish' not in html


@pytest.mark.parametrize(
    ('providers', 'expected_names'),
    (
        ([_browser_provider('google', 'Google Workspace')], ('Google Workspace',)),
        ([_browser_provider('github', 'GitHub')], ('GitHub',)),
        (
            [
                _browser_provider('google', 'Google Workspace'),
                _browser_provider('github', 'GitHub'),
            ],
            ('Google Workspace', 'GitHub'),
        ),
    ),
)
def test_login_page_renders_browser_sso_actions_when_enabled(
    app,
    monkeypatch: pytest.MonkeyPatch,
    providers: list[SimpleNamespace],
    expected_names: tuple[str, ...],
) -> None:
    monkeypatch.setattr(auth_routes, 'enabled_sso_providers', lambda: providers)

    response = app.test_client().get('/auth/login', query_string={'next': '/reports'})
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'data-kaori-sso-actions' in html
    assert f'data-kaori-sso-provider-count="{len(providers)}"' in html
    assert 'Or Continue With' in html
    assert 'next=/reports' in html

    for provider, expected_name in zip(providers, expected_names, strict=True):
        assert f'data-kaori-sso-provider="{provider.provider_key}"' in html
        assert f'Continue with {expected_name}' in html


def test_login_page_omits_sso_region_when_no_browser_provider_is_enabled(app) -> None:
    response = app.test_client().get('/auth/login')
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'data-kaori-sso-actions' not in html
    assert 'Or Continue With' not in html


@pytest.mark.parametrize('mode', (LockoutMode.MONITOR_ONLY, LockoutMode.ENFORCED))
@pytest.mark.parametrize('origin', (False, True))
def test_identity_budget_preserves_generic_response_and_monitor_semantics(
    app, monkeypatch: pytest.MonkeyPatch, mode: LockoutMode, origin: bool
) -> None:
    protection = LoginRequestProtection(mode, 2, over_budget=True, origin_over_budget=origin)
    monkeypatch.setattr(auth_routes, 'check_login_request', lambda _username: protection)
    evidence = Mock()
    monkeypatch.setattr(auth_routes, 'record_identity_budget_observation', evidence)
    authenticate = Mock(return_value=AuthResult(False, 'invalid_credentials'))
    monkeypatch.setattr(auth_routes, 'authenticate', authenticate)
    monkeypatch.setattr(auth_routes, '_record_result', Mock())
    feedback = Mock()
    monkeypatch.setattr(auth_routes, 'queue_transient_feedback', feedback)
    response = app.test_client().post('/auth/login', data={'username': 'fixture', 'password': 'wrong-password'})
    assert response.status_code == 200
    expected = {'enforced': mode == LockoutMode.ENFORCED}
    if origin:
        expected['origin'] = True
    evidence.assert_called_once_with(**expected)
    assert authenticate.call_count == int(mode == LockoutMode.MONITOR_ONLY)
    assert feedback.call_args.kwargs['message'] == 'Invalid username or password.'


def test_failed_captcha_never_enters_identity_budget_or_password_check(app, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_routes, 'bot_token_verified', lambda *_args: False)
    protection = Mock()
    authenticate = Mock()
    monkeypatch.setattr(auth_routes, 'check_login_request', protection)
    monkeypatch.setattr(auth_routes, 'authenticate', authenticate)
    monkeypatch.setattr(auth_routes, 'record_authentication_activity', Mock())
    monkeypatch.setattr(auth_routes, 'queue_transient_feedback', Mock())
    response = app.test_client().post('/auth/login', data={'username': 'fixture', 'password': 'wrong-password'})
    assert response.status_code == 302
    protection.assert_not_called()
    authenticate.assert_not_called()


def _fixture_authenticated_loader(monkeypatch, actor):
    from app.extensions.login import login_manager

    # The route uses an explicit fixture actor. Keep Flask-Login's independent
    # request-context lookup consistent instead of clearing the synthetic cookie
    # when the disposable DB correctly lacks the fake identity.
    monkeypatch.setattr(
        login_manager,
        '_user_callback',
        lambda identifier: actor if identifier == f'{actor.id}:{actor.auth_session_version}' else None,
    )


def test_issuer_confirmation_displays_same_account_without_logout(app, monkeypatch):
    actor = SimpleNamespace(
        id=2,
        username='super',
        auth_source='database',
        is_authenticated=True,
        is_active=True,
        is_super_admin=True,
        auth_session_version=7,
        has_permission=lambda _: True,
    )
    monkeypatch.setattr(auth_routes, '_issuer_confirmation_available', lambda: True)
    monkeypatch.setattr(auth_routes, 'current_user', actor)
    _fixture_authenticated_loader(monkeypatch, actor)
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '2:7'
    response = client.get('/auth/login?confirm_issuer=12&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Confirm Your Identity' in response.data
    assert b'data-kaori-identity-confirmation' in response.data
    assert b'kaori-login-brand__ambient' not in response.data
    assert b'Return to review' in response.data
    assert b'Confirm without signing out or approving the request.' in response.data
    assert b'Remember Me' not in response.data
    assert b'example.invalid' not in response.data
    with client.session_transaction() as state:
        assert state['_user_id'] == '2:7'


def test_issuer_confirmation_rejects_account_switch_before_authentication(app, monkeypatch):
    actor = SimpleNamespace(
        id=2,
        username='super',
        auth_source='database',
        is_authenticated=True,
        is_active=True,
        is_super_admin=True,
        auth_session_version=7,
    )
    monkeypatch.setattr(auth_routes, '_issuer_confirmation_available', lambda: True)
    monkeypatch.setattr(auth_routes, 'current_user', actor)
    authenticate = Mock()
    monkeypatch.setattr(auth_routes, 'authenticate', authenticate)
    from flask import session
    from werkzeug.exceptions import Forbidden

    with app.test_request_context(
        '/auth/login?confirm_issuer=12', method='POST', data={'username': 'other', 'password': 'fixture'}
    ):
        session['_user_id'] = '2:7'
        with pytest.raises(Forbidden):
            auth_routes.login()
        authenticate.assert_not_called()
        assert session['_user_id'] == '2:7'


def test_issuer_confirmation_keeps_session_while_mfa_is_pending(app, monkeypatch):
    from flask import session

    from app.access.authentication.mfa.policy import MfaGate

    user = SimpleNamespace(id=2)
    proof = SimpleNamespace(generation=7)
    result = AuthResult(True, 'authenticated', source='database', user=user, local_credential_proof=proof)
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    with app.test_request_context():
        session['_user_id'] = '2:7'
        session['auth_session_ref'] = 'fixture-session'
        response = auth_routes._complete_successful_login(result, next_url='/plans', confirm_issuer=12)
        assert response.location.endswith('/auth/mfa')
        assert session['_user_id'] == '2:7'
        assert session['auth_session_ref'] == 'fixture-session'
        assert session[auth_routes.MFA_PENDING_SESSION_KEY]['confirm_issuer'] == 12


def test_issuer_confirmation_cannot_complete_mfa_under_a_different_session(app, monkeypatch):
    from datetime import UTC, datetime

    from flask import session
    from werkzeug.exceptions import Forbidden

    monkeypatch.setattr(auth_routes, '_issuer_confirmation_available', lambda: True)
    monkeypatch.setattr(auth_routes, '_active_local_issuer_checker', lambda: True)
    finish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    with app.test_request_context('/auth/mfa', method='POST'):
        session['_user_id'] = '2:8'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = {
            'user_id': 2,
            'version': 7,
            'attempts': 0,
            'source': 'database',
            'expires_at': datetime.now(UTC).timestamp() + 90,
            'confirm_issuer': 12,
            'next_url': auth_routes._issuer_return_url(12),
        }
        with pytest.raises(Forbidden):
            auth_routes.mfa_challenge()
        assert session['_user_id'] == '2:8'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_issuer_confirmation_only_resumes_fixed_review_after_password(app, monkeypatch):
    from flask import redirect, session

    actor = SimpleNamespace(
        id=2,
        username='super',
        auth_source='database',
        is_authenticated=True,
        is_active=True,
        is_super_admin=True,
        auth_session_version=7,
    )
    monkeypatch.setattr(auth_routes, '_issuer_confirmation_available', lambda: True)
    monkeypatch.setattr(auth_routes, 'current_user', actor)
    auth = AuthResult(
        True, 'authenticated', source='database', user=actor, local_credential_proof=SimpleNamespace(generation=7)
    )
    monkeypatch.setattr(auth_routes, 'authenticate', Mock(return_value=auth))
    monkeypatch.setattr(auth_routes, '_record_result', Mock())
    complete = Mock(side_effect=lambda *_, next_url, **__: redirect(next_url))
    monkeypatch.setattr(auth_routes, '_complete_successful_login', complete)
    with app.test_request_context(
        '/auth/login?confirm_issuer=12',
        method='POST',
        data={'username': 'super', 'password': 'fixture', 'next': '/unrelated', 'remember': 'y'},
    ):
        session['_user_id'] = '2:7'
        response = auth_routes.login()
        assert response.location == auth_routes._issuer_return_url(12)
        complete.assert_called_once_with(
            auth,
            remember_requested=False,
            next_url=response.location,
            confirm_issuer=12,
        )


@pytest.fixture
def local_plan_actor(monkeypatch):
    actor = SimpleNamespace(
        id=7,
        username='fixture',
        auth_source='database',
        is_authenticated=True,
        is_active=True,
        is_super_admin=False,
        auth_session_version=7,
        has_permission=lambda permission: permission in ('integrations.manage', 'inventory.view', 'jobs.execute'),
    )
    monkeypatch.setattr(auth_routes, '_plan_confirmation_available', lambda: True)
    monkeypatch.setattr(auth_routes, 'current_user', actor)
    return actor


def test_plan_confirmation_preserves_current_account_and_exact_modal(app, monkeypatch, local_plan_actor):
    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    ref = 'a' * 64
    response = client.get('/auth/login?confirm_plan=12&plan_ref=' + ref + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Confirm Your Identity' in response.data and b'Immutable Plan Review' in response.data
    assert b'Confirm without signing out or approving the Plan.' in response.data
    assert b'example.invalid' not in response.data and b'Remember Me' not in response.data
    assert b'review_plan=' + ref.encode() in response.data
    assert b'#kubespray-plan-review' in response.data
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'


def test_plan_confirmation_rejects_account_switch_or_mixed_scope(app, monkeypatch, local_plan_actor):
    from flask import session
    from werkzeug.exceptions import BadRequest, Forbidden

    authenticate = Mock()
    monkeypatch.setattr(auth_routes, 'authenticate', authenticate)
    url = '/auth/login?confirm_plan=12&plan_ref=' + 'a' * 64
    with app.test_request_context(url, method='POST', data={'username': 'other', 'password': 'fixture'}):
        session['_user_id'] = '7:7'
        with pytest.raises(Forbidden):
            auth_routes.login()
        assert session['_user_id'] == '7:7'
    with app.test_request_context(url + '&confirm_issuer=12'):
        session['_user_id'] = '7:7'
        with pytest.raises(BadRequest):
            auth_routes.login()
    authenticate.assert_not_called()


def test_plan_confirmation_expired_session_uses_fixed_normal_login_return(app, local_plan_actor):
    local_plan_actor.is_authenticated = False
    ref = 'a' * 64
    response = app.test_client().get('/auth/login?confirm_plan=12&plan_ref=' + ref + '&next=https://example.invalid')
    assert response.status_code == 302
    assert 'example.invalid' not in response.location
    from urllib.parse import parse_qs, urlsplit

    next_url = parse_qs(urlsplit(response.location).query)['next'][0]
    assert 'review_plan=' + ref in next_url and next_url.endswith('#kubespray-plan-review')


def test_plan_confirmation_keeps_session_during_mfa_and_rejects_changed_session(app, monkeypatch, local_plan_actor):
    from flask import session
    from werkzeug.exceptions import Forbidden

    from app.access.authentication.mfa.policy import MfaGate

    plan = {'connection_id': 12, 'fingerprint': 'a' * 64}
    auth = AuthResult(
        True,
        'authenticated',
        source='database',
        user=local_plan_actor,
        local_credential_proof=SimpleNamespace(generation=7),
    )
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    with app.test_request_context('/auth/mfa', method='POST'):
        session['_user_id'] = '7:7'
        session['auth_session_ref'] = 'fixture-session'
        response = auth_routes._complete_successful_login(
            auth, next_url=auth_routes._plan_return_url(plan), confirm_plan=plan
        )
        assert response.location.endswith('/auth/mfa')
        assert session['_user_id'] == '7:7' and session['auth_session_ref'] == 'fixture-session'
        assert session[auth_routes.MFA_PENDING_SESSION_KEY]['confirm_plan'] == plan
        session['_user_id'] = '7:8'
        with pytest.raises(Forbidden):
            auth_routes.mfa_challenge()
        assert session['_user_id'] == '7:8'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_plan_password_confirmation_returns_only_to_exact_review(app, monkeypatch, local_plan_actor):
    from flask import redirect, session

    auth = AuthResult(
        True,
        'authenticated',
        source='database',
        user=local_plan_actor,
        local_credential_proof=SimpleNamespace(generation=7),
    )
    monkeypatch.setattr(auth_routes, 'authenticate', Mock(return_value=auth))
    monkeypatch.setattr(auth_routes, '_record_result', Mock())
    complete = Mock(side_effect=lambda *_, next_url, **__: redirect(next_url))
    monkeypatch.setattr(auth_routes, '_complete_successful_login', complete)
    plan = {'connection_id': 12, 'fingerprint': 'a' * 64}
    with app.test_request_context(
        '/auth/login?confirm_plan=12&plan_ref=' + 'a' * 64,
        method='POST',
        data={'username': 'fixture', 'password': 'fixture', 'next': '/unrelated', 'remember': 'y'},
    ):
        session['_user_id'] = '7:7'
        response = auth_routes.login()
        assert response.location == auth_routes._plan_return_url(plan)
        complete.assert_called_once_with(auth, remember_requested=False, next_url=response.location, confirm_plan=plan)


def test_combined_review_confirmation_preserves_account_and_fixed_return(app, monkeypatch, local_plan_actor):
    from app.infrastructure_automation import remote_job_review

    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    local_plan_actor.has_permission = lambda permission: (
        permission
        in (
            'integrations.manage',
            'inventory.view',
            'jobs.execute',
            'jobs.view',
            'secrets_pki.view',
            'secrets_pki.use_automation_credential',
        )
    )
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    ref = 'b' * 64
    url = '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=combined'
    response = client.get(url + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Technical Preflight Review' in response.data
    assert b'Confirm without signing out or recording a review.' in response.data
    assert b'technical_review=1' in response.data and b'review_ref=' + ref.encode() in response.data
    assert b'example.invalid' not in response.data
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'
    assert client.get(url + '&review_kind=combined').status_code == 400
    assert client.get(url + '&confirm_issuer=12').status_code == 400
    local_plan_actor.has_permission = lambda permission: (
        permission in ('integrations.manage', 'inventory.view', 'jobs.execute')
    )
    from flask import session
    from werkzeug.exceptions import Forbidden

    with app.test_request_context(url):
        session['_user_id'] = '7:7'
        with pytest.raises(Forbidden):
            auth_routes.login()


def test_mfa_confirmation_copy_preserves_separate_decision_boundary():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    template = (root / 'app/templates/access/authentication/mfa_challenge.html').read_text()
    for phrase in (
        'Verification does not record a review.',
        'Verification does not approve the Plan.',
        'Verification does not approve the request.',
        'Verification continues your sign-in.',
    ):
        assert phrase in template
        assert len(phrase) <= 44
    assert 'Use your authenticator app or a recovery code.' in template
    assert 'Restart Identity Confirmation' in template


@pytest.fixture
def enrollment_actor(monkeypatch, local_plan_actor):
    from app.secrets_pki import issuer_web

    actor = local_plan_actor
    actor.has_permission = lambda permission: permission in ('integrations.manage', 'secrets_pki.view')
    _fixture_authenticated_loader(monkeypatch, actor)
    monkeypatch.setattr(auth_routes, '_issuer_confirmation_available', lambda: True)
    monkeypatch.setattr(issuer_web, 'issuer_enrollment_confirmation_available', lambda reference: reference == 'a' * 64)
    return actor


def test_enrollment_confirmation_owner_stays_in_same_session(app, enrollment_actor):
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    ref = 'a' * 64
    response = client.get('/auth/login?confirm_enrollment=' + ref + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Issuer Enrollment' in response.data
    assert b'Confirm Your Identity' in response.data
    assert b'Confirm without signing out or approving the request.' in response.data
    assert b'deployment_ref=' + ref.encode() in response.data
    assert b'example.invalid' not in response.data and b'Remember Me' not in response.data
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'


@pytest.mark.parametrize(('suffix', 'status'), [
    ('b' * 64, 403),
    ('a' * 63, 400),
    ('a' * 64 + '&confirm_issuer=12', 400),
    ('a' * 64 + '&confirm_plan=12&plan_ref=' + 'c' * 64, 400),
])
def test_enrollment_confirmation_rejects_invalid_or_mixed_scope(app, enrollment_actor, suffix, status):
    from flask import session
    from werkzeug.exceptions import HTTPException

    with app.test_request_context('/auth/login?confirm_enrollment=' + suffix):
        session['_user_id'] = '7:7'
        with pytest.raises(HTTPException) as denial:
            auth_routes.login()
        assert denial.value.code == status


def test_enrollment_password_confirmation_cannot_switch_account(app, monkeypatch, enrollment_actor):
    from flask import session
    from werkzeug.exceptions import Forbidden

    authenticate = Mock()
    monkeypatch.setattr(auth_routes, 'authenticate', authenticate)
    with app.test_request_context('/auth/login?confirm_enrollment=' + 'a' * 64, method='POST',
                                  data={'username': 'other', 'password': 'fixture'}):
        session['_user_id'] = '7:7'
        with pytest.raises(Forbidden):
            auth_routes.login()
        assert session['_user_id'] == '7:7'
    authenticate.assert_not_called()


def test_enrollment_password_confirmation_returns_only_to_exact_scope(app, monkeypatch, enrollment_actor):
    from flask import redirect, session

    auth = AuthResult(True, 'authenticated', source='database', user=enrollment_actor,
                      local_credential_proof=SimpleNamespace(generation=7))
    monkeypatch.setattr(auth_routes, 'authenticate', Mock(return_value=auth))
    monkeypatch.setattr(auth_routes, '_record_result', Mock())
    complete = Mock(side_effect=lambda *_, next_url, **__: redirect(next_url))
    monkeypatch.setattr(auth_routes, '_complete_successful_login', complete)
    ref = 'a' * 64
    with app.test_request_context('/auth/login?confirm_enrollment=' + ref, method='POST',
                                  data={'username': 'fixture', 'password': 'fixture', 'remember': 'y', 'next': '/other'}):
        session['_user_id'] = '7:7'
        response = auth_routes.login()
        assert response.location == auth_routes._enrollment_return_url(ref)
        complete.assert_called_once_with(auth, remember_requested=False, next_url=response.location,
                                         confirm_enrollment=ref)


def test_enrollment_mfa_preserves_session_and_rejects_changed_generation(app, monkeypatch, enrollment_actor):
    from flask import session
    from werkzeug.exceptions import Forbidden

    from app.access.authentication.mfa.policy import MfaGate

    ref = 'a' * 64
    result = AuthResult(True, 'authenticated', source='database', user=enrollment_actor,
                        local_credential_proof=SimpleNamespace(generation=7))
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    with app.test_request_context('/auth/mfa', method='POST'):
        session['_user_id'] = '7:7'
        session['auth_session_ref'] = 'fixture-session'
        response = auth_routes._complete_successful_login(result, next_url=auth_routes._enrollment_return_url(ref),
                                                          confirm_enrollment=ref)
        assert response.location.endswith('/auth/mfa')
        assert session['_user_id'] == '7:7' and session['auth_session_ref'] == 'fixture-session'
        assert session[auth_routes.MFA_PENDING_SESSION_KEY]['confirm_enrollment'] == ref
        session['_user_id'] = '7:8'
        with pytest.raises(Forbidden):
            auth_routes.mfa_challenge()
        assert session['_user_id'] == '7:8'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_enrollment_mfa_renders_and_returns_to_same_scope(app, monkeypatch, enrollment_actor):
    from datetime import UTC, datetime

    from flask import session

    from app.access.authentication.mfa.policy import MfaGate

    ref = 'a' * 64
    monkeypatch.setattr(auth_routes, 'load_pending_mfa_user', lambda _: enrollment_actor)
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock(return_value=SimpleNamespace())
    establish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    monkeypatch.setattr(auth_routes, '_establish_pending_mfa_session', establish)
    with app.test_request_context('/auth/mfa', method='POST', data={'verification_code': '123456'}):
        session['_user_id'] = '7:7'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = {
            'user_id': 7, 'version': 7, 'source': 'database', 'attempts': 0,
            'remember': False, 'expires_at': datetime.now(UTC).timestamp() + 90,
            'confirm_enrollment': ref, 'next_url': auth_routes._enrollment_return_url(ref),
        }
        response = auth_routes.mfa_challenge()
        assert response.location == auth_routes._enrollment_return_url(ref)
        finish.assert_called_once()
        establish.assert_called_once()


def test_expired_enrollment_mfa_restarts_same_workflow_without_logout(app, enrollment_actor):
    from datetime import UTC, datetime

    from flask import session

    ref = 'a' * 64
    with app.test_request_context('/auth/mfa'):
        session['_user_id'] = '7:7'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = {
            'user_id': 7, 'version': 7, 'source': 'database', 'attempts': 0,
            'expires_at': datetime.now(UTC).timestamp() - 1,
            'confirm_enrollment': ref, 'next_url': auth_routes._enrollment_return_url(ref),
        }
        response = auth_routes.mfa_challenge()
        assert response.location.endswith('/auth/login?confirm_enrollment=' + ref)
        assert session['_user_id'] == '7:7'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
