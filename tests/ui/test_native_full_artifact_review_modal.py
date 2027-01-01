"""Browser verifies the exact artifact card and pending/refusal behavior."""

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('role', ['owner', 'checker'])
def test_full_artifact_modal(page, width, height, theme, role):
    from app.infrastructure_automation.remote_combined_technical_review_ui import unavailable

    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)

    def url_for(name, **kw):
        if name.endswith('native_full_artifact_approval'):
            return '/decision'
        if name.endswith('combined_technical_review'):
            return '/check'
        return '/same-review'

    env.globals.update(url_for=url_for, csrf_token=lambda: 'fixture-token')
    env.filters['user_datetime'] = lambda _: '2 Jan 2027 05:00 WIB'
    review = dict(
        state='owner_required' if role == 'owner' else 'checker_required',
        role=role,
        guard='a' * 64,
        expires_at='2027-01-01T22:00:00+00:00',
        source='b' * 40,
        gate_image='sha256:' + 'c' * 64,
        controller_image='sha256:' + 'd' * 64,
        plan_fingerprint='e' * 64,
    )
    modal = env.from_string("""
        {% import "integrations/components/_record_detail_modal.html" as modal %}
        {% call modal.render('automation-evidence-remote', 'automation-evidence-remote', 'Committed Evidence',
        'Remote Preflight Review', 'Review current technical readiness and recorded evidence.',
        icon='server-cog', size='standard', cycle_focus=true, inline_context=true) %}
        {% include "infrastructure_automation/_remote_preflight_review_panel.html" %}
        {% endcall %}
    """).render(
        details={
            'connection': {'id': 2},
            'combined_review_ui': True,
            'remote_review': {'tone': 'info', 'label': 'Not Recorded', 'description': 'Current evidence.'},
        },
        show_combined_technical=False,
        show_remote_facts=False,
        technical_review_open=False,
    )
    fragment = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        posture=unavailable().presentation(),
        owner_review=None,
        artifact_review=review,
        connection_id=2,
        fresh=True,
        confirm_ref=None,
        feedback=None,
        review_changed=False,
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    html = f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body class="bg-surface-page text-content-primary font-sans"><button data-kaori-dialog-open data-dialog-target="automation-evidence-remote">View Details</button>{modal}</body></html>'
    pending = []
    page.route('https://kaori.test/', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    page.route('https://kaori.test/decision', lambda route: pending.append(route))
    page.set_viewport_size({'width': width, 'height': height})
    page.goto('https://kaori.test/')
    page.add_script_tag(path=ROOT / 'app/static/vendor/htmx/htmx.min.js')
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    page.get_by_role('button', name='View Details').click()
    dialog = page.get_by_role('dialog')
    slot = dialog.locator('#automation-combined-review-slot')
    slot.evaluate('(el, html) => { el.innerHTML=html; window.htmx.process(el); }', fragment)
    card = slot.locator('[data-kaori-native-full-artifact-review]')
    expect(card.get_by_role('heading', name='Full Preflight Artifact Review')).to_be_visible()
    assert dialog.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert slot.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert card.locator('[title="sha256:' + 'c' * 64 + '"]').count() == 1
    action = card.get_by_role(
        'button', name='Approve Artifact Preparation' if role == 'owner' else 'Confirm Independent Review'
    )
    action.scroll_into_view_if_needed()
    action.click()
    expect(dialog.locator('[data-kaori-combined-review-progress]')).to_be_visible()
    expect(action).to_be_disabled()
    action.evaluate('(el)=>el.click()')
    assert len(pending) == 1
    assert 'guard=' in pending[0].request.post_data and 'plan_wire' not in pending[0].request.post_data
    pending[0].fulfill(status=409, headers={'X-Kaori-Combined-Review': 'review-changed'}, body='')
    expect(dialog.locator('[data-kaori-combined-review-feedback]')).to_contain_text('Review Needs Attention')
    expect(dialog.locator('[data-kaori-combined-review-progress]')).to_be_hidden()
    expect(dialog.get_by_role('button', name='Check Current Review')).to_be_enabled()
