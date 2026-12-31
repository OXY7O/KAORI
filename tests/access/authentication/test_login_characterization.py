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
    from app.infrastructure_automation import remote_combined_technical_review_ui, remote_job_review

    monkeypatch.setattr(
        remote_combined_technical_review_ui,
        'combined_confirmation_ref',
        lambda cid, actor: 'b' * 64 if cid == 12 and actor.id == 7 else None,
        raising=False,
    )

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
    changed = client.get(url.replace(ref, 'c' * 64))
    assert changed.status_code == 303
    assert 'technical_review=1' in changed.location and 'review_ref=' not in changed.location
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


@pytest.mark.parametrize(
    ('suffix', 'status'),
    [
        ('b' * 64, 403),
        ('a' * 63, 400),
        ('a' * 64 + '&confirm_issuer=12', 400),
        ('a' * 64 + '&confirm_plan=12&plan_ref=' + 'c' * 64, 400),
    ],
)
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
    with app.test_request_context(
        '/auth/login?confirm_enrollment=' + 'a' * 64, method='POST', data={'username': 'other', 'password': 'fixture'}
    ):
        session['_user_id'] = '7:7'
        with pytest.raises(Forbidden):
            auth_routes.login()
        assert session['_user_id'] == '7:7'
    authenticate.assert_not_called()


def test_enrollment_password_confirmation_returns_only_to_exact_scope(app, monkeypatch, enrollment_actor):
    from flask import redirect, session

    auth = AuthResult(
        True,
        'authenticated',
        source='database',
        user=enrollment_actor,
        local_credential_proof=SimpleNamespace(generation=7),
    )
    monkeypatch.setattr(auth_routes, 'authenticate', Mock(return_value=auth))
    monkeypatch.setattr(auth_routes, '_record_result', Mock())
    complete = Mock(side_effect=lambda *_, next_url, **__: redirect(next_url))
    monkeypatch.setattr(auth_routes, '_complete_successful_login', complete)
    ref = 'a' * 64
    with app.test_request_context(
        '/auth/login?confirm_enrollment=' + ref,
        method='POST',
        data={'username': 'fixture', 'password': 'fixture', 'remember': 'y', 'next': '/other'},
    ):
        session['_user_id'] = '7:7'
        response = auth_routes.login()
        assert response.location == auth_routes._enrollment_return_url(ref)
        complete.assert_called_once_with(
            auth, remember_requested=False, next_url=response.location, confirm_enrollment=ref
        )


def test_enrollment_mfa_preserves_session_and_rejects_changed_generation(app, monkeypatch, enrollment_actor):
    from flask import session
    from werkzeug.exceptions import Forbidden

    from app.access.authentication.mfa.policy import MfaGate

    ref = 'a' * 64
    result = AuthResult(
        True,
        'authenticated',
        source='database',
        user=enrollment_actor,
        local_credential_proof=SimpleNamespace(generation=7),
    )
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    with app.test_request_context('/auth/mfa', method='POST'):
        session['_user_id'] = '7:7'
        session['auth_session_ref'] = 'fixture-session'
        response = auth_routes._complete_successful_login(
            result, next_url=auth_routes._enrollment_return_url(ref), confirm_enrollment=ref
        )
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
            'user_id': 7,
            'version': 7,
            'source': 'database',
            'attempts': 0,
            'remember': False,
            'expires_at': datetime.now(UTC).timestamp() + 90,
            'confirm_enrollment': ref,
            'next_url': auth_routes._enrollment_return_url(ref),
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
            'user_id': 7,
            'version': 7,
            'source': 'database',
            'attempts': 0,
            'expires_at': datetime.now(UTC).timestamp() - 1,
            'confirm_enrollment': ref,
            'next_url': auth_routes._enrollment_return_url(ref),
        }
        response = auth_routes.mfa_challenge()
        assert response.location.endswith('/auth/login?confirm_enrollment=' + ref)
        assert session['_user_id'] == '7:7'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session


