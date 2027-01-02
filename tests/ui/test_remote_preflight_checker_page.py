"""Desktop/mobile standalone review feedback remains visible without a dialog."""

from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from playwright.sync_api import expect

from app.infrastructure_automation.remote_combined_technical_review_ui import unavailable

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_remote_preflight_checker_progress_and_failure(page, width, height, theme):
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
            FileSystemLoader(ROOT / 'app/templates'),
        ]),
        autoescape=True,
    )
    env.globals.update(
        url_for=lambda endpoint, **params: '/check' if endpoint.endswith('combined_technical_review') else
        ('/plans' if endpoint.endswith('.index') else '/approve'),
        csrf_token=lambda: 'fixture-token',
    )
    env.filters['user_datetime'] = lambda _: '2 Jan 2027 04:30 WIB'
    content = env.get_template('infrastructure_automation/remote_preflight_checker.html').render(
        details={'connection': {'id': 2, 'name': 'Kubespray X300'}, 'can_jobs': True,
                 'combined_review_ui': True,
                 'remote_review': {'tone': 'info', 'label': 'Not Recorded', 'description': 'Current evidence.'}},
        technical_review_open=True, technical_review_ref=None,
    )
    fragment = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        posture=unavailable().presentation(), owner_review=None, connection_id=2, fresh=True,
        key_review=dict(state='owner_required', role='owner', guard='a' * 64,
                        expires_at='2027-01-01T21:30:00+00:00'),
        confirm_ref=None, feedback=None, review_changed=False,
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    html = (
        f'<!doctype html><html class="{theme}"><head><meta name="viewport" '
        f'content="width=device-width, initial-scale=1"><style>{css}</style></head><body>{content}</body></html>'
    )
    pending = []
    checks = []
    page.set_viewport_size({'width': width, 'height': height})
    page.route('https://kaori.test/', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    page.route('https://kaori.test/check', lambda route: (checks.append(route), route.fulfill(
        status=200, content_type='text/html', body=fragment)))
    page.route('https://kaori.test/approve', lambda route: pending.append(route))
    page.goto('https://kaori.test/')
    page.add_script_tag(path=ROOT / 'app/static/vendor/htmx/htmx.min.js')
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    expect(page.get_by_role('heading', name='Remote Preflight Checker', exact=True)).to_be_visible()
    expect(page.get_by_role('link', name='Back to Plans')).to_be_visible()
    assert page.locator('dialog').count() == 0
    action = page.get_by_role('button', name='Approve Key Setup')
    expect(action).to_be_visible()
    action.click()
    progress = page.locator('[data-kaori-combined-review-progress]')
    expect(progress).to_be_visible()
    expect(progress).to_contain_text('Recording review decision')
    slot = page.locator('#automation-combined-review-slot')
    expect(slot).to_have_attribute('aria-busy', 'true')
    assert len(pending) == 1
    pending[0].fulfill(status=409, headers={'X-Kaori-Combined-Review': 'review-changed'}, body='')
    expect(progress).to_be_hidden()
    expect(page.get_by_text('Review Needs Attention', exact=True)).to_be_visible()
    expect(page.get_by_role('button', name='Check Current Review')).to_be_visible()
    assert page.locator('dialog').count() == 0
    assert len(checks) == 1 and len(pending) == 1
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
