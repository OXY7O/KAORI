"""MFA policy Save has durable toast and truthful committed Activity Audit (#3208)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from flask import Blueprint, Flask, session
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from app.access import authentication_security as security_routes
from app.access.authentication_security.presentation import security_policy_summary, security_tab_badges
from app.platform_operations.notifications.event_catalog import build_event_context
from app.platform_operations.notifications.feedback import pop_operational_feedback


class PolicyStore:
    def __init__(self, *, mode: str = 'disabled', fail_commit: bool = False) -> None:
        self.policy = SimpleNamespace(mfa_mode=mode)
        self.original_mode = mode
        self.fail_commit = fail_commit
        self.executions: list[object] = []
        self.staged: list[object] = []
        self.committed: list[object] = []
        self.commits = 0
        self.rollbacks = 0

    def get(self, model: object, identifier: int, *, with_for_update: bool = False) -> object:
        assert model is security_routes.AuthenticationSecurityPolicy
        assert identifier == 1 and with_for_update
        return self.policy

    def execute(self, statement: object) -> None:
        self.executions.append(statement)

    def add(self, item: object) -> None:
        self.staged.append(item)

    def commit(self) -> None:
        if self.fail_commit:
            raise SQLAlchemyError('simulated persistence outage')
        self.commits += 1
        self.committed.extend(self.staged)
        self.staged.clear()

    def rollback(self) -> None:
        self.rollbacks += 1
        self.policy.mfa_mode = self.original_mode
        self.staged.clear()


def _app() -> Flask:
    app = Flask(__name__)
    app.config['SECRET_KEY'] = 'mfa-policy-feedback-only-test'
    access = Blueprint('access', __name__, url_prefix='/access')
    access.register_blueprint(security_routes.bp, url_prefix='/authentication-security')
    app.register_blueprint(access)
    auth = Blueprint('auth', __name__, url_prefix='/auth')

    @auth.get('/login')
    def login() -> str:
        return 'Sign in'

    app.register_blueprint(auth)
    return app


def _install_stubs(monkeypatch: pytest.MonkeyPatch, store: PolicyStore) -> list[dict[str, object]]:
    actor = SimpleNamespace(id=27)
    evidence: list[dict[str, object]] = []

    def stage(_actor: object, **kwargs: object) -> dict[str, object]:
        assert _actor is actor
        evidence.append(kwargs)
        return kwargs

    monkeypatch.setattr(security_routes, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(security_routes, 'current_user', SimpleNamespace(_get_current_object=lambda: actor))
    monkeypatch.setattr(security_routes, 'validate_csrf', lambda _value: None)
    monkeypatch.setattr(security_routes, 'stage_authentication_security_event', stage)

    def logout() -> None:
        session.pop('_user_id', None)
        session['_remember'] = 'clear'

    monkeypatch.setattr(security_routes, 'logout_user', logout)
    return evidence


def _submit(app: Flask, mode: str):
    return app.test_request_context(
        '/access/authentication-security/mfa/policy',
        method='POST',
        data={'csrf_token': 'test', 'mfa_mode': mode, 'acknowledge_policy_impact': 'yes'},
    )


def test_changed_policy_audit_commits_before_session_clear_and_toast_survives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PolicyStore()
    audit = _install_stubs(monkeypatch, store)
    with _submit(_app(), 'optional'):
        session['_user_id'] = '27:1'
        session['auth_session_ref'] = 'no-leak-session-reference'
        response = security_routes.save_mfa_policy.__wrapped__()

        assert response.status_code == 302
        assert response.location.endswith('/auth/login')
        assert '_user_id' not in session
        assert 'auth_session_ref' not in session
        assert session['_remember'] == 'clear'
        result = pop_operational_feedback()
        assert result is not None
        assert result['status'] == 'success'
        assert result['activity_audit_saved'] is True  # Already committed in the policy transaction.
        assert result['title'] == 'MFA policy updated'
        assert 'sign in again' in result['message']
        assert 'no-leak-session-reference' not in str(result)

    assert store.policy.mfa_mode == 'optional'
    assert store.commits == 1
    assert len(store.executions) == 1
    assert len(store.committed) == 1
    assert audit == [
        {
            'action': 'mfa_policy_changed',
            'authenticated': True,
            'success': True,
            'transition': security_routes.SecurityPolicyTransition(previous_mode='disabled', next_mode='optional'),
        }
    ]


def test_unchanged_policy_is_audited_without_fake_transition_or_logout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PolicyStore()
    audit = _install_stubs(monkeypatch, store)
    with _submit(_app(), 'disabled'):
        session['_user_id'] = '27:1'
        response = security_routes.save_mfa_policy.__wrapped__()
        assert response.status_code == 302
        assert 'tab=mfa' in response.location
        assert session['_user_id'] == '27:1'
        result = pop_operational_feedback()
        assert result is not None
        assert result['status'] == 'info'
        assert result['title'] == 'MFA policy unchanged'
        assert result['activity_audit_saved'] is True
        assert 'no sessions were revoked' in result['message']

    assert store.commits == 1 and not store.executions
    assert len(store.committed) == 1
    assert audit[0]['action'] == 'mfa_policy_unchanged'
    assert audit[0]['transition'] == security_routes.SecurityPolicyTransition(
        previous_mode='disabled', next_mode='disabled'
    )


def test_failed_commit_rolls_back_and_never_emits_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PolicyStore(fail_commit=True)
    _install_stubs(monkeypatch, store)
    with _submit(_app(), 'optional'):
        session['_user_id'] = '27:1'
        with pytest.raises(HTTPException) as error:
            security_routes.save_mfa_policy.__wrapped__()
        assert error.value.code == 503
        assert session['_user_id'] == '27:1'
        result = pop_operational_feedback()
        assert result is not None
        assert result['status'] == 'error'
        assert result['title'] == 'MFA Policy Not Saved'
        assert result['activity_audit_saved'] is False

    assert store.policy.mfa_mode == 'disabled'
    assert store.rollbacks == 1 and store.commits == 0
    assert not store.committed


@pytest.mark.parametrize(
    ('access_action', 'target_name', 'action_label'),
    [
        ('mfa_policy_changed', 'MFA Policy', 'MFA Policy Changed'),
        ('mfa_policy_unchanged', 'MFA Policy', 'MFA Policy Unchanged'),
        ('mfa_enrollment_confirmed', 'MFA Factor', 'MFA Enrollment Confirmed'),
        ('bot_policy_changed', 'Bot Protection', 'Bot Policy Changed'),
    ],
)
def test_security_control_events_are_not_mislabeled_as_login(
    access_action: str, target_name: str, action_label: str
) -> None:
    context = build_event_context(
        'authentication',
        {'access_action': access_action, 'result': 'success'},
        action_label,
    )
    assert context['module_label'] == 'Access'
    assert context['target_type'] == 'Security Control'
    assert context['target_name'] == target_name
    assert context['source_label'] == 'Authentication security'
    assert next(value['value'] for value in context['context_items'] if value['label'] == 'Action') == action_label


def test_normal_login_audit_still_describes_a_user_session() -> None:
    context = build_event_context(
        'authentication',
        {'access_action': 'login', 'result': 'success', 'username': 'local-test'},
        'User Signed In',
    )
    assert context['target_type'] == 'User Session'
    assert context['target_name'] == 'local-test'
    assert context['source_label'] == 'Authentication provider'
    assert next(value['value'] for value in context['context_items'] if value['label'] == 'Action') == 'Sign in'


def test_committed_mfa_event_keeps_actor_policy_delta_and_session_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.access.authentication.mfa import audit as mfa_audit

    actor = SimpleNamespace(id=27)
    snapshot = SimpleNamespace(
        key='user:27',
        label='KAORI Test Admin',
        as_json=lambda: {'schema': 'activity_actor.v1', 'key': 'user:27'},
    )
    monkeypatch.setattr(mfa_audit, 'actor_snapshot_for_user', lambda _actor: snapshot)
    with _submit(_app(), 'optional'):
        session['auth_session_ref'] = 'opaque-correlation-only'
        event = mfa_audit.stage_authentication_security_event(
            actor,
            action='mfa_policy_changed',
            authenticated=True,
            success=True,
            transition=mfa_audit.SecurityPolicyTransition(previous_mode='disabled', next_mode='optional'),
        )
        assert event.title == 'MFA Policy Changed'
        assert event.event_type == 'authentication'
        assert event.category_key == 'access'
        assert event.actor_key == 'user:27'
        assert event.metadata_json['access_action'] == 'mfa_policy_changed'
        assert event.metadata_json['previous_policy_mode'] == 'disabled'
        assert event.metadata_json['new_policy_mode'] == 'optional'
        assert event.metadata_json['session_reference'] == 'opaque-correlation-only'
        assert 'verification_code' not in event.metadata_json
        assert 'totp_secret' not in event.metadata_json
        assert 'recovery_code' not in event.metadata_json


@pytest.mark.parametrize(
    ('mfa', 'bot', 'lockout', 'expected'),
    [
        ('disabled', 'disabled', 'disabled', ('Disabled', 'Disabled', 'Disabled')),
        ('optional', 'always', 'monitor_only', ('Optional', 'Always', 'Monitor Only')),
        ('required_privileged', 'always', 'enforced', ('Required · Privileged', 'Always', 'Enforced')),
        ('required_all', 'disabled', 'enforced', ('Required · All Users', 'Disabled', 'Enforced')),
        ('unknown', 'unknown', 'unknown', ('Unknown', 'Unknown', 'Unknown')),
    ],
)
def test_security_tab_badges_preserve_distinct_committed_policy_modes(
    mfa: str, bot: str, lockout: str, expected: tuple[str, str, str]
) -> None:
    badges = security_tab_badges(mfa, bot, lockout)
    assert (badges['mfa'], badges['bot'], badges['login-protection']) == expected
    assert 'overview' not in badges
    assert 'sessions' not in badges


@pytest.mark.parametrize(
    ('mfa', 'bot', 'lockout', 'expected'),
    [
        ('disabled', 'disabled', 'disabled', ('Optional Controls Disabled', 'unknown')),
        ('optional', 'disabled', 'disabled', ('Controls Enabled', 'info')),
        ('required_privileged', 'disabled', 'disabled', ('Controls Enabled', 'info')),
        ('required_all', 'always', 'enforced', ('Controls Enabled', 'info')),
        ('disabled', 'disabled', 'monitor_only', ('Monitoring Only', 'info')),
        ('disabled', 'disabled', 'enforced', ('Controls Enabled', 'info')),
        ('unknown', 'always', 'enforced', ('Unknown Policy', 'unknown')),
        ('optional', 'unknown', 'monitor_only', ('Unknown Policy', 'unknown')),
        ('optional', 'disabled', 'unknown', ('Unknown Policy', 'unknown')),
    ],
)
def test_security_overview_summary_shares_committed_badges_without_inventing_health(
    mfa: str, bot: str, lockout: str, expected: tuple[str, str]
) -> None:
    summary = security_policy_summary(mfa, bot, lockout)
    badges = security_tab_badges(mfa, bot, lockout)
    assert (summary['posture_label'], summary['posture_tone']) == expected
    assert summary['mfa'] == badges['mfa']
    assert summary['bot'] == badges['bot']
    assert summary['login_protection'] == badges['login-protection']
    assert set(summary) == {'mfa', 'bot', 'login_protection', 'posture_label', 'posture_tone'}
