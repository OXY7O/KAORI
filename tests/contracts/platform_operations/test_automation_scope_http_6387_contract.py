"""Exercise the registered GET endpoint and real selector queries on a disposable database."""

from html import unescape
from re import findall
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from flask_login import UserMixin
from jinja2 import ChoiceLoader, DictLoader

from app import create_app
from app.config.testing import TestingConfig
from app.extensions.db import db
from app.infrastructure_automation import workspace
from app.models.integration import IntegrationInstance

BASE = '/platform-operations/infrastructure-automation/'
HX = {'HX-Request': 'true', 'HX-Target': 'infrastructure-automation-results'}


class _Operator(UserMixin):
    id = 73
    can_manage = True

    def has_permission(self, code):
        return self.can_manage and code == 'integrations.manage'


@pytest.fixture
def scope_http(monkeypatch):
    monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_DATABASE_URI', 'sqlite://')
    if hasattr(TestingConfig, 'SQLALCHEMY_ENGINE_OPTIONS'):
        monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_ENGINE_OPTIONS', {})
    app = create_app('testing')
    # Keep actual route, workspace and partial rendering. Do not load unrelated dashboard chrome.
    app.jinja_env.loader = ChoiceLoader(
        [DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}), app.jinja_env.loader]
    )
    user = _Operator()
    monkeypatch.setattr(app.login_manager, '_user_callback', lambda _identifier: user)
    monkeypatch.setattr(app.login_manager, 'session_protection', None)
    with app.app_context():
        IntegrationInstance.__table__.create(db.engine)
        for idx in range(1, 13):
            db.session.add(
                IntegrationInstance(
                    id=idx,
                    integration_type='configuration_automation',
                    provider_key='ansible',
                    adapter_key='ansible',
                    name=f'Lab {idx:02d}',
                    environment='staging' if idx <= 11 else 'development',
                )
            )
        db.session.add(
            IntegrationInstance(
                id=99,
                integration_type='configuration_automation',
                provider_key='other',
                adapter_key='other',
                name='Foreign Lab',
                environment='staging',
            )
        )
        db.session.commit()
    evidence = Mock(
        return_value=SimpleNamespace(state='not_ready', presentation=lambda: {'state': 'not_ready', 'gates': []})
    )
    monkeypatch.setattr(workspace, 'committed_kubespray_preflight', evidence)
    monkeypatch.setattr(
        workspace,
        'committed_kubespray_plan_currentness',
        lambda *_args, **_kwargs: SimpleNamespace(presentation=lambda: {'state': 'not_generated'}),
    )
    with app.test_client() as client:
        with client.session_transaction() as session:
            session['_user_id'] = str(user.id)
            session['_fresh'] = True
        yield client, user, evidence


def _find_link(body, expected):
    return next(
        url
        for candidate in findall(r'href="([^"]+)"', body)
        if parse_qs(urlsplit(url := unescape(candidate)).query) == expected
    )


@pytest.mark.parametrize(
    ('tab', 'active'), [('inventory', 'inventory'), ('plans', 'lifecycle'), ('runs-evidence', 'executions')]
)
def test_selector_http_filters_paginates_and_switches_same_tab(scope_http, tab, active):
    client, _, evidence = scope_http
    response = client.get(
        BASE,
        query_string=dict(
            tab=tab, choose_scope=1, connection_id=12, environment='staging', q='Lab', page=2, per_page=5
        ),
        headers=HX,
    )
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert f'data-kaori-automation-tab="{active}"' in body
    assert 'Lab 12' in body  # current, out of filter
    assert 'Lab 06' in body and 'Lab 10' in body
    assert 'Lab 01' not in body and 'Lab 11' not in body and 'Foreign Lab' not in body
    evidence.assert_not_called()
    select = _find_link(body, {'tab': [tab], 'connection_id': ['6']})
    cancel = _find_link(body, {'tab': [tab], 'connection_id': ['12']})
    assert select != cancel
    next_page = _find_link(
        body,
        {
            'tab': [tab],
            'connection_id': ['12'],
            'choose_scope': ['1'],
            'environment': ['staging'],
            'q': ['Lab'],
            'page': ['3'],
            'per_page': ['5'],
        },
    )
    last_page = client.get(next_page, headers=HX)
    assert last_page.status_code == 200
    assert 'Lab 11' in last_page.get_data(as_text=True)
    assert 'Lab 06' not in last_page.get_data(as_text=True)
    evidence.assert_not_called()
    selected = client.get(select)  # Plain GET fallback from the rendered selector.
    assert selected.status_code == 200
    chosen = selected.get_data(as_text=True)
    assert 'data-kaori-infrastructure-automation-detail' in chosen
    assert 'Run Kubespray' not in chosen
    evidence.assert_called_once()
    assert evidence.call_args.args[0].id == 6


