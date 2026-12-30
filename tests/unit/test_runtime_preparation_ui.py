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
    assert 'data-kaori-runtime-preparation-state' in controller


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
    assert ('hx-get="/runtime/2"' in ' '.join(html.split())) is auto_open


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
