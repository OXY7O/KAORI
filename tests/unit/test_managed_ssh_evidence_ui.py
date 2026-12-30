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
        assert 'Review current access records.' in html
    assert ('name="guard"' in html) == (state == 'requestable')
    assert ('6/6' in html) == (state == 'ready')
    assert 'private key' not in html.lower() and 'terminal' not in html.lower()
    assert 'credential evidence does not grant access' not in html.lower()
    dialog = env.get_template('infrastructure_automation/_managed_ssh_evidence_dialog.html').render(
        details={'connection': {'id': 2, 'name': 'Kubespray Fixture'}}
    )
    footer = dialog.split('<footer', 1)[1].split('</footer>', 1)[0]
    assert 'Credential evidence does not grant access or authorize execution.' in footer
    assert 'data-kaori-dialog-close' in footer


@pytest.mark.parametrize('method', ['GET', 'POST'])
@pytest.mark.parametrize('fragment', [False, True])
def test_missing_controller_marker_returns_safe_ui_without_request(monkeypatch, method, fragment):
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
    monkeypatch.setattr(routes, 'render_template', lambda name, **kw: (name, kw['view']))
    monkeypatch.setattr(
        routes,
        'url_for',
        lambda name, **kw: '/plans?credential_evidence=1' if name.endswith('.index') else '/credential-evidence',
    )

    def denied(**kw):
        pytest.fail('Missing controller must not issue a request')

    monkeypatch.setattr(routes, 'request_managed_evidence', denied)
    with app.test_request_context(
        '/credential-evidence',
        method=method,
        headers={'HX-Request': 'true', 'HX-Target': 'automation-managed-ssh-evidence-slot'} if fragment else {},
        data={'csrf_token': 'fixture', 'guard': 'a' * 64} if method == 'POST' else None,
    ):
        result = unwrap(routes.managed_ssh_evidence)(2)
        if fragment:
            assert result[0] == (
                'infrastructure_automation/_managed_ssh_evidence_content.html',
                {'state': 'unavailable'},
            )
            assert result[2]['Cache-Control'] == 'no-store'
        else:
            assert result.status_code == (302 if method == 'GET' else 303)
            assert result.location == ('/credential-evidence' if fragment else '/plans?credential_evidence=1')


def test_deep_link_uses_the_same_native_modal():
    root = Path(__file__).resolve().parents[2] / 'app/templates'
    env = Environment(loader=FileSystemLoader(str(root)), autoescape=True)
    env.globals.update(url_for=lambda *a, **kw: '/credential-evidence')
    dialog = env.get_template('infrastructure_automation/_managed_ssh_evidence_dialog.html')
    details = {'connection': {'id': 2, 'name': 'Kubespray X300'}}
    normal = dialog.render(details=details)
    linked = dialog.render(details=details, credential_evidence_open=True)
    assert 'data-kaori-dialog-auto-open' not in normal
    assert 'data-kaori-dialog-auto-open' in linked
    assert 'hx-trigger="load once"' in linked
    assert 'hx-get="/credential-evidence"' in linked


@pytest.mark.parametrize('suffix', ['', '&runtime_review=1', '&credential_evidence=1', '&connection_id=3'])
@pytest.mark.parametrize('allowed', [True, False])
def test_plans_link_opens_only_exact_authorized_credential_modal(monkeypatch, suffix, allowed):
    from inspect import unwrap
    from types import SimpleNamespace

    from flask import Flask
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import routes

    app = Flask(__name__)
    connection = SimpleNamespace(id=2)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=1, has_permission=lambda _: allowed))
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'review_enabled', lambda: False)
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda selected: selected is connection)
    monkeypatch.setattr(routes, 'issuer_setup_entry', lambda: False)
    monkeypatch.setattr(routes, 'local_issuer_setup_review_scope', lambda: None)
    monkeypatch.setattr(routes, 'plan_acknowledgement_posture', lambda **kw: None)
    monkeypatch.setattr(routes, 'login_fresh', lambda: False)
    monkeypatch.setattr(
        routes,
        'build_automation_workspace',
        lambda **kw: {'details': {'connection': connection, 'pilot_access': True, 'plan': {}}},
    )
    monkeypatch.setattr(routes, 'render_template', lambda name, **kw: kw)
    with app.test_request_context('/?tab=plans&connection_id=2&credential_evidence=1' + suffix):
        if allowed and not suffix:
            result = unwrap(routes.index)()
            assert result['credential_evidence_open'] is True
            assert result['details']['managed_ssh_evidence_available'] is True
        else:
            with pytest.raises(HTTPException) as denied:
                unwrap(routes.index)()
            assert denied.value.code == 404