def test_access_checker_confirmation_is_same_account_and_fixed_queue(app, monkeypatch, local_plan_actor):
    from flask import session

    from app.infrastructure_automation import access_review_inbox

    ref = 'c' * 64
    local_plan_actor.has_permission = lambda key: (
        key in ('integrations.manage', 'inventory.view', 'secrets_pki.view', 'roles.manage', 'users.manage')
    )
    monkeypatch.setattr(
        access_review_inbox,
        'access_confirmation_ref',
        lambda cid, actor: ref if cid == 12 and actor.id == 7 else None,
        raising=False,
    )
    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    url = '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=access'
    response = client.get(url + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Access Checker Review' in response.data
    assert b'Confirm without signing out or recording a review.' in response.data
    assert b'access-checker' in response.data and b'review_ref=' + ref.encode() in response.data
    assert b'example.invalid' not in response.data
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'
    assert client.get(url + '&review_kind=access').status_code == 400
    assert client.get(url + '&confirm_issuer=12').status_code == 400
    from werkzeug.exceptions import Forbidden

    with app.test_request_context(url):
        session['_user_id'] = '7:8'
        with pytest.raises(Forbidden):
            auth_routes.login()
    # Queue changed: nothing is authenticated or recorded, return to the checker.
    changed = client.get(url.replace(ref, 'd' * 64))
    assert changed.status_code == 303
    assert 'access-checker' in changed.location and 'review_ref=' not in changed.location


@pytest.mark.parametrize(
    'expired, changed, expected',
    [(True, False, 'auth/login'), (False, True, 'access-checker'), (True, True, 'access-checker')],
)
def test_access_checker_mfa_expiry_or_queue_change_preserves_session(
    app, monkeypatch, local_plan_actor, expired, changed, expected
):
    from datetime import UTC, datetime

    from flask import session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import access_review_inbox

    ref = 'c' * 64
    local_plan_actor.has_permission = lambda key: (
        key in ('integrations.manage', 'inventory.view', 'secrets_pki.view', 'roles.manage', 'users.manage')
    )
    monkeypatch.setattr(access_review_inbox, 'access_confirmation_ref', lambda *_: 'd' * 64 if changed else ref)
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'access_checker_review'}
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
        auth_routes._complete_successful_login(auth, next_url=auth_routes._plan_return_url(plan), confirm_plan=plan)
        if expired:
            pending = session[auth_routes.MFA_PENDING_SESSION_KEY]
            pending['expires_at'] = datetime.now(UTC).timestamp() - 1
            session[auth_routes.MFA_PENDING_SESSION_KEY] = pending
        response = auth_routes.mfa_challenge()
        assert expected in response.location
        if expected == 'auth/login':
            assert 'review_kind=access' in response.location and ref in response.location
        assert session['_user_id'] == '7:7' and session['auth_session_ref'] == 'fixture-session'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_runtime_confirmation_is_same_account_and_fixed_modal(app, monkeypatch, local_plan_actor):
    from flask import session
    from werkzeug.exceptions import Forbidden

    from app.infrastructure_automation import remote_activation_request

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: (
        key
        in (
            'integrations.manage',
            'inventory.view',
            'jobs.execute',
            'secrets_pki.view',
            'secrets_pki.use_automation_credential',
        )
    )
    monkeypatch.setattr(remote_activation_request, 'review_enabled', lambda: True)
    monkeypatch.setattr(
        remote_activation_request,
        'runtime_confirmation_ref',
        lambda cid, actor: ref if cid == 12 and actor.id == 7 else None,
        raising=False,
    )
    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    url = '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=runtime'
    response = client.get(url + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Runtime Preparation Review' in response.data
    assert b'Confirm without signing out or recording a review.' in response.data
    assert b'runtime_review=1' in response.data and b'runtime_review_ref=' + ref.encode() in response.data
    assert b'example.invalid' not in response.data
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'
    assert client.get(url + '&review_kind=runtime').status_code == 400
    assert client.get(url + '&confirm_issuer=12').status_code == 400
    changed = client.get(url.replace(ref, 'd' * 64))
    assert changed.status_code == 303
    assert 'runtime_review=1' in changed.location and 'runtime_review_ref=' not in changed.location
    with app.test_request_context(url):
        session['_user_id'] = '7:8'
        with pytest.raises(Forbidden):
            auth_routes.login()
    local_plan_actor.has_permission = lambda key: key != 'secrets_pki.use_automation_credential'
    with app.test_request_context(url):
        session['_user_id'] = '7:7'
        with pytest.raises(Forbidden):
            auth_routes.login()


@pytest.mark.parametrize('expired,changed', [(True, False), (True, True), (False, True)])
def test_runtime_confirmation_mfa_expiry_and_changed_queue_preserves_session(
    app, monkeypatch, local_plan_actor, expired, changed
):
    from datetime import UTC, datetime

    from flask import session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import remote_activation_request

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(remote_activation_request, 'review_enabled', lambda: True)
    monkeypatch.setattr(
        remote_activation_request, 'runtime_confirmation_ref', lambda *_: 'd' * 64 if changed else ref, raising=False
    )
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'runtime_preparation_review'}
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
        auth_routes._complete_successful_login(auth, next_url=auth_routes._plan_return_url(plan), confirm_plan=plan)
        if expired:
            pending = session[auth_routes.MFA_PENDING_SESSION_KEY]
            pending['expires_at'] = datetime.now(UTC).timestamp() - 1
            session[auth_routes.MFA_PENDING_SESSION_KEY] = pending
        response = auth_routes.mfa_challenge()
        if changed:
            assert 'runtime_review=1' in response.location and 'runtime_review_ref=' not in response.location
        else:
            assert 'review_kind=runtime' in response.location and ref in response.location
        assert session['_user_id'] == '7:7' and session['auth_session_ref'] == 'fixture-session'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_runtime_confirmation_password_and_mfa_only_return_to_exact_modal(app, monkeypatch, local_plan_actor):
    from flask import redirect, session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import remote_activation_request

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(remote_activation_request, 'review_enabled', lambda: True)
    monkeypatch.setattr(remote_activation_request, 'runtime_confirmation_ref', lambda *_: ref)
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'runtime_preparation_review'}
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
    with app.test_request_context(
        '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=runtime',
        method='POST',
        data={'username': 'fixture', 'password': 'fixture', 'next': '/unrelated'},
    ):
        session['_user_id'] = '7:7'
        result = auth_routes.login()
        assert result.location == auth_routes._plan_return_url(plan)
        complete.assert_called_once_with(auth, remember_requested=False, next_url=result.location, confirm_plan=plan)
    monkeypatch.setattr(auth_routes, 'load_pending_mfa_user', lambda _: local_plan_actor)
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock(return_value=SimpleNamespace())
    establish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    monkeypatch.setattr(auth_routes, '_establish_pending_mfa_session', establish)
    from datetime import UTC, datetime

    with app.test_request_context('/auth/mfa', method='POST', data={'verification_code': '123456'}):
        session['_user_id'] = '7:7'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = {
            'user_id': 7,
            'version': 7,
            'source': 'database',
            'attempts': 0,
            'remember': False,
            'expires_at': datetime.now(UTC).timestamp() + 90,
            'confirm_plan': plan,
            'next_url': auth_routes._plan_return_url(plan),
        }
        result = auth_routes.mfa_challenge()
        assert result.location == auth_routes._plan_return_url(plan)
        finish.assert_called_once()
        establish.assert_called_once()


