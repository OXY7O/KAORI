"""Actual browser evidence for the same-context Technical Review modal."""

from pathlib import Path
from urllib.parse import urlencode

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize(
    'state', ['request', 'acknowledge', 'withdraw', 'blocked', 'fresh', 'changed', 'setup-required']
)
def test_combined_review_confirmation_modal(page, width, height, theme, state):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)

    def url_for(endpoint, **params):
        return '/' + endpoint + ('?' + urlencode({k: v for k, v in params.items() if v is not None}) if params else '')

    env.globals.update(url_for=url_for, csrf_token=lambda: 'fixture-token')
    env.filters['user_datetime'] = lambda _: '30 Dec 2026 00:15 WIB'
    fresh = state in ('fresh', 'changed')
    stage = {
        'request': 'ready',
        'acknowledge': 'pending',
        'withdraw': 'acknowledged',
        'blocked': 'recorded',
        'fresh': 'ready',
        'changed': 'ready',
        'setup-required': 'unavailable',
    }[state]
    posture = {
        'state': stage,
        'tone': 'info',
        'label': {
            'ready': 'Ready for Review',
            'pending': 'Awaiting Review',
            'acknowledged': 'Review Acknowledged',
            'recorded': 'Result Recorded',
            'unavailable': 'Review Unavailable',
        }[stage],
        'message': 'The current review does not authorize host access.',
        'guard': 'a' * 64 if state not in ('blocked', 'setup-required') else None,
        'expires_at': '2026-12-29T17:15:00Z' if state in ('acknowledge', 'withdraw') else None,
        'may_request': stage == 'ready',
        'may_acknowledge': state == 'acknowledge',
        'may_withdraw': state == 'withdraw',
    }
    if state == 'setup-required':
        from app.infrastructure_automation.remote_combined_setup_status import pre_access_setup_guidance

        posture['source_setup'] = pre_access_setup_guidance().presentation()
    env.globals['fixture_posture'] = posture
    modal = env.from_string("""
        {% import "integrations/components/_record_detail_modal.html" as record_detail_modal %}
        {% call record_detail_modal.render('automation-evidence-remote', 'automation-evidence-remote', 'Committed Evidence',
            'Remote Preflight Review', 'Committed worker review receipt.', icon='server-cog',
            footer_text='Historical review evidence never authorizes execution.', size='standard', cycle_focus=true) %}
            {% include "infrastructure_automation/_remote_preflight_review_panel.html" %}
        {% endcall %}
    """).render(
        details={
            'connection': {'id': 2},
            'combined_review_ui': True,
            'remote_review': {'tone': 'info', 'label': 'Review Available', 'description': 'Current evidence.'},
        },
        show_combined_technical=True,
        combined_technical={
            'tone': 'attention',
            'label': 'Partial Evidence Recorded',
            'state': 'partial',
            'description': 'Host observations are recorded as historical evidence, not Full Preflight.',
            'host_count': 3,
            'os_supported_count': 3,
            'capacity_sufficient_count': 3,
            'remaining': ('DNS Resolution', 'Network Policy', 'Privilege Eligibility', 'Clock Reference'),
            'next_action': 'Remaining checks must be independently verified.',
        },
        technical_review_open=False,
    )
    fragment = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        posture=posture,
        connection_id=2,
        fresh=fresh,
        confirm_ref='e' * 64 if not fresh and state != 'blocked' else None,
        feedback=None,
        review_changed=state == 'changed',
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body class="bg-surface-page text-content-primary font-sans">'
        f'<button data-kaori-dialog-open data-dialog-target="automation-evidence-remote">View Details</button>{modal}</body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    opener = page.get_by_role('button', name='View Details')
    opener.click()
    dialog = page.get_by_role('dialog')
    expect(dialog).to_be_visible()
    slot = dialog.locator('#automation-combined-review-slot')
    slot.evaluate('(el, html) => el.innerHTML = html', fragment)
    expect(dialog.locator('[data-kaori-current-review-card]')).to_be_visible()
    expect(dialog.locator('[data-kaori-historical-review-card]')).to_be_visible()
    expect(dialog.locator('[data-kaori-review-boundary]')).to_be_visible()
    assert dialog.locator('[data-kaori-current-review-card]').evaluate(
        '(el)=>Boolean(el.compareDocumentPosition(el.parentElement.querySelector("[data-kaori-historical-review-card]")) & Node.DOCUMENT_POSITION_FOLLOWING)'
    )
    assert dialog.get_by_role('heading', name='Remote Preflight Review', exact=True).count() == 1
    assert dialog.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert slot.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    confirm = slot.get_by_role('link', name='Confirm Identity', exact=True)
    if state in ('request', 'acknowledge', 'withdraw'):
        expect(confirm).to_have_count(1)
        expect(confirm).to_be_visible()
        expect(confirm).to_have_attribute(
            'href', '/auth.login?confirm_plan=2&plan_ref=' + 'e' * 64 + '&review_kind=combined'
        )
        assert confirm.evaluate('(el)=>el.closest("[hx-boost]").getAttribute("hx-boost")==="false"')
        assert confirm.evaluate('(el)=>el.getBoundingClientRect().height>=36')
        confirm.focus()
        expect(confirm).to_be_focused()
        assert slot.locator('form').count() == 0
    else:
        expect(confirm).to_have_count(0)
        if state == 'fresh':
            expect(slot.get_by_role('button', name='Request Review')).to_be_visible()
        elif state == 'changed':
            expect(slot.get_by_role('button', name='Check Current Review')).to_be_visible()
        elif state == 'setup-required':
            setup = slot.locator('[data-kaori-independent-source-setup]')
            expect(setup.get_by_text('Managed Installer Setup', exact=True)).to_be_visible()
            expect(setup.get_by_text('Verify Installer Setup', exact=True)).to_be_visible()
            assert setup.get_by_text('technical custody', exact=False).count() == 1
            assert slot.locator('form').count() == 0
        else:
            expect(slot.get_by_text('Result Recorded', exact=True)).to_be_visible()
    assert dialog.get_by_text('Partial Evidence Recorded', exact=True).count() == 1
    assert dialog.get_by_text('DNS Resolution', exact=True).count() == 1
    assert dialog.get_by_text('Sign in again', exact=False).count() == 0
    assert slot.locator('input[name="worker_identity"],input[name="token"],input[name="signature"]').count() == 0
    page.keyboard.press('Escape')
    expect(dialog).not_to_be_visible()
    expect(opener).to_be_focused()
