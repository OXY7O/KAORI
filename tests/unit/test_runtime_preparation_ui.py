"""Rendered UI contract for source-only runtime preparation."""

from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup


@pytest.mark.parametrize(
    ('state', 'label', 'operation'),
    [
        ('access_preparation_required', 'Access Preparation Required', None),
        ('request_ready', 'Ready for Review Request', 'request'),
        ('super_review_required', 'Review Required', 'acknowledge'),
        ('awaiting_independent_review', 'Awaiting Review', None),
        ('authority_handoff_ready', 'Awaiting Runtime Measurement', 'withdraw'),
        ('acknowledgement_not_current', 'Acknowledgement Not Current', 'withdraw'),
        ('stale_request_window', 'Request Not Current', None),
        ('request_unavailable', 'No Current Request', None),
    ],
)
@pytest.mark.parametrize('fresh', [True, False])
def test_runtime_preparation_canonical_layout_and_guarded_actions(state, label, operation, fresh):
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'),
            ]
        ),
        autoescape=select_autoescape(),
    )
    env.globals['url_for'] = lambda view, **_: '/' + view
    env.filters['environment_name'] = lambda value, **_: value
    env.filters['user_datetime'] = lambda _: '26 Dec 2026 09:40 WIB'
    request = (
        {'expires_at': 'raw-timestamp', 'request_fingerprint': 'acknowledge-guard'}
        if state
        in {
            'authority_handoff_ready',
            'super_review_required',
            'awaiting_independent_review',
            'acknowledgement_not_current',
        }
        else None
    )
    posture = {
        'status': state,
        'request': request,
        'selection': 'request-guard' if operation == 'request' else None,
        'may_ack': operation == 'acknowledge',
        'withdrawal': 'withdraw-guard' if operation == 'withdraw' else None,
        'retry_after': 'raw-timestamp',
        'handoff': {'request': {'connection': 2}, 'acknowledgement': {'proof': '<test>'}}
        if state == 'authority_handoff_ready'
        else None,
    }
    html = env.get_template('infrastructure_automation/runtime_preparation.html').render(
        connection_id=2,
        connection_name='Kubespray X300',
        posture=posture,
        form={'csrf_token': Markup('<input name="csrf_token" value="test-token">')},
        fresh=fresh,
        confirm_ref='e' * 64 if operation else None,
    )
    assert 'data-kaori-hero-header-accessory' in html
    assert 'data-kaori-runtime-preparation-content' in html
    assert 'data-kaori-runtime-review-panel' in html
    assert html.count('data-kaori-runtime-summary') == 1
    has_timing = bool(request) or state in {'acknowledgement_not_current', 'stale_request_window'}
    has_actions = fresh and operation is not None
    assert ('data-kaori-runtime-review-controls' in html) is (has_timing or has_actions)
    assert ('data-kaori-runtime-review-timing' in html) is has_timing
    assert ('data-kaori-runtime-review-actions' in html) is has_actions
    if has_timing and has_actions:
        assert html.index('data-kaori-runtime-review-controls') < html.index('data-kaori-runtime-review-timing')
        assert html.index('data-kaori-runtime-review-timing') < html.index('data-kaori-runtime-review-actions')
    assert 'Runtime Review' in html and 'Execution Not Admitted' in html
    assert 'runtime-preparation-guide-tooltip' in html
    assert 'Independent Runtime Review' in html and 'Runtime Activation Request' in html
    assert label in html
    assert ('Confirm Identity Required' in html) is (not fresh and operation is not None)
    assert ('/auth.login' in html) is (not fresh and operation is not None)
    assert 'Sign in again to submit a decision' not in html
    for op in ('request', 'acknowledge', 'withdraw'):
        assert (f'name="operation" value="{op}"' in ' '.join(html.split())) is (fresh and operation == op)
    if fresh and operation:
        assert f'value="{operation}-guard"' in html
        assert 'name="csrf_token"' in html
    if request:
        assert '26 Dec 2026 09:40 WIB' in html and 'raw-timestamp' not in html
    assert ('Download Evidence' in html) is bool(posture['handoff'])
    assert ('data-kaori-copy-source' in html) is bool(posture['handoff'])
    assert '<textarea' not in html
    if posture['handoff']:
        assert 'data-kaori-download-button' in html and 'hidden' in html
        assert 'runtime-review-evidence.json' in html
    assert 'name="worker_identity"' not in html
    if fresh and operation == 'withdraw':
        assert ('Withdraw Previous Acknowledgement' in html) is (state != 'authority_handoff_ready')