def test_reference_confirmation_binds_exact_host_without_jobs_permission(app, monkeypatch, local_plan_actor):
    from app.infrastructure_automation import host_access_binding

    ref = 'e' * 64
    host = '00000000-0000-4000-8000-000000000001'
    local_plan_actor.has_permission = lambda key: key in ('integrations.manage', 'inventory.view', 'secrets_pki.view')
    monkeypatch.setattr(
        host_access_binding,
        'reference_confirmation_ref',
        lambda cid, hid, actor: ref if (cid, hid, actor.id) == (12, host, 7) else None,
        raising=False,
    )
    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    url = f'/auth/login?confirm_plan=12&plan_ref={ref}&review_kind=reference&review_host={host}'
    response = client.get(url + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Host Access Reference' in response.data
    assert b'access_reference_host=' + host.encode() in response.data
    assert b'access_reference_ref=' + ref.encode() in response.data
    assert b'example.invalid' not in response.data
    for invalid in (
        url + '&review_host=' + host,
        url.replace('&review_host=' + host, ''),
        url.replace('reference&', 'runtime&'),
        url.replace(host, 'invalid'),
        url + '&confirm_issuer=12',
    ):
        assert client.get(invalid).status_code == 400
    changed = client.get(url.replace(ref, 'd' * 64))
    assert changed.status_code == 303
    assert 'access_reference_host=' + host in changed.location
    assert 'access_reference_ref=' not in changed.location
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'


@pytest.mark.parametrize('expired,changed', [(True, False), (True, True), (False, True)])
def test_reference_confirmation_mfa_expiry_and_changed_queue_preserves_session(
    app, monkeypatch, local_plan_actor, expired, changed
):
    from datetime import UTC, datetime

    from flask import session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import host_access_binding

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(
        host_access_binding, 'reference_confirmation_ref', lambda *_: 'd' * 64 if changed else ref, raising=False
    )
    host = '00000000-0000-4000-8000-000000000001'
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'host_access_reference_review', 'host_id': host}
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
        auth_routes._complete_successful_login(auth, next_url=auth_routes._plan_return_url(plan), confirm_plan=plan)
        if expired:
            pending = session[auth_routes.MFA_PENDING_SESSION_KEY]
            pending['expires_at'] = datetime.now(UTC).timestamp() - 1
            session[auth_routes.MFA_PENDING_SESSION_KEY] = pending
        response = auth_routes.mfa_challenge()
        if changed:
            assert (
                'access_reference_host=' + host in response.location
                and 'access_reference_ref=' not in response.location
            )
        else:
            assert (
                'review_kind=reference' in response.location
                and ref in response.location
                and 'review_host=' + host in response.location
            )
        assert session['_user_id'] == '7:7' and session['auth_session_ref'] == 'fixture-session'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_reference_confirmation_password_and_mfa_only_return_to_exact_modal(app, monkeypatch, local_plan_actor):
    from flask import redirect, session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import host_access_binding

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: key in ('integrations.manage', 'inventory.view', 'secrets_pki.view')
    monkeypatch.setattr(host_access_binding, 'reference_confirmation_ref', lambda *_: ref)
    host = '00000000-0000-4000-8000-000000000001'
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'host_access_reference_review', 'host_id': host}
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
    with app.test_request_context(
        '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=reference&review_host=' + host,
        method='POST',
        data={'username': 'fixture', 'password': 'fixture', 'next': '/unrelated'},
    ):
        session['_user_id'] = '7:7'
        result = auth_routes.login()
        assert result.location == auth_routes._plan_return_url(plan)
        complete.assert_called_once_with(auth, remember_requested=False, next_url=result.location, confirm_plan=plan)
    monkeypatch.setattr(auth_routes, 'load_pending_mfa_user', lambda _: local_plan_actor)
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock(return_value=SimpleNamespace())
    establish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    monkeypatch.setattr(auth_routes, '_establish_pending_mfa_session', establish)
    from datetime import UTC, datetime

    with app.test_request_context('/auth/mfa', method='POST', data={'verification_code': '123456'}):
        session['_user_id'] = '7:7'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = {
            'user_id': 7,
            'version': 7,
            'source': 'database',
            'attempts': 0,
            'remember': False,
            'expires_at': datetime.now(UTC).timestamp() + 90,
            'confirm_plan': plan,
            'next_url': auth_routes._plan_return_url(plan),
        }
        result = auth_routes.mfa_challenge()
        assert result.location == auth_routes._plan_return_url(plan)
        finish.assert_called_once()
        establish.assert_called_once()