@pytest.mark.parametrize('matches', [True, False])
def test_fragment_post_checks_exact_guard_and_reads_current_state_once(monkeypatch, matches):
    from inspect import unwrap
    from types import SimpleNamespace

    from flask import Flask

    from app.infrastructure_automation import host_routes as routes

    app = Flask(__name__)
    calls = []
    reads = []
    initial = dict(state='requestable', guard='a' * 64, plan_ref='plan', install_ref='install', cohort_ref='cohort')
    current = dict(state='preparing')

    def read(**kw):
        reads.append(kw['connection_id'])
        return current if calls else initial

    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'controller_marker', lambda _: object())
    monkeypatch.setattr(routes, 'get_enrollment_connection', lambda _: object())
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda _: True)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(routes, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    monkeypatch.setattr(routes, 'managed_ssh_view', read)
    monkeypatch.setattr(routes, 'validate_csrf', lambda _: None)
    monkeypatch.setattr(routes, 'render_template', lambda name, **kw: kw['view'])
    monkeypatch.setattr(routes, 'url_for', lambda *a, **kw: '/plans')
    monkeypatch.setattr(routes, 'request_managed_evidence', lambda **kw: calls.append(kw))
    with app.test_request_context(
        '/credential-evidence',
        method='POST',
        headers={'HX-Request': 'true', 'HX-Target': 'automation-managed-ssh-evidence-slot'},
        data={'csrf_token': 'fixture', 'guard': ('a' if matches else 'b') * 64},
    ):
        result = unwrap(routes.managed_ssh_evidence)(2)
        assert result[0] == (current if matches else initial)
        assert reads == [2, 2]
        assert calls == (
            [dict(actor_id=1, connection_id=2, plan_ref='plan', install_ref='install', expected_cohort='cohort')]
            if matches
            else []
        )


def test_technical_drafts_use_exact_technical_proof_reader(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.infrastructure_automation import managed_ssh_evidence_view as view
    from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_PLAYBOOK

    now = datetime.now(UTC)
    expires = now + timedelta(minutes=20)
    rows = [
        (
            SimpleNamespace(principal_user_id=1),
            SimpleNamespace(operation_key=TECHNICAL_PLAYBOOK if i % 2 else 'local'),
            SimpleNamespace(requested_by_user_id=1, effective_until=expires),
        )
        for i in range(6)
    ]
    selection = SimpleNamespace(native=SimpleNamespace(deployment=SimpleNamespace(source_owner_id=1)))
    monkeypatch.setattr(view, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(view, 'lock_explicit_permissions', lambda *args: True)
    monkeypatch.setattr(view, '_selection_rows', lambda *args: (selection, rows))
    monkeypatch.setattr(
        view,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(get=lambda *args, **kwargs: SimpleNamespace(id=1), rollback=lambda: None)
        ),
    )
    evidence = SimpleNamespace(evidence_ref='a' * 64, expires_at=expires)
    calls = []

    def local_reader(policy, target, **kwargs):
        assert target.operation_key == 'local' and kwargs['remote_candidate'] is False
        calls.append('local')
        return evidence

    def technical_reader(policy, target, **kwargs):
        assert target.operation_key == TECHNICAL_PLAYBOOK
        calls.append('technical')
        return evidence

    monkeypatch.setattr(view, 'resolve_source_only_credential_evidence', local_reader)
    monkeypatch.setattr(view, 'resolve_combined_remote_draft_credential_evidence', technical_reader)
    assert view.managed_ssh_view(connection_id=2, actor_id=1, now=now) == {
        'state': 'ready',
        'count': 6,
        'expires_at': expires,
    }
    assert calls == ['local', 'technical'] * 3
