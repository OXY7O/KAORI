"""Actual Chromium modal rendering for one selected synthetic host."""

from pathlib import Path
from urllib.parse import urlencode

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
HOST = '00000000-0000-4000-8000-000000000001'
REF = 'a' * 64


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('state', ['stale', 'changed', 'approved', 'pending', 'metadata', 'choose'])
def test_host_reference_confirmation_modal(page, width, height, theme, state):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)

    def url_for(endpoint, **params):
        return '/' + endpoint + ('?' + urlencode({k: v for k, v in params.items() if v is not None}) if params else '')

    env.globals.update(url_for=url_for, csrf_token=lambda: 'fixture')
    dialog = env.get_template('infrastructure_automation/_access_reference_dialog.html').render(
        details={'connection': {'id': 2}},
        access_reference_host=HOST,
        access_reference_ref=REF,
    )
    content = env.get_template('infrastructure_automation/_access_reference_content.html').render(
        connection_id=2,
        host_id=HOST,
        host_name='fixture-master',
        host_revision='b' * 64,
        confirm_ref=REF,
        reauth_required=state == 'stale',
        review_changed=state == 'changed',
        ssh_reference_modal=True,
        metadata_ready=state == 'metadata',
        metadata_pending=state == 'pending',
        ssh_import_status='approved' if state == 'approved' else None,
        choices=[
            {
                'provider': 'OpenBao',
                'mount': 'fixture',
                'fingerprint_hint': 'test123',
                'version': 1,
                'scope_ref': HOST,
                'secret_identity_id': HOST,
            }
        ]
        if state == 'choose'
        else [],
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head>'
        f'<body class="bg-surface-page text-content-primary font-sans"><button id="plans">Plans</button>{dialog}</body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    modal = page.get_by_role('dialog')
    expect(modal).to_be_visible()
    slot = modal.locator('#automation-ssh-reference-slot')
    assert 'host_id=' + HOST in slot.get_attribute('hx-get') and 'review_ref=' + REF in slot.get_attribute('hx-get')
    expect(slot).to_have_attribute('hx-trigger', 'load once')
    slot.evaluate(
        """(el, html) => {
        const template=document.createElement('template'); template.innerHTML=html;
        el.replaceChildren(template.content.querySelector('[data-kaori-ssh-reference-content]'));
    }""",
        content,
    )
    expect(modal.get_by_role('heading', name='Choose Host Access Reference', exact=True)).to_be_focused()
    expect(modal.get_by_text('fixture-master', exact=True)).to_be_visible()
    assert modal.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert slot.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    confirm = modal.get_by_role('link', name='Confirm Identity', exact=True)
    if state == 'stale':
        expect(confirm).to_have_count(1)
        expect(confirm).to_have_attribute(
            'href', '/auth.login?confirm_plan=2&plan_ref=' + REF + '&review_kind=reference&review_host=' + HOST
        )
        assert confirm.evaluate('(el)=>el.closest("[hx-boost]").getAttribute("hx-boost")==="false"')
        assert confirm.evaluate('(el)=>el.getBoundingClientRect().height>=36')
        confirm.focus()
        expect(confirm).to_be_focused()
    else:
        expect(confirm).to_have_count(0)
    if state == 'changed':
        expect(modal.get_by_role('link', name='Review Current Host')).to_be_visible()
    if state in ('stale', 'changed', 'approved', 'pending'):
        assert modal.locator('form').count() == 0
    if state == 'metadata':
        expect(modal.get_by_role('button', name='Request Metadata Review')).to_be_visible()
    if state == 'choose':
        expect(modal.get_by_role('button', name='Link Reference')).to_be_visible()
    assert modal.get_by_text('Sign out, sign in', exact=False).count() == 0
    assert modal.locator('input[name="private_key"],input[name="token"],input[name="signature"]').count() == 0
    page.keyboard.press('Escape')
    expect(modal).not_to_be_visible()