@pytest.mark.parametrize('expired,changed', [(True, False), (True, True), (False, True)])
def test_combined_confirmation_mfa_expiry_and_changed_queue_preserves_session(
    app, monkeypatch, local_plan_actor, expired, changed
):
    from datetime import UTC, datetime

    from flask import session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import remote_combined_technical_review_ui, remote_job_review

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    monkeypatch.setattr(
        remote_combined_technical_review_ui,
        'combined_confirmation_ref',
        lambda *_: 'd' * 64 if changed else ref,
        raising=False,
    )
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'combined_technical_review'}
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
        auth_routes._complete_successful_login(auth, next_url=auth_routes._plan_return_url(plan), confirm_plan=plan)
        if expired:
            pending = session[auth_routes.MFA_PENDING_SESSION_KEY]
            pending['expires_at'] = datetime.now(UTC).timestamp() - 1
            session[auth_routes.MFA_PENDING_SESSION_KEY] = pending
        response = auth_routes.mfa_challenge()
        if changed:
            assert 'technical_review=1' in response.location and 'review_ref=' not in response.location
        else:
            assert 'review_kind=combined' in response.location and ref in response.location
        assert session['_user_id'] == '7:7' and session['auth_session_ref'] == 'fixture-session'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_combined_confirmation_password_and_mfa_only_return_to_exact_modal(app, monkeypatch, local_plan_actor):
    from flask import redirect, session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import remote_combined_technical_review_ui, remote_job_review

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    monkeypatch.setattr(remote_combined_technical_review_ui, 'combined_confirmation_ref', lambda *_: ref)
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'combined_technical_review'}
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
    with app.test_request_context(
        '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=combined',
        method='POST',
        data={'username': 'fixture', 'password': 'fixture', 'next': '/unrelated'},
    ):
        session['_user_id'] = '7:7'
        result = auth_routes.login()
        assert result.location == auth_routes._plan_return_url(plan)
        complete.assert_called_once_with(auth, remember_requested=False, next_url=result.location, confirm_plan=plan)
    monkeypatch.setattr(auth_routes, 'load_pending_mfa_user', lambda _: local_plan_actor)
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock(return_value=SimpleNamespace())
    establish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    monkeypatch.setattr(auth_routes, '_establish_pending_mfa_session', establish)
    from datetime import UTC, datetime

    with app.test_request_context('/auth/mfa', method='POST', data={'verification_code': '123456'}):
        session['_user_id'] = '7:7'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = {
            'user_id': 7,
            'version': 7,
            'source': 'database',
            'attempts': 0,
            'remember': False,
            'expires_at': datetime.now(UTC).timestamp() + 90,
            'confirm_plan': plan,
            'next_url': auth_routes._plan_return_url(plan),
        }
        result = auth_routes.mfa_challenge()
        assert result.location == auth_routes._plan_return_url(plan)
        finish.assert_called_once()
        establish.assert_called_once()