def test_selector_http_rejects_foreign_scope_and_permission(scope_http):
    client, user, evidence = scope_http
    response = client.get(BASE, query_string={'tab': 'plans', 'choose_scope': 1, 'connection_id': 99}, headers=HX)
    assert response.status_code == 404
    user.can_manage = False
    response = client.get(BASE, query_string={'tab': 'plans', 'choose_scope': 1}, headers=HX)
    assert response.status_code == 403
    assert 'Lab 01' not in response.get_data(as_text=True)
    evidence.assert_not_called()


def test_single_filtered_match_does_not_become_selected_scope(scope_http):
    client, _, evidence = scope_http
    response = client.get(BASE, query_string={'tab': 'plans', 'environment': 'development', 'q': 'Lab 12'}, headers=HX)
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'Lab 12' in body
    assert 'data-kaori-automation-current-selection' not in body
    assert 'data-kaori-infrastructure-automation-detail' not in body
    evidence.assert_not_called()


@pytest.mark.parametrize('allowed', (True, False))
def test_lifecycle_can_submit_review_plan_in_place_only_when_qualified(scope_http, monkeypatch, allowed):
    client, user, evidence = scope_http
    user.has_permission = lambda key: key == 'integrations.manage' or (allowed and key == 'jobs.execute')
    with client.application.app_context():
        connection = db.session.get(IntegrationInstance, 12)
        connection.enabled = True
        connection.lifecycle_status = 'active'
        db.session.commit()
    evidence.return_value = SimpleNamespace(
        state='ready_for_review', presentation=lambda: {'state': 'ready_for_review', 'gates': []}
    )
    monkeypatch.setattr(
        workspace,
        'assess_kubespray_execution_compatibility',
        lambda *_: SimpleNamespace(
            operations=(SimpleNamespace(operation='plan_review', state='qualified_for_review'),),
        ),
        raising=False,
    )
    body = client.get(BASE, query_string={'tab': 'plans', 'connection_id': 12}).get_data(as_text=True)
    assert ('data-kaori-lifecycle-plan-form' in body) is allowed
    assert ('/integrations/ansible/connections/12/plan-review' in body) is allowed
    assert 'Run Kubespray' not in body


def test_lifecycle_plan_post_reuses_canonical_dispatch_and_preserves_scope(scope_http, monkeypatch):
    from app.integrations import routes as integrations

    client, user, _ = scope_http
    user.has_permission = lambda key: key in {'integrations.manage', 'jobs.execute'}
    dispatch = Mock(return_value=(object(), True))
    validate = Mock()
    monkeypatch.setattr(integrations, 'dispatch_kubespray_plan_review', dispatch)
    monkeypatch.setattr(integrations, 'record_operational_activity', Mock())
    monkeypatch.setattr(integrations, 'validate_csrf', validate)
    response = client.post(
        '/integrations/ansible/connections/12/plan-review',
        data={
            'return_to': 'kubernetes_lifecycle',
            'csrf_token': 'fixture-csrf',
            'connection_id': '99',
            'user_id': '999',
        },
    )
    assert response.status_code == 302
    assert urlsplit(response.headers['Location']).path == BASE
    assert parse_qs(urlsplit(response.headers['Location']).query) == {'tab': ['plans'], 'connection_id': ['12']}
    validate.assert_called_once_with('fixture-csrf')
    dispatch.assert_called_once()
    assert dispatch.call_args.args[0].id == 12
    assert dispatch.call_args.kwargs == {'user_id': user.id}


