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
    footer = modal.locator('footer')
    note = footer.get_by_text('Credential evidence does not grant access or authorize execution.', exact=True)
    expect(note).to_be_visible()
    expect(footer.get_by_role('button', name='Close')).to_be_visible()
    assert (
        slot.get_by_text('Credential evidence does not grant access or authorize execution.', exact=True).count() == 0
    )
    assert modal.locator('input[name="token"],input[name="signature"]').count() == 0
    if state == 'requestable':
        action = slot.get_by_role('button', name='Prepare Evidence')
        expect(action).to_be_visible()
        assert action.evaluate('(el)=>el.getBoundingClientRect().height>=36')
        if width > 640:
            assert action.evaluate(
                "el => Math.abs(el.getBoundingClientRect().y + el.getBoundingClientRect().height/2 - (el.closest('section').querySelector('[role=status]').getBoundingClientRect().y + el.closest('section').querySelector('[role=status]').getBoundingClientRect().height/2)) < 3"
            )
    elif state in ('preparing', 'held', 'unavailable'):
        expect(slot.get_by_role('link', name='Check Status')).to_be_visible()
    elif state == 'access_required':
        action = slot.get_by_role('link', name='Review Access Records')
        expect(action).to_be_visible()
        expect(action).to_have_attribute('hx-boost', 'false')
        line = slot.get_by_text('Review current access records.', exact=True)
        expect(line).to_be_visible()
        if width > 640:
            assert line.evaluate(
                'el => {const r=document.createRange();r.selectNodeContents(el);return r.getClientRects().length === 1}'
            )
    elif state == 'ready':
        expect(slot.get_by_text('6/6', exact=True)).to_be_visible()
        expect(slot.get_by_text('Next Step: Independent Access Review')).to_be_visible()
        metrics = slot.locator('[data-kaori-evidence-ready-summary] > div')
        assert metrics.count() == 2
        boxes = [item.bounding_box() for item in metrics.all()]
        if width > 640:
            assert abs(boxes[0]['y'] - boxes[1]['y']) < 2
            assert abs(boxes[0]['width'] - boxes[1]['width']) < 2
        else:
            assert boxes[1]['y'] >= boxes[0]['y'] + boxes[0]['height']
        assert slot.get_by_role('button', name='Prepare Evidence').count() == 0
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


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
def test_deep_link_and_submission_stay_in_native_modal_with_real_htmx(page, width, height):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    env.globals.update(url_for=lambda *a, **kw: '/credential-evidence', csrf_token=lambda: 'fixture')
    env.filters['user_datetime'] = str
    details = {'connection': {'id': 2, 'name': 'Kubespray Fixture'}}
    dialog = env.get_template('infrastructure_automation/_managed_ssh_evidence_dialog.html').render(
        details=details, credential_evidence_open=True
    )
    content = env.get_template('infrastructure_automation/_managed_ssh_evidence_content.html')
    css = (ROOT / 'app/static/css/output.css').read_text()
    htmx = (ROOT / 'app/static/vendor/htmx/htmx.min.js').read_text()
    js = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    calls = []

    def serve(route):
        req = route.request
        if req.url.endswith('/plans?credential_evidence=1'):
            route.fulfill(
                content_type='text/html',
                body=f'<!doctype html><html><head><style>{css}</style></head><body>{dialog}<script>{htmx}</script><script>{js}</script></body></html>',
            )
        elif req.url.endswith('/credential-evidence'):
            calls.append((req.method, req.headers.get('hx-target')))
            state = 'ready' if any(method == 'POST' for method, _ in calls) else 'requestable'
            route.fulfill(
                content_type='text/html',
                body=content.render(
                    connection_id=2, view={'state': state, 'guard': 'a' * 64, 'expires_at': 'fixture-time'}
                ),
            )
        else:
            route.abort()

    page.route('https://fixture.invalid/**', serve)
    page.goto('https://fixture.invalid/plans?credential_evidence=1')
    modal = page.get_by_role('dialog', name='Prepare Credential Evidence')
    expect(modal).to_be_visible()
    expect(modal.get_by_role('button', name='Prepare Evidence')).to_be_visible()
    modal.get_by_role('button', name='Prepare Evidence').click()
    expect(modal.get_by_text('6/6', exact=True)).to_be_visible()
    assert calls == [
        ('GET', 'automation-managed-ssh-evidence-slot'),
        ('POST', 'automation-managed-ssh-evidence-slot'),
    ]
    assert page.url.endswith('/plans?credential_evidence=1')
    assert modal.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    page.keyboard.press('Escape')
    expect(modal).not_to_be_visible()