def test_ssh_import_confirmation_binds_exact_event_and_same_account(app, monkeypatch, local_plan_actor):
    from flask import session
    from werkzeug.exceptions import Forbidden

    from app.infrastructure_automation import ssh_import_review

    local_plan_actor.username = 'super'
    local_plan_actor.is_super_admin = True
    local_plan_actor.has_permission = lambda p: p in ('integrations.manage', 'inventory.view', 'secrets_pki.view')
    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    ref = 'e' * 64
    monkeypatch.setattr(
        ssh_import_review,
        'import_confirmation_ref',
        lambda cid, event, actor: ref if (cid, event, actor.id) == (12, 23, 7) else None,
        raising=False,
    )
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    url = '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=ssh-import&review_import=23'
    response = client.get(url + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'SSH Import Review' in response.data
    assert b'Confirm without signing out or recording a review.' in response.data
    assert b'ssh_import_event=23' in response.data and b'ssh_import_ref=' + ref.encode() in response.data
    assert b'example.invalid' not in response.data
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'
    for suffix in (
        '&review_import=24',
        '&review_kind=combined',
        '&review_host=00000000-0000-0000-0000-000000000001',
        '&confirm_issuer=12',
    ):
        assert client.get(url + suffix).status_code == 400
    assert client.get(url.replace('&review_import=23', '')).status_code == 400
    changed = client.get(url.replace(ref, 'a' * 64))
    assert changed.status_code == 303
    assert 'ssh_import_event=23' in changed.location and 'ssh_import_ref=' not in changed.location
    local_plan_actor.username = 'other'
    with app.test_request_context(url):
        session['_user_id'] = '7:7'
        with pytest.raises(Forbidden):
            auth_routes.login()


@pytest.mark.parametrize('expired,changed', [(True, False), (True, True), (False, True)])
def test_ssh_import_confirmation_mfa_expiry_and_changed_queue_preserves_session(
    app, monkeypatch, local_plan_actor, expired, changed
):
    from datetime import UTC, datetime

    from flask import session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import ssh_import_review

    ref = 'e' * 64
    local_plan_actor.username = 'super'
    local_plan_actor.is_super_admin = True
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(
        ssh_import_review,
        'import_confirmation_ref',
        lambda *_: 'd' * 64 if changed else ref,
        raising=False,
    )
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'ssh_import_review', 'import_id': 23}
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
        auth_routes._complete_successful_login(auth, next_url=auth_routes._plan_return_url(plan), confirm_plan=plan)
        if expired:
            pending = session[auth_routes.MFA_PENDING_SESSION_KEY]
            pending['expires_at'] = datetime.now(UTC).timestamp() - 1
            session[auth_routes.MFA_PENDING_SESSION_KEY] = pending
        response = auth_routes.mfa_challenge()
        if changed:
            assert 'ssh_import_event=23' in response.location and 'ssh_import_ref=' not in response.location
        else:
            assert (
                'review_kind=ssh-import' in response.location
                and 'review_import=23' in response.location
                and ref in response.location
            )
        assert session['_user_id'] == '7:7' and session['auth_session_ref'] == 'fixture-session'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_ssh_import_confirmation_password_and_mfa_only_return_to_exact_modal(app, monkeypatch, local_plan_actor):
    from flask import redirect, session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import ssh_import_review

    ref = 'e' * 64
    local_plan_actor.username = 'super'
    local_plan_actor.is_super_admin = True
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(ssh_import_review, 'import_confirmation_ref', lambda *_: ref)
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'ssh_import_review', 'import_id': 23}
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
    with app.test_request_context(
        '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=ssh-import&review_import=23',
        method='POST',
        data={'username': 'super', 'password': 'fixture', 'next': '/unrelated'},
    ):
        session['_user_id'] = '7:7'
        result = auth_routes.login()
        assert result.location == auth_routes._plan_return_url(plan)
        complete.assert_called_once_with(auth, remember_requested=False, next_url=result.location, confirm_plan=plan)
    monkeypatch.setattr(auth_routes, 'load_pending_mfa_user', lambda _: local_plan_actor)
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock(return_value=SimpleNamespace())
    establish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    monkeypatch.setattr(auth_routes, '_establish_pending_mfa_session', establish)
    from datetime import UTC, datetime

    with app.test_request_context('/auth/mfa', method='POST', data={'verification_code': '123456'}):
        session['_user_id'] = '7:7'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = {
            'user_id': 7,
            'version': 7,
            'source': 'database',
            'attempts': 0,
            'remember': False,
            'expires_at': datetime.now(UTC).timestamp() + 90,
            'confirm_plan': plan,
            'next_url': auth_routes._plan_return_url(plan),
        }
        result = auth_routes.mfa_challenge()
        assert result.location == auth_routes._plan_return_url(plan)
        finish.assert_called_once()
        establish.assert_called_once()


