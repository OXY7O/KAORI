"""Dedicated Remote Preflight Checker uses the existing governed review context."""

from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape
from werkzeug.exceptions import NotFound

from app.infrastructure_automation import routes


@pytest.mark.parametrize('allowed', [True, False])
def test_technical_review_deep_link_uses_standalone_page_only_for_eligible_scope(monkeypatch, allowed):
    app = Flask(__name__)
    connection = SimpleNamespace(id=2, environment='development', lifecycle_status='active', enabled=True)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(
        id=12, has_permission=lambda key: allowed or key != 'secrets_pki.use_automation_credential'
    ))
    monkeypatch.setattr(routes, 'build_automation_workspace', lambda **_: {
        'details': {'connection': connection, 'plan': {}, 'remote_review': {'state': 'not_recorded'}},
        'selected_connection_id': 2,
    })
    monkeypatch.setattr(routes, 'issuer_setup_entry', lambda: False)
    monkeypatch.setattr(routes, 'local_issuer_setup_review_scope', lambda: None)
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda _: True)
    monkeypatch.setattr(routes, 'plan_acknowledgement_posture', lambda **_: None)
    monkeypatch.setattr(routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *_, **__: True)
    monkeypatch.setattr(routes, 'render_template', lambda template, **context: (template, context))
    with app.test_request_context('/?tab=plans&connection_id=2&technical_review=1&review_ref=' + 'a' * 64):
        if not allowed:
            with pytest.raises(NotFound):
                unwrap(routes.index)()
            return
        template, context = unwrap(routes.index)()
    assert template == 'infrastructure_automation/remote_preflight_checker.html'
    assert context['technical_review_open'] is True
    assert context['technical_review_ref'] == 'a' * 64
    assert context['details']['combined_review_ui'] is True
    assert [item['label'] for item in context['navigation_breadcrumb']] == [
        'Operations Center', 'Infrastructure Automation', 'Remote Preflight Checker'
    ]


def test_checker_page_renders_one_inline_review_slot_and_original_links():
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({'layouts/app.html': '{% block title %}{% endblock %}{% block dashboard_content %}{% endblock %}'}),
            FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'),
        ]),
        autoescape=select_autoescape(),
    )
    env.globals['url_for'] = lambda endpoint, **kw: '/' + endpoint + '?' + '&'.join(
        f'{key}={value}' for key, value in kw.items()
    )
    html = env.get_template('infrastructure_automation/remote_preflight_checker.html').render(
        details={
            'connection': {'id': 2, 'name': 'Kubespray X300'},
            'can_jobs': True,
            'combined_review_ui': True,
            'remote_review': {'tone': 'info', 'label': 'Not Recorded', 'description': 'Committed records only.'},
            'remote_facts': {'state': 'recorded', 'tone': 'info', 'label': 'Partial Facts Recorded',
                             'description': 'Historical only.', 'host_count': 3, 'os_supported_count': 3,
                             'capacity_sufficient_count': 3},
        },
        technical_review_open=True,
        technical_review_ref='a' * 64,
    )
    assert 'Remote Preflight Checker' in html
    assert 'Back to Plans' in html
    assert 'Execution Not Admitted' in html
    assert 'data-kaori-protected-review-surface' in html
    assert html.count('id="automation-combined-review-slot"') == 1
    assert 'hx-trigger="load once"' in html
    assert 'review_ref=' + 'a' * 64 in html
    assert '<dialog' not in html
    assert 'Historical only.' in html
    assert 'Review Evidence Boundary' in html
