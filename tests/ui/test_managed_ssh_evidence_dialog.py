"""Real Chromium, synthetic managed SSH modal view only."""

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('state', ['requestable', 'preparing', 'ready', 'held', 'unavailable', 'access_required'])
@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_managed_ssh_evidence_modal(page, state, width, height, theme):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    env.globals.update(url_for=lambda *a, **kw: '/prepare-evidence', csrf_token=lambda: 'fixture')
    env.filters['user_datetime'] = str
    details = {'connection': {'name': 'Kubespray Fixture'}}
    dialog = env.get_template('infrastructure_automation/_managed_ssh_evidence_dialog.html').render(details=details)
    content = env.get_template('infrastructure_automation/_managed_ssh_evidence_content.html').render(
        connection_id=2, view={'state': state, 'guard': 'a' * 64, 'count': 6, 'expires_at': '29 Dec 2026 18:30 UTC'}
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body class="bg-surface-page text-content-primary font-sans"><button data-kaori-dialog-open data-dialog-target="automation-managed-ssh-evidence-dialog">Credential Evidence</button>{dialog}</body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    opener = page.get_by_role('button', name='Credential Evidence', exact=True)
    opener.click()
    modal = page.get_by_role('dialog')
    expect(modal).to_be_visible()
    page.locator('#automation-managed-ssh-evidence-slot').evaluate('(el,markup)=>el.innerHTML=markup', content)
    expect(modal.get_by_role('heading', name='Prepare Credential Evidence')).to_be_focused()
    assert modal.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    slot = modal.locator('[data-kaori-managed-ssh-evidence-content]')
    expect(slot).to_be_visible()
    assert slot.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert modal.locator('input[name="token"],input[name="signature"]').count() == 0
    if state == 'requestable':
        action = slot.get_by_role('button', name='Prepare Evidence')
        expect(action).to_be_visible()
        assert action.evaluate('(el)=>el.getBoundingClientRect().height>=36')
    elif state in ('preparing', 'held', 'unavailable'):
        expect(slot.get_by_role('link', name='Check Status')).to_be_visible()
    elif state == 'access_required':
        action = slot.get_by_role('link', name='Review Access Records')
        expect(action).to_be_visible()
        expect(action).to_have_attribute('hx-boost', 'false')
    elif state == 'ready':
        expect(slot.get_by_text('6/6', exact=True)).to_be_visible()
    page.locator('#automation-managed-ssh-evidence-slot').evaluate(
        "el=>document.dispatchEvent(new CustomEvent('htmx:responseError',{detail:{target:el}}))"
    )
    expect(modal.get_by_text('Preparation Unavailable', exact=True)).to_be_visible()
    page.keyboard.press('Escape')
    expect(modal).not_to_be_visible()
    expect(opener).to_be_focused()


@pytest.mark.parametrize('terminal_state', ['ready', 'closed', 'held'])
def test_modal_polls_only_get_while_preparing(page, terminal_state):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    env.globals.update(url_for=lambda *a, **kw: '/prepare-evidence', csrf_token=lambda: 'fixture')
    env.filters['user_datetime'] = str
    details = {'connection': {'name': 'Kubespray Fixture'}}
    dialog = env.get_template('infrastructure_automation/_managed_ssh_evidence_dialog.html').render(details=details)
    template = env.get_template('infrastructure_automation/_managed_ssh_evidence_content.html')

    def render(state):
        return template.render(
            connection_id=2, view={'state': state, 'guard': 'a' * 64, 'count': 6, 'expires_at': 'fixture'}
        )

    page.clock.install()
    page.set_content(
        f'<button data-kaori-dialog-open data-dialog-target="automation-managed-ssh-evidence-dialog">Open</button>{dialog}'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    page.get_by_role('button', name='Open').click()
    slot = page.locator('#automation-managed-ssh-evidence-slot')
    slot.evaluate('(el,html)=>el.innerHTML=html', render('preparing'))
    page.evaluate("""() => {
        window.refreshCount=0;
        document.addEventListener('click',event=>{
            if (!event.target.closest('[data-kaori-managed-ssh-refresh]')) return;
            event.preventDefault();
            window.refreshCount++;
        });
    }""")
    slot.evaluate("el=>document.dispatchEvent(new CustomEvent('htmx:afterSwap',{detail:{target:el}}))")
    page.clock.fast_forward(5500)
    assert page.evaluate('window.refreshCount') == 1
    if terminal_state == 'closed':
        page.keyboard.press('Escape')
    else:
        slot.evaluate('(el,html)=>el.innerHTML=html', render(terminal_state))
        slot.evaluate("el=>document.dispatchEvent(new CustomEvent('htmx:afterSwap',{detail:{target:el}}))")
    page.clock.fast_forward(15000)
    assert page.evaluate('window.refreshCount') == 1