def test_preflight_prerequisite_confirmation_preserves_exact_connection(app, monkeypatch, local_plan_actor):
    from app.infrastructure_automation import preflight_identity, remote_job_review

    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    local_plan_actor.has_permission = lambda p: (
        p
        in (
            'integrations.manage',
            'inventory.view',
            'jobs.execute',
            'secrets_pki.view',
            'secrets_pki.use_automation_credential',
        )
    )
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    ref = 'e' * 64
    monkeypatch.setattr(
        preflight_identity,
        'prerequisite_confirmation_ref',
        lambda cid, actor: ref if (cid, actor.id) == (12, 7) else None,
    )
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    url = '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=prerequisites'
    response = client.get(url + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Preflight Prerequisites' in response.data
    assert b'preflight_ref=' + ref.encode() in response.data
    assert b'#automation-preflight-prerequisites' in response.data and b'example.invalid' not in response.data
    changed = client.get(url.replace(ref, 'a' * 64))
    assert changed.status_code == 303
    assert 'preflight_ref=' not in changed.location and changed.location.endswith('#automation-preflight-prerequisites')


@pytest.mark.parametrize('expired,changed', [(True, False), (True, True), (False, True)])
def test_prerequisite_confirmation_mfa_expiry_and_changed_queue_preserves_session(
    app, monkeypatch, local_plan_actor, expired, changed
):
    from datetime import UTC, datetime

    from flask import session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import preflight_identity, remote_job_review

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    monkeypatch.setattr(
        preflight_identity,
        'prerequisite_confirmation_ref',
        lambda *_: 'd' * 64 if changed else ref,
        raising=False,
    )
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'preflight_prerequisite_review'}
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
        auth_routes._complete_successful_login(auth, next_url=auth_routes._plan_return_url(plan), confirm_plan=plan)
        if expired:
            pending = session[auth_routes.MFA_PENDING_SESSION_KEY]
            pending['expires_at'] = datetime.now(UTC).timestamp() - 1
            session[auth_routes.MFA_PENDING_SESSION_KEY] = pending
        response = auth_routes.mfa_challenge()
        if changed:
            assert (
                response.location.endswith('#automation-preflight-prerequisites')
                and 'preflight_ref=' not in response.location
            )
        else:
            assert 'review_kind=prerequisites' in response.location and ref in response.location
        assert session['_user_id'] == '7:7' and session['auth_session_ref'] == 'fixture-session'
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session
        finish.assert_not_called()


def test_prerequisite_confirmation_password_and_mfa_only_return_to_exact_modal(app, monkeypatch, local_plan_actor):
    from flask import redirect, session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import preflight_identity, remote_job_review

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    monkeypatch.setattr(preflight_identity, 'prerequisite_confirmation_ref', lambda *_: ref)
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'preflight_prerequisite_review'}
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
    with app.test_request_context(
        '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=prerequisites',
        method='POST',
        data={'username': 'fixture', 'password': 'fixture', 'next': '/unrelated'},
    ):
        session['_user_id'] = '7:7'
        result = auth_routes.login()
        assert result.location == auth_routes._plan_return_url(plan)
        complete.assert_called_once_with(auth, remember_requested=False, next_url=result.location, confirm_plan=plan)
    monkeypatch.setattr(auth_routes, 'load_pending_mfa_user', lambda _: local_plan_actor)
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock(return_value=SimpleNamespace())
    establish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    monkeypatch.setattr(auth_routes, '_establish_pending_mfa_session', establish)
    from datetime import UTC, datetime

    with app.test_request_context('/auth/mfa', method='POST', data={'verification_code': '123456'}):
        session['_user_id'] = '7:7'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = {
            'user_id': 7,
            'version': 7,
            'source': 'database',
            'attempts': 0,
            'remember': False,
            'expires_at': datetime.now(UTC).timestamp() + 90,
            'confirm_plan': plan,
            'next_url': auth_routes._plan_return_url(plan),
        }
        result = auth_routes.mfa_challenge()
        assert result.location == auth_routes._plan_return_url(plan)
        finish.assert_called_once()
        establish.assert_called_once()