def test_lifecycle_acknowledgement_is_a_separate_scoped_post(scope_http, monkeypatch):
    from app.infrastructure_automation import plan_routes as routes

    client, user, _ = scope_http
    user.is_super_admin = True
    user.auth_source = 'database'
    user.has_permission = lambda key: key in {'integrations.manage', 'inventory.view', 'jobs.execute'}
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'login_fresh', lambda: True, raising=False)
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *_a, **_k: True, raising=False)
    csrf = Mock()
    monkeypatch.setattr(routes, 'validate_csrf', csrf, raising=False)
    acknowledge = Mock()
    monkeypatch.setattr(routes, 'acknowledge_kubespray_plan', acknowledge, raising=False)
    monkeypatch.setattr(routes, 'queue_transient_feedback', Mock(), raising=False)
    monkeypatch.setattr(
        routes,
        '_review_window_for_plan',
        lambda cid, fingerprint, minutes: (cid, fingerprint, minutes),
        raising=False,
    )
    result = client.post(
        BASE + '12/plan-acknowledgement',
        data={
            'csrf_token': 'fixture-csrf',
            'plan_fingerprint': 'a' * 64,
            'window_minutes': '10',
            'connection_id': '99',
            'checker_id': '999',
        },
    )
    assert result.status_code == 302
    assert parse_qs(urlsplit(result.headers['Location']).query) == {'tab': ['plans'], 'connection_id': ['12']}
    csrf.assert_called_once_with('fixture-csrf')
    acknowledge.assert_called_once_with(
        connection_id=12,
        plan_fingerprint='a' * 64,
        checker_id=user.id,
        window=(12, 'a' * 64, 10),
    )


@pytest.mark.parametrize(
    'failure,status',
    [('disabled', 404), ('stale', 403), ('csrf', 400), ('apply', 400), ('not_super', 403), ('external_super', 403)],
)
def test_lifecycle_plan_post_never_acks_when_request_not_qualified(scope_http, monkeypatch, failure, status):
    from wtforms.validators import ValidationError

    from app.infrastructure_automation import plan_routes as routes

    client, user, _ = scope_http
    user.is_super_admin = failure != 'not_super'
    user.auth_source = 'ldap' if failure == 'external_super' else 'database'
    user.has_permission = lambda key: key in {'integrations.manage', 'inventory.view', 'jobs.execute'}
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: failure != 'disabled')
    monkeypatch.setattr(routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *_a, **_k: failure != 'stale')

    def validate(_token):
        if failure == 'csrf':
            raise ValidationError('fixture')

    monkeypatch.setattr(routes, 'validate_csrf', validate)
    acknowledge = Mock(side_effect=AssertionError('Unqualified request reached the Plan writer'))
    monkeypatch.setattr(routes, 'acknowledge_kubespray_plan', acknowledge)
    result = client.post(
        BASE + '12/plan-acknowledgement',
        data={
            'csrf_token': 'fixture-csrf',
            'plan_fingerprint': 'a' * 64,
            'window_minutes': '10',
            'operation': 'apply' if failure == 'apply' else 'acknowledge',
        },
    )
    assert result.status_code == status
    acknowledge.assert_not_called()


