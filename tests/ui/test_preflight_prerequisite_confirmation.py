"""Browser checks for scoped prerequisite controls; no actual diagnostic or worker."""

from pathlib import Path
from urllib.parse import urlencode

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('state', ['fresh-source', 'fresh-enabled', 'stale', 'changed', 'unavailable'])
def test_preflight_prerequisite_controls(page, width, height, theme, state):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)

    def url_for(endpoint, **params):
        anchor = params.pop('_anchor', None)
        query = urlencode({k: v for k, v in params.items() if v is not None})
        return '/' + endpoint + ('?' + query if query else '') + ('#' + anchor if anchor else '')

    env.globals.update(url_for=url_for, csrf_token=lambda: 'fixture')
    controls = env.get_template('infrastructure_automation/_preflight_prerequisite_controls.html').render(
        details={
            'connection': {'id': 2},
            'preflight_ui': {
                'fresh': state.startswith('fresh') or state == 'changed',
                'can_review': state == 'fresh-enabled',
                'confirm_ref': 'e' * 64 if state == 'stale' else None,
                'review_changed': state == 'changed',
            },
        }
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head>'
        f'<body class="bg-surface-page text-content-primary font-sans"><main class="p-4">{controls}</main></body></html>'
    )
    card = page.locator('#automation-preflight-prerequisites')
    expect(card).to_have_count(1)
    assert card.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    identity = card.get_by_role('link', name='Confirm Identity')
    if state == 'stale':
        expect(identity).to_have_count(1)
        expect(identity).to_be_visible()
        expect(identity).to_have_attribute(
            'href', '/auth.login?confirm_plan=2&plan_ref=' + 'e' * 64 + '&review_kind=prerequisites'
        )
        assert identity.evaluate('(el)=>el.closest("[hx-boost]").getAttribute("hx-boost")==="false"')
        assert identity.evaluate('(el)=>el.getBoundingClientRect().height>=36')
        identity.focus()
        expect(identity).to_be_focused()
        assert card.locator('form').count() == 0
    elif state.startswith('fresh'):
        expect(card.get_by_role('button', name='Check Prerequisites')).to_be_visible()
        expect(card.get_by_role('button', name='Queue Evidence Review')).to_have_count(int(state == 'fresh-enabled'))
        expect(identity).to_have_count(0)
    else:
        expect(identity).to_have_count(0)
        assert card.locator('form').count() == 0
        if state == 'changed':
            expect(card.get_by_role('link', name='Check Current Prerequisites')).to_be_visible()
        else:
            expect(card.get_by_text('Identity confirmation is unavailable for this connection.')).to_be_visible()
    assert 'Sign in again' not in card.inner_text()
    assert card.locator('input[name="token"],input[name="password"],input[name="worker_identity"]').count() == 0