def test_inventory_confirmation_uses_exact_modal_without_jobs_permission(app, monkeypatch, local_plan_actor):
    from app.infrastructure_automation import inventory_maker_identity as identity

    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    local_plan_actor.has_permission = lambda p: p in ('integrations.manage', 'inventory.view')
    ref = 'd' * 64
    monkeypatch.setattr(identity, 'confirmation_matches', lambda cid, f, actor: (cid, f, actor.id) == (12, ref, 7))
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    url = '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=inventory-request'
    response = client.get(url + '&next=https://example.invalid')
    assert response.status_code == 200
    assert b'Inventory Configuration' in response.data
    assert b'Confirm without signing out or recording a review.' in response.data
    assert b'inventory_confirm_ref=' + ref.encode() in response.data
    assert b'example.invalid' not in response.data
    assert client.get(url + '&review_kind=runtime').status_code == 400
    assert client.get(url + '&review_host=other').status_code == 400
    changed = client.get(url.replace(ref, 'a' * 64))
    assert changed.status_code == 303 and 'inventory_confirm_ref=' + 'a' * 64 in changed.location
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'


@pytest.mark.parametrize('mfa', [False, True])
def test_inventory_confirmation_rotates_real_session_and_carries_only_preview(app, monkeypatch, local_plan_actor, mfa):
    from flask import session

    from app.access.authentication.mfa.policy import MfaGate
    from app.access.authentication.mfa.service import PendingMfaAdmission
    from app.infrastructure_automation import inventory_maker_identity as identity

    actor = local_plan_actor
    actor.is_admin_level = False
    actor.get_id = lambda: f'{actor.id}:{actor.auth_session_version}'
    actor.has_permission = lambda p: p in ('integrations.manage', 'inventory.view')
    _fixture_authenticated_loader(monkeypatch, actor)
    ref = 'd' * 64
    draft = {
        'actor_id': 7,
        'generation': 7,
        'connection_id': 12,
        'pod_cidr': '10.233.64.0/18',
        'service_cidr': '10.233.0.0/18',
        'snapshot': 'b' * 64,
        'ref': ref,
        'expires_at': identity._now() + 120,
    }
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': identity.PURPOSE}
    auth = AuthResult(
        True, 'authenticated', source='database', user=actor, local_credential_proof=SimpleNamespace(generation=7)
    )
    monkeypatch.setattr(identity, 'confirmation_matches', lambda cid, f, actor: (cid, f, actor.id) == (12, ref, 7))
    monkeypatch.setattr(auth_routes, 'read_session_policy', lambda: SimpleNamespace(regular_remember=False))
    monkeypatch.setattr(
        auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE if mfa else MfaGate.ALLOW)
    )

    def primary(*args, **kwargs):
        actor.auth_session_version = 8
        return 8

    def second(*args, **kwargs):
        actor.auth_session_version = 8
        return PendingMfaAdmission(8, 'new-admission', False)

    monkeypatch.setattr(auth_routes, 'record_successful_authentication', primary)
    monkeypatch.setattr(auth_routes, 'load_pending_mfa_user', lambda _: actor)
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', second)
    with app.test_request_context('/auth/mfa', method='POST', data={'verification_code': '123456'}):
        session['_user_id'] = '7:7'
        session['csrf_token'] = 'old-csrf'
        session['old_unrelated_token'] = 'do-not-restore'
        session[identity.DRAFT_KEY] = draft
        response = auth_routes._complete_successful_login(
            auth, next_url=auth_routes._plan_return_url(plan), confirm_plan=plan
        )
        if mfa:
            assert response.location.endswith('/mfa')
            assert session['_user_id'] == '7:7' and session[identity.DRAFT_KEY] == draft
            response = auth_routes.mfa_challenge()
        assert response.location == auth_routes._plan_return_url(plan)
        assert session['_user_id'] == '7:8'
        assert session[identity.DRAFT_KEY] == {**draft, 'generation': 8}
        assert 'old_unrelated_token' not in session and 'csrf_token' not in session
        assert auth_routes.MFA_PENDING_SESSION_KEY not in session