def test_preflight_progress_counts_only_remote_drafts(monkeypatch):
    from app.infrastructure_automation import plan_routes as routes

    connection = object()
    session = Mock()
    session.get.return_value = connection
    monkeypatch.setattr(routes, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(routes, 'begin_security_review_transaction', Mock())
    monkeypatch.setattr(routes, 'lock_explicit_permissions', lambda *_: True)
    monkeypatch.setattr(routes, 'diagnose_remote_preflight_target', lambda **_: ('access_review_unqualified', None))
    rows = [
        {'local_grant': 'Active Record', 'remote_grant': 'Draft Recorded', 'trust': 'Active Record'},
        {'local_grant': 'Active Record', 'remote_grant': 'Active Record', 'trust': 'Active Record'},
        {'local_grant': 'Draft Recorded', 'remote_grant': 'No Current Record', 'trust': 'No Record'},
    ]
    monkeypatch.setattr(
        routes, 'committed_pilot_access_progress', lambda *_a, **_k: {'reference_count': 3, 'rows': rows}
    )

    assert routes._check_preflight_from_ui(7, 12, source_only=True) == (
        'access_review_unqualified',
        (3, 2, 1, 2),
    )
    session.rollback.assert_called_once()


@pytest.mark.parametrize(
    'source_only,action,should_dispatch', [(True, 'check', False), (True, 'review', False), (False, 'review', True)]
)
def test_lifecycle_preflight_checks_or_queues_review_without_host_inputs(
    scope_http, monkeypatch, source_only, action, should_dispatch
):
    from app.infrastructure_automation import plan_routes as routes

    client, user, _ = scope_http
    user.has_permission = lambda key: (
        key
        in {
            'integrations.manage',
            'inventory.view',
            'jobs.execute',
            'secrets_pki.view',
            'secrets_pki.use_automation_credential',
        }
    )
    monkeypatch.setattr(routes, 'review_enabled', lambda: True, raising=False)
    monkeypatch.setattr(routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *_a, **_k: True)
    monkeypatch.setattr(routes, 'validate_csrf', Mock())
    monkeypatch.setattr(routes, '_require_preflight_actor', lambda *_: source_only, raising=False)
    diagnostic = Mock(return_value=('access_review_unqualified', (3, 0, 1, 2)))
    monkeypatch.setattr(routes, '_check_preflight_from_ui', diagnostic, raising=False)
    dispatch = Mock(return_value=(object(), True))
    monkeypatch.setattr(routes, 'dispatch_remote_preflight_review', dispatch, raising=False)
    feedback = Mock()
    monkeypatch.setattr(routes, 'queue_transient_feedback', feedback)
    response = client.post(
        BASE + '12/preflight-review',
        data={
            'csrf_token': 'fixture',
            'action': action,
            'connection_id': '99',
            'actor_id': '930',
            'inventory': 'untrusted',
        },
    )
    assert response.status_code == 302
    location = urlsplit(response.headers['Location'])
    assert parse_qs(location.query) == {'tab': ['plans'], 'connection_id': ['12']}
    assert location.fragment == ('automation-host-access-heading' if action == 'check' else '')
    if should_dispatch:
        dispatch.assert_called_once_with(actor_id=user.id, connection_id=12)
        diagnostic.assert_not_called()
    else:
        dispatch.assert_not_called()
        if action == 'check':
            diagnostic.assert_called_once_with(user.id, 12, source_only=True)
            message = feedback.call_args.kwargs['message']
            assert 'Host references: 3/3' in message
            assert 'active local grants: 0/3' in message
            assert 'remote draft records: 1/3' in message
            assert 'remote draft or active' not in message
            assert 'active SSH trust records: 2/3' in message
            assert 'No host connection was attempted' in message


def test_old_inbox_link_cannot_display_decision_for_newer_plan(scope_http, monkeypatch):
    from app.infrastructure_automation import routes

    client, user, _ = scope_http
    user.has_permission = lambda key: key in ('integrations.manage', 'inventory.view', 'jobs.execute')
    monkeypatch.setattr(workspace, '_committed_host_assets', lambda *_a, **_k: None)
    monkeypatch.setattr(
        workspace,
        'committed_inventory_receipt_review',
        lambda *_: SimpleNamespace(
            presentation=lambda: {},
        ),
    )
    monkeypatch.setattr(workspace, '_cluster_bindings', lambda *_: [])
    monkeypatch.setattr(
        workspace,
        'committed_kubespray_plan_currentness',
        lambda *_a, **_k: SimpleNamespace(
            presentation=lambda: {'state': 'current_for_review', 'plan_fingerprint': 'b' * 64},
        ),
    )
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *_a, **_k: True)
    monkeypatch.setattr(
        routes,
        'plan_acknowledgement_posture',
        lambda **_: {
            'state': 'review_required',
            'can_acknowledge': True,
            'can_revoke': False,
        },
    )
    response = client.get(BASE, query_string={'tab': 'plans', 'connection_id': 12, 'review_plan': 'a' * 64})
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'This Inbox Plan changed or expired' in body
    assert 'Acknowledge Plan</button>' not in body