def test_runtime_preparation_breadcrumb():
    from app.common.navigation import build_navigation_breadcrumb

    result = build_navigation_breadcrumb('platform_operations.infrastructure_automation_hosts.runtime_preparation')
    assert [item['label'] for item in result] == [
        'Operations Center',
        'Infrastructure Automation',
        'Runtime Preparation',
    ]


def test_runtime_preparation_opens_standard_native_modal_from_plans():
    root = Path(__file__).resolve().parents[2] / 'app/templates/infrastructure_automation'
    plans = (root / '_pilot_access_progress.html').read_text()
    dialog = (root / '_runtime_preparation_dialog.html').read_text()
    assert 'data-kaori-dialog-open' in plans
    assert 'data-dialog-target="automation-runtime-preparation-dialog"' in plans
    assert 'hx-target="#automation-runtime-preparation-slot"' in plans
    assert 'hx-select="[data-kaori-runtime-preparation-content]"' in plans
    assert 'data-kaori-native-dialog' in dialog and 'data-kaori-dialog-close' in dialog
    assert 'hx-boost="true"' in dialog and 'hx-push-url="false"' in dialog
    assert 'No execution is authorized' in dialog
    controller = (root.parents[1] / 'static/js/native_dialogs.js').read_text()
    assert 'automation-runtime-preparation-slot' in controller
    assert "prefix: 'kaori-runtime-preparation'" in controller
    assert "config.prefix + '-state=" in controller


def test_runtime_preparation_has_one_canonical_modal_entry():
    root = Path(__file__).resolve().parents[2]
    dialog = (root / 'app/templates/infrastructure_automation/_runtime_preparation_dialog.html').read_text()
    routes = (root / 'app/infrastructure_automation/routes.py').read_text()
    host_routes = (root / 'app/infrastructure_automation/host_routes.py').read_text()
    route = host_routes.split('def runtime_preparation(', 1)[1]
    deck = (root / 'app/templates/platform_operations/notifications/partials/_notification_deck_inbox.html').read_text()
    card = deck.split('{% if runtime_review_items %}', 1)[1].split('{% if kubespray_plan_items %}', 1)[0]
    assert 'runtime_review_open' in routes
    assert 'data-kaori-dialog-auto-open' in dialog
    assert 'hx-trigger="load once"' in dialog
    assert "htmx_target() == 'automation-runtime-preparation-slot'" in route
    assert "runtime_review='1'" in route
    assert 'center_item.assigned_review_item' in card


@pytest.mark.parametrize('auto_open', [True, False])
def test_runtime_modal_deep_link_loads_only_selected_connection(auto_open):
    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'),
        autoescape=select_autoescape(),
    )
    env.globals['url_for'] = lambda view, **params: f'/runtime/{params["connection_id"]}'
    html = env.get_template('infrastructure_automation/_runtime_preparation_dialog.html').render(
        details={'connection': {'id': 2, 'name': 'Kubespray X300'}}, runtime_review_open=auto_open
    )
    assert ('data-kaori-dialog-auto-open' in html) is auto_open
    assert ('hx-trigger="load once"' in html) is auto_open
    slot_open = html.split('<div id="automation-runtime-preparation-slot"', 1)[1].split('>', 1)[0]
    assert ('hx-get="/runtime/2"' in ' '.join(slot_open.split())) is auto_open
    assert 'data-kaori-runtime-preparation-state="error"' in html
    assert 'Check Current Review' in html


def test_runtime_inbox_card_uses_semantic_icon_and_compact_action():
    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'),
        autoescape=select_autoescape(),
    )
    macro = env.get_template('platform_operations/notifications/components/_activity_center_items.html').module
    html = macro.assigned_review_item(
        'Runtime Preparation · Kubespray X300',
        'Review expires 08:21 WIB.',
        'Pending Review',
        '/runtime/2',
        'Review Runtime',
        'shield-check',
    )
    assert 'data-lucide="shield-check"' in html
    assert 'Pending Review' in html and 'Review Runtime' in html
    assert 'href="/runtime/2"' in html and 'hx-boost="false"' in html