def test_native_setup_confirmation_is_exact_owner_modal_and_preserves_account(app, monkeypatch, local_plan_actor):
    from app.infrastructure_automation import managed_native_setup_review, remote_job_review

    ref = 'b' * 64
    monkeypatch.setattr(
        managed_native_setup_review, 'confirmation_ref', lambda cid, actor: ref if cid == 12 and actor.id == 7 else None
    )
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    local_plan_actor.has_permission = lambda permission: permission in managed_native_setup_review._REQUIRED
    _fixture_authenticated_loader(monkeypatch, local_plan_actor)
    client = app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = '7:7'
    url = '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=native-setup'
    response = client.get(url + '&next=https://example.invalid')
    assert response.status_code == 200
    assert (
        b'Independent Source Setup' in response.data
        and b'Confirm without signing out or recording a review.' in response.data
    )
    assert b'technical_review=1' in response.data and b'example.invalid' not in response.data
    with client.session_transaction() as state:
        assert state['_user_id'] == '7:7'
    changed = client.get(url.replace(ref, 'c' * 64))
    assert (
        changed.status_code == 303
        and 'technical_review=1' in changed.location
        and 'review_ref=' not in changed.location
    )
    assert client.get(url + '&review_kind=combined').status_code == 400
    local_plan_actor.has_permission = lambda key: key != 'secrets_pki.request_credential_issuer'
    from flask import session
    from werkzeug.exceptions import Forbidden

    with app.test_request_context(url):
        session['_user_id'] = '7:7'
        with pytest.raises(Forbidden):
            auth_routes.login()


def test_native_setup_password_and_mfa_never_record_approval(app, monkeypatch, local_plan_actor):
    from datetime import UTC, datetime

    from flask import redirect, session

    from app.access.authentication.mfa.policy import MfaGate
    from app.infrastructure_automation import managed_native_setup_review, remote_job_review

    ref = 'e' * 64
    local_plan_actor.has_permission = lambda key: True
    monkeypatch.setattr(remote_job_review, 'review_enabled', lambda: True)
    monkeypatch.setattr(managed_native_setup_review, 'confirmation_ref', lambda *_: ref)
    approval = Mock(side_effect=AssertionError('password or MFA must not approve'))
    monkeypatch.setattr(managed_native_setup_review, 'approve_owner_review', approval)
    plan = {'connection_id': 12, 'fingerprint': ref, 'purpose': 'native_source_setup_review'}
    auth = AuthResult(
        True,
        'authenticated',
        source='database',
        user=local_plan_actor,
        local_credential_proof=SimpleNamespace(generation=7),
    )
    monkeypatch.setattr(auth_routes, 'authenticate', Mock(return_value=auth))
    complete = Mock(side_effect=lambda *a, **kw: redirect(kw['next_url']))
    monkeypatch.setattr(auth_routes, '_record_result', Mock())
    monkeypatch.setattr(auth_routes, '_complete_successful_login', complete)
    with app.test_request_context(
        '/auth/login?confirm_plan=12&plan_ref=' + ref + '&review_kind=native-setup',
        method='POST',
        data={'username': 'fixture', 'password': 'secret', 'next': '/ignored'},
    ):
        session['_user_id'] = '7:7'
        result = auth_routes.login()
        assert result.location == auth_routes._plan_return_url(plan)
        complete.assert_called_once_with(auth, remember_requested=False, next_url=result.location, confirm_plan=plan)
    monkeypatch.setattr(auth_routes, 'load_pending_mfa_user', lambda _: local_plan_actor)
    monkeypatch.setattr(auth_routes, 'mfa_decision', lambda _: SimpleNamespace(gate=MfaGate.CHALLENGE))
    finish = Mock(return_value=SimpleNamespace())
    establish = Mock()
    monkeypatch.setattr(auth_routes, 'complete_pending_mfa_login', finish)
    monkeypatch.setattr(auth_routes, '_establish_pending_mfa_session', establish)
    with app.test_request_context('/auth/mfa', method='POST', data={'verification_code': '123456'}):
        session['_user_id'] = '7:7'
        session[auth_routes.MFA_PENDING_SESSION_KEY] = dict(
            user_id=7,
            version=7,
            source='database',
            attempts=0,
            remember=False,
            expires_at=datetime.now(UTC).timestamp() + 90,
            confirm_plan=plan,
            next_url=auth_routes._plan_return_url(plan),
        )
        result = auth_routes.mfa_challenge()
        assert result.location == auth_routes._plan_return_url(plan)
        finish.assert_called_once()
        establish.assert_called_once()
    approval.assert_not_called()