@pytest.mark.parametrize(('action', 'expected'), [('request', 200), ('approve', 403), ('verify', 403)])
def test_openbao_request_can_be_filed_from_active_nonfresh_session_but_not_approved(
    scope_http, monkeypatch, action, expected
):
    from app.access.scope_policy import CredentialIssuerScope
    from app.infrastructure_automation import plan_routes

    client, user, _ = scope_http
    scope = CredentialIssuerScope(1, 'openbao', '', 'fixture', 'a' * 64)
    monkeypatch.setattr(plan_routes, 'local_issuer_setup_review_scope', lambda: scope)
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: False)
    monkeypatch.setattr(plan_routes, 'validate_csrf', Mock())
    record = Mock(return_value={'state': 'pending'})
    monkeypatch.setattr(plan_routes, 'record_setup_review', record)
    response = client.post(
        BASE + '12/issuer-setup-review',
        data={'csrf_token': 'fixture', 'action': action, 'revision': '0', 'deployment_ref': scope.deployment_ref},
        headers={'HX-Request': 'true'},
    )
    assert response.status_code == expected
    if action == 'request':
        record.assert_called_once_with(connection_id=12, scope=scope, actor_id=user.id, action=action, revision=0)
        assert b'Request sent to the Super Admin Inbox' in response.data
    else:
        record.assert_not_called()
        assert response.headers['X-Kaori-Issuer-Review'] == 'recent-sign-in-required'


@pytest.mark.parametrize('action,allowed,code', [('check', False, 303), ('review', True, 303), ('review', False, 409)])
def test_stale_prerequisites_return_without_check_or_dispatch(scope_http, monkeypatch, action, allowed, code):
    from app.infrastructure_automation import plan_routes as routes

    client, user, _ = scope_http
    user.has_permission = lambda key: True
    monkeypatch.setattr(routes, 'review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'login_fresh', lambda: False)
    monkeypatch.setattr(routes, 'validate_csrf', Mock())
    monkeypatch.setattr(
        routes,
        'read_preflight_confirmation',
        lambda cid, actor: SimpleNamespace(ref='e' * 64, can_review=allowed),
        raising=False,
    )
    diagnostic, dispatch = Mock(), Mock()
    monkeypatch.setattr(routes, '_check_preflight_from_ui', diagnostic)
    monkeypatch.setattr(routes, 'dispatch_remote_preflight_review', dispatch)
    monkeypatch.setattr(routes, 'queue_transient_feedback', Mock())
    response = client.post(BASE + '12/preflight-review', data={'csrf_token': 'fixture', 'action': action})
    assert response.status_code == code
    if code == 303:
        location = urlsplit(response.headers['Location'])
        assert parse_qs(location.query) == {'tab': ['plans'], 'connection_id': ['12'], 'preflight_ref': ['e' * 64]}
        assert location.fragment == 'automation-preflight-prerequisites'
    diagnostic.assert_not_called()
    dispatch.assert_not_called()
