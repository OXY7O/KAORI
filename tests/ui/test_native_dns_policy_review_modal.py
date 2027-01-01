"""Actual browser evidence for source-owner / Checker DNS policy and review refresh."""

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('state', ['owner_required', 'checker_required', 'expired', 'refresh_requested'])
def test_dns_review_modal_exact_input_and_inline_progress(page, width, height, theme, state):
    from app.infrastructure_automation.remote_combined_technical_review_ui import unavailable

    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)

    def url_for(name, **kw):
        if name.endswith('native_dns_policy_approval'):
            return '/decision'
        if name.endswith('combined_technical_review'):
            return '/check'
        return '/same-review'

    env.globals.update(url_for=url_for, csrf_token=lambda: 'fixture-token')
    env.filters['user_datetime'] = lambda _: '2 Jan 2027 04:45 WIB'
    targets = [
        dict(
            asset_id=f'asset-{i}',
            alias=f'kaori-{i}',
            address=f'192.0.2.{i}',
            role_label='Control Plane' if i == 1 else 'Worker',
        )
        for i in (1, 2, 3)
    ]
    rows = [
        dict(asset_id=t['asset_id'], name=f'node-{i}.fixture.invalid', expected_ipv4=t['address'])
        for i, t in enumerate(targets, 1)
    ]
    owner = state in ('owner_required', 'expired', 'refresh_requested')
    review = dict(
        state=state,
        role='owner' if owner else 'checker',
        expires_at='2027-01-01T21:45:00+00:00',
        targets=targets if state in ('owner_required', 'checker_required') else [],
        guard=None if state == 'refresh_requested' else 'd' * 64,
        rows=rows if state == 'checker_required' else [],
        provider_policy_reference='fixture policy' if state == 'checker_required' else None,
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
        dns_review=review,
        connection_id=2,
        fresh=True,
        confirm_ref=None,
        feedback=None,
        review_changed=False,
    )
    renewed = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        posture=unavailable().presentation(),
        owner_review=None,
        dns_review={**review, 'state': 'refresh_requested', 'guard': None},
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
    page.route(
        'https://kaori.test/check', lambda route: route.fulfill(status=200, content_type='text/html', body=renewed)
    )
    page.set_viewport_size({'width': width, 'height': height})
    page.goto('https://kaori.test/')
    page.add_script_tag(path=ROOT / 'app/static/vendor/htmx/htmx.min.js')
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    page.get_by_role('button', name='View Details').click()
    dialog = page.get_by_role('dialog')
    slot = dialog.locator('#automation-combined-review-slot')
    slot.evaluate('(el, html) => { el.innerHTML=html; window.htmx.process(el); }', fragment)
    card = slot.locator('[data-kaori-native-dns-policy-review]')
    expect(card.get_by_role('heading', name='DNS Policy Review')).to_be_visible()
    assert dialog.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert slot.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    if state == 'owner_required':
        expect(card.get_by_text('Control Plane', exact=True)).to_be_visible()
        assert card.locator('[data-kaori-dns-target-row]').count() == 3
        card.locator('[name=provider_policy_reference]').fill('fixture DNS policy')
        for i in range(3):
            card.locator('[name=dns_name]').nth(i).fill(f'node-{i}.fixture.invalid')
        action = card.get_by_role('button', name='Record DNS Policy')
    elif state == 'checker_required':
        expect(card.get_by_text('fixture policy', exact=True)).to_be_visible()
        assert card.locator('[name=dns_name]').count() == 0
        action = card.get_by_role('button', name='Confirm Independent DNS Review')
    elif state == 'expired':
        assert card.locator('[name=dns_name]').count() == 0
        action = card.get_by_role('button', name='Request Fresh Review')
    else:
        assert card.locator('form').count() == 0
        expect(card.get_by_role('button', name='Check Status')).to_be_visible()
        return
    action.scroll_into_view_if_needed()
    expect(action).to_be_visible()
    action.click()
    expect(dialog.locator('[data-kaori-combined-review-progress]')).to_be_visible()
    expect(action).to_be_disabled()
    action.evaluate('(el)=>el.click()')
    assert len(pending) == 1
    if state == 'expired':
        assert 'operation=refresh' in pending[0].request.post_data and 'dns_name' not in pending[0].request.post_data
    pending[0].fulfill(status=409, headers={'X-Kaori-Combined-Review': 'review-changed'}, body='')
    expect(dialog.locator('[data-kaori-combined-review-feedback]')).to_contain_text('Review Needs Attention')
    expect(dialog.locator('[data-kaori-combined-review-progress]')).to_be_hidden()
    expect(dialog.get_by_role('button', name='Check Current Review')).to_be_enabled()
    expect(dialog).to_be_visible()