def test_runtime_modal_confirmation_ref_forwards_exact_scope():
    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'),
        autoescape=True,
    )
    from urllib.parse import urlencode

    env.globals['url_for'] = lambda view, **params: '/' + view + '?' + urlencode(params)
    html = env.get_template('infrastructure_automation/_runtime_preparation_dialog.html').render(
        details={'connection': {'id': 2, 'name': 'Kubespray Fixture'}},
        runtime_review_open=True,
        runtime_review_ref='e' * 64,
    )
    assert 'runtime_review_ref=' + 'e' * 64 in html
    assert 'hx-trigger="load once"' in html


@pytest.mark.parametrize('mode', ['stale', 'denied', 'success', 'unverified', 'direct'])
def test_runtime_modal_action_feedback_stays_in_exact_fragment(monkeypatch, mode):
    from inspect import unwrap
    from types import SimpleNamespace

    from flask import Flask

    from app.infrastructure_automation import host_routes as routes

    app = Flask(__name__)
    calls = []
    guard = 'a' * 64
    request_fingerprint = 'b' * 64
    pending = dict(status='request_ready', request=None, selection=guard, may_ack=False, withdrawal=None, handoff=None)
    recorded = dict(status='awaiting_independent_review', request={'request_fingerprint': request_fingerprint,
        'requested_by': 12}, selection=None, may_ack=False, withdrawal=None, handoff=None)
    form = SimpleNamespace(operation=SimpleNamespace(data='request'), guard=SimpleNamespace(data=guard),
        validate_on_submit=lambda: True)
    monkeypatch.setattr(routes, 'AutomationRuntimePreparationForm', lambda: form)
    monkeypatch.setattr(routes, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    monkeypatch.setattr(routes, 'review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'login_fresh', lambda: mode != 'stale')
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *_a, **_kw: True)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=12, auth_source='database', is_active=True))
    monkeypatch.setattr(routes, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(routes, 'get_enrollment_connection', lambda _: SimpleNamespace(name='Fixture'))
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda _: True)
    monkeypatch.setattr(routes, 'is_htmx_request', lambda: mode != 'direct')
    monkeypatch.setattr(routes, 'htmx_target', lambda: 'automation-runtime-preparation-slot')
    monkeypatch.setattr(routes, 'url_for', lambda *_a, **_kw: '/plans')
    monkeypatch.setattr(routes, 'queue_transient_feedback', lambda **kw: calls.append(('toast', kw)))
    monkeypatch.setattr(routes, 'render_template', lambda name, **kw: calls.append(('fragment', kw)) or 'fragment')

    def read(**kw):
        calls.append(('read', kw))
        return recorded if mode == 'success' and any(c[0] == 'write' for c in calls) else pending

    def write(**kw):
        calls.append(('write', kw))
        assert kw == dict(connection_id=2, actor_id=12, expected_selector=guard)
        if mode == 'denied':
            raise routes.RemoteActivationRequestDenied('fixture')
        return dict(request_fingerprint=request_fingerprint, requested_by=12)

    monkeypatch.setattr(routes, 'review_activation_handoff', read)
    monkeypatch.setattr(routes, 'request_remote_runtime_activation', write)
    with app.test_request_context('/runtime-preparation', method='POST'):
        result = unwrap(routes.runtime_preparation)(2)
    if mode == 'stale':
        assert result[1] == 403 and result[2]['X-Kaori-Runtime-Review'] == 'recent-sign-in-required'
        assert not any(c[0] == 'write' for c in calls)
    elif mode == 'denied':
        assert result[1] == 409 and result[2]['X-Kaori-Runtime-Review'] == 'review-changed'
    elif mode == 'direct':
        assert result.status_code in (302, 303) and any(c[0] == 'toast' for c in calls)
    else:
        assert result[0] == 'fragment' and result[1] == 200
        kwargs = next(c[1] for c in calls if c[0] == 'fragment')
        assert kwargs['feedback']['tone'] == ('success' if mode == 'success' else 'warning')
        assert kwargs['posture'] == (recorded if mode == 'success' else pending)
        assert len([c for c in calls if c[0] == 'read']) == 2
    if mode != 'direct':
        assert not any(c[0] == 'toast' for c in calls)
    assert len([c for c in calls if c[0] == 'write']) <= 1


