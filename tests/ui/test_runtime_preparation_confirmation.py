"""Chromium checks for the exact scoped Runtime Preparation modal, synthetic only."""

import json
from pathlib import Path
from urllib.parse import urlencode

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from markupsafe import Markup
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('state', ['request', 'acknowledge', 'withdraw', 'blocked', 'fresh', 'changed'])
def test_runtime_preparation_confirmation_modal(page, width, height, theme, state):
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )

    def url_for(endpoint, **params):
        return '/' + endpoint + ('?' + urlencode({k: v for k, v in params.items() if v is not None}) if params else '')

    env.globals.update(url_for=url_for)
    env.filters['user_datetime'] = lambda _: '29 Dec 2026 22:25 WIB'
    fresh = state in ('fresh', 'changed')
    stage = {
        'request': 'request_ready',
        'acknowledge': 'super_review_required',
        'withdraw': 'authority_handoff_ready',
        'blocked': 'access_preparation_required',
        'fresh': 'request_ready',
        'changed': 'request_ready',
    }[state]
    request = (
        {'request_fingerprint': 'b' * 64, 'expires_at': 'fixture'} if state in ('acknowledge', 'withdraw') else None
    )
    posture = {
        'status': stage,
        'request': request,
        'retry_after': None,
        'selection': 'a' * 64 if stage == 'request_ready' else None,
        'may_ack': state == 'acknowledge',
        'withdrawal': 'c' * 64 if state == 'withdraw' else None,
        'handoff': {
            'request': {'connection_id': 2, 'execution_authorized': False},
            'acknowledgement': {'status': 'acknowledged_pending_external_admission', 'execution_authorized': False},
        }
        if state == 'withdraw'
        else None,
    }
    dialog = env.get_template('infrastructure_automation/_runtime_preparation_dialog.html').render(
        details={'connection': {'id': 2, 'name': 'Kubespray Fixture'}},
        runtime_review_open=False,
    )
    content = env.get_template('infrastructure_automation/runtime_preparation.html').render(
        connection_id=2,
        connection_name='Kubespray Fixture',
        posture=posture,
        fresh=fresh,
        confirm_ref='e' * 64 if not fresh and state != 'blocked' else None,
        review_changed=state == 'changed',
        form={'csrf_token': Markup('<input name="csrf_token" value="fixture">')},
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head>'
        f'<body class="bg-surface-page text-content-primary font-sans"><button data-kaori-dialog-open '
        f'data-dialog-target="automation-runtime-preparation-dialog">Open Runtime Preparation</button>{dialog}</body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    opener = page.get_by_role('button', name='Open Runtime Preparation')
    opener.click()
    modal = page.get_by_role('dialog')
    expect(modal).to_be_visible()
    slot = modal.locator('#automation-runtime-preparation-slot')
    slot.evaluate(
        """(el, html) => {
        const template = document.createElement('template');
        template.innerHTML = html;
        el.replaceChildren(template.content.querySelector('[data-kaori-runtime-preparation-content]'));
    }""",
        content,
    )
    expect(modal.get_by_role('heading', name='Runtime Preparation', exact=True)).to_be_focused()
    assert modal.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert slot.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    assert modal.get_by_role('heading', name='Runtime Preparation', exact=True).count() == 1
    link = modal.get_by_role('link', name='Confirm Identity', exact=True)
    if state in ('request', 'acknowledge', 'withdraw'):
        expect(link).to_have_count(1)
        expect(link).to_be_visible()
        expect(link).to_have_attribute(
            'href', '/auth.login?confirm_plan=2&plan_ref=' + 'e' * 64 + '&review_kind=runtime'
        )
        assert link.evaluate('(el)=>el.closest("[hx-boost]").getAttribute("hx-boost")==="false"')
        assert link.evaluate('(el)=>el.getBoundingClientRect().height>=36')
        copy = modal.get_by_text('Confirm without signing out or recording a decision.', exact=True)
        expect(copy).to_be_visible()
        if width > 640:
            assert copy.evaluate(
                'el => {const r=document.createRange();r.selectNodeContents(el);return r.getClientRects().length === 1}'
            )
        link.focus()
        expect(link).to_be_focused()
        assert modal.locator('form').count() == 0
    else:
        expect(link).to_have_count(0)
        if fresh:
            expect(modal.get_by_role('button', name='Request Runtime Review')).to_be_visible()
        elif state == 'blocked':
            expect(modal.get_by_role('link', name='Review Access Evidence')).to_be_visible()
            expect(modal.get_by_text('Confirm Identity Required', exact=True)).to_have_count(0)
        if state == 'changed':
            expect(modal.get_by_text('Review Changed', exact=True)).to_be_visible()
    if state == 'withdraw':
        assert modal.locator('textarea').count() == 0
        source = modal.locator('[data-kaori-copy-source]')
        expect(source).to_be_hidden()
        page.add_script_tag(path=ROOT / 'app/static/js/clipboard.js')
        with page.expect_download() as downloaded:
            modal.get_by_role('button', name='Download Evidence').click()
        assert json.loads(Path(downloaded.value.path()).read_text()) == posture['handoff']
    else:
        expect(modal.get_by_role('button', name='Download Evidence')).to_have_count(0)
    assert modal.get_by_text('Sign in again', exact=False).count() == 0
    assert modal.locator('input[name="worker_identity"],input[name="token"],input[name="signature"]').count() == 0
    page.keyboard.press('Escape')
    expect(modal).not_to_be_visible()
    expect(opener).to_be_focused()
