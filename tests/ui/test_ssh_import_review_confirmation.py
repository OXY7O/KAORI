"""Actual Chromium for the exact independent SSH Import Review modal."""

from pathlib import Path
from urllib.parse import urlencode

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('state', ['stale', 'fresh', 'changed', 'unavailable', 'approved'])
def test_ssh_import_review_confirmation(page, width, height, theme, state):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)

    def url_for(endpoint, **params):
        return '/' + endpoint + ('?' + urlencode({k: v for k, v in params.items() if v is not None}) if params else '')

    env.globals.update(url_for=url_for, csrf_token=lambda: 'fixture-token')
    env.filters['user_datetime'] = lambda _: '30 Dec 2026 00:45 WIB'
    dialog = env.get_template('infrastructure_automation/_ssh_import_review_dialog.html').render(
        details={'connection': {'id': 2, 'name': 'Kubespray Fixture'}},
        ssh_import_event=23,
        ssh_import_ref='e' * 64 if state == 'fresh' else None,
    )
    fragment = env.get_template('infrastructure_automation/_ssh_import_review.html').render(
        connection_id=2,
        review_id=23,
        review={
            'requester': 'fixture',
            'fingerprint': 'SHA256:' + 'a' * 43,
            'expires': '2026-12-29T17:45:00Z',
            'guard': 'e' * 64,
        }
        if state in ('fresh', 'stale')
        else None,
        reauth=state == 'stale',
        review_changed=state == 'changed',
        unavailable=state == 'unavailable',
        approved=state == 'approved',
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body class="bg-surface-page text-content-primary font-sans">'
        f'<button data-kaori-dialog-open data-dialog-target="automation-ssh-import-review-2">Review SSH Import</button>{dialog}</body></html>'
    )
    # Exercise the actual modal and fragment structure without a live server.
    page.locator('[data-kaori-dialog-auto-open]').evaluate('(el)=>el.removeAttribute("data-kaori-dialog-auto-open")')
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    opener = page.get_by_role('button', name='Review SSH Import')
    opener.click()
    modal = page.get_by_role('dialog')
    expect(modal).to_be_visible()
    slot = modal.locator('#automation-ssh-import-review-content-2')
    slot.evaluate('(el, html) => el.outerHTML = html', fragment)
    assert modal.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert modal.locator('#automation-ssh-import-review-content-2').evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    expect(modal.get_by_role('heading', name='Review SSH Import')).to_be_focused()
    link = modal.get_by_role('link', name='Confirm Identity')
    form = modal.locator('form[method="post"]')
    if state == 'stale':
        expect(link).to_have_count(1)
        expect(link).to_be_visible()
        expect(link).to_have_attribute(
            'href', '/auth.login?confirm_plan=2&plan_ref=' + 'e' * 64 + '&review_kind=ssh-import&review_import=23'
        )
        assert link.evaluate('(el)=>el.closest("[hx-boost]").getAttribute("hx-boost")==="false"')
        assert link.evaluate('(el)=>el.getBoundingClientRect().height>=36')
        link.focus()
        assert form.count() == 0
    elif state == 'fresh':
        expect(form).to_have_count(1)
        expect(form.locator('input[name="guard"]')).to_have_value('e' * 64)
        expect(modal.get_by_role('button', name='Approve Import Review')).to_be_visible()
        expect(link).to_have_count(0)
    else:
        expect(link).to_have_count(0)
        expect(form).to_have_count(0)
        label = {'changed': 'Review Changed', 'unavailable': 'Review Unavailable', 'approved': 'Review Approved'}[state]
        expect(modal.get_by_text(label, exact=True)).to_be_visible()
    assert modal.get_by_text('Sign in again', exact=False).count() == 0
    assert modal.locator('input[name="private_key"],input[name="password"],input[name="token"]').count() == 0
    page.keyboard.press('Escape')
    expect(modal).not_to_be_visible()
    expect(opener).to_be_focused()