@pytest.mark.parametrize('operation', ['acknowledge', 'withdraw'])
@pytest.mark.parametrize('matches', [True, False])
def test_runtime_modal_independent_ack_or_revocation_requires_exact_readback(monkeypatch, operation, matches):
    from inspect import unwrap
    from types import SimpleNamespace

    from flask import Flask

    from app.infrastructure_automation import host_routes as routes

    app = Flask(__name__)
    actor, owner = 13, 12
    req, ack = 'a' * 64, 'b' * 64
    request = {'request_fingerprint': req, 'requested_by': owner}
    acknowledgement = {'acknowledgement_fingerprint': ack, 'request_fingerprint': req, 'acknowledged_by': actor}
    initial = dict(request=request, selection=None, may_ack=operation == 'acknowledge',
                   withdrawal=ack if operation == 'withdraw' else None, handoff=None)
    if operation == 'acknowledge':
        observed = dict(initial, may_ack=False, withdrawal=ack,
                        handoff={'acknowledgement': acknowledgement if matches else dict(acknowledgement, acknowledgement_fingerprint='c' * 64)})
        record = acknowledgement
        guard = req
    else:
        observed = dict(initial, withdrawal=None if matches else ack, handoff=None)
        record = {'status': 'revoked', 'acknowledgement': acknowledgement, 'revoked_by': actor}
        guard = ack
    calls = []
    form = SimpleNamespace(operation=SimpleNamespace(data=operation), guard=SimpleNamespace(data=guard),
                           validate_on_submit=lambda: True)
    monkeypatch.setattr(routes, 'AutomationRuntimePreparationForm', lambda: form)
    monkeypatch.setattr(routes, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    monkeypatch.setattr(routes, 'review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *_a, **_kw: True)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=actor, auth_source='database', is_active=True))
    monkeypatch.setattr(routes, 'is_local_super_checker', lambda _: True)
    monkeypatch.setattr(routes, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(routes, 'get_enrollment_connection', lambda _: SimpleNamespace(name='Fixture'))
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda _: True)
    monkeypatch.setattr(routes, 'is_htmx_request', lambda: True)
    monkeypatch.setattr(routes, 'htmx_target', lambda: 'automation-runtime-preparation-slot')
    monkeypatch.setattr(routes, 'url_for', lambda *_a, **_kw: '/plans')
    monkeypatch.setattr(routes, 'queue_transient_feedback', lambda **_kw: pytest.fail('hidden toast'))
    monkeypatch.setattr(routes, 'render_template', lambda name, **kw: calls.append(('fragment', kw)) or 'fragment')

    def read(**kw):
        calls.append(('read', kw))
        return observed if any(c[0] == 'write' for c in calls) else initial

    def write(**kw):
        calls.append(('write', kw))
        assert kw == (
            dict(connection_id=2, maker_id=owner, checker_id=actor, request_fingerprint=req)
            if operation == 'acknowledge' else dict(connection_id=2, actor_id=actor, acknowledgement_fingerprint=ack)
        )
        return record

    monkeypatch.setattr(routes, 'review_activation_handoff', read)
    monkeypatch.setattr(routes, 'acknowledge_remote_activation_request', write)
    monkeypatch.setattr(routes, 'revoke_remote_activation_acknowledgement', write)
    with app.test_request_context('/runtime-preparation', method='POST'):
        response = unwrap(routes.runtime_preparation)(2)
    assert response[0] == 'fragment' and response[1] == 200
    kwargs = next(c[1] for c in calls if c[0] == 'fragment')
    assert kwargs['feedback']['tone'] == ('success' if matches else 'warning')
    assert len([c for c in calls if c[0] == 'write']) == 1
    assert len([c for c in calls if c[0] == 'read']) == 2
