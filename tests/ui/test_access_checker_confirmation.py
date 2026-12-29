"""Synthetic browser verification of the Access Checker identity handoff."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from playwright.sync_api import expect

from app.infrastructure_automation.host_routes import _checker_registry

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('state', ['confirmation', 'fresh', 'empty', 'unavailable'])
def test_access_checker_one_clear_identity_action(page, width, height, theme, state):
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )

    def url_for(endpoint, **kwargs):
        return '/' + endpoint + ('?' + urlencode(kwargs) if kwargs else '')

    env.globals.update(url_for=url_for, csrf_token=lambda: 'fixture-only')
    env.filters.update(user_datetime=lambda _: '29 Dec 2026 22:25 WIB', environment_name=lambda value, **_: value)
    metadata = (
        []
        if state == 'empty'
        else [
            {
                'id': 'fixture-policy',
                'username': 'maker',
                'revision_number': 1,
                'effective_until': datetime.now(UTC) + timedelta(minutes=10),
            }
        ]
    )
    html = env.get_template('infrastructure_automation/access_checker.html').render(
        connection={'id': 2, 'name': 'Kubespray Fixture'},
        metadata_rows=metadata,
        rows=[],
        fresh=state == 'fresh',
        confirmation_needed=state != 'empty',
        confirm_ref='a' * 64 if state == 'confirmation' else None,
        metadata_registry=_checker_registry(metadata, 'metadata', ('username',), args={}),
        credential_registry=_checker_registry([], 'credential', ('host', 'principal', 'state'), args={}),
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head>'
        f'<body class="bg-surface-page text-content-primary font-sans p-3">{html}</body></html>'
    )
    link = page.get_by_role('link', name='Confirm Identity', exact=True)
    expect(page.get_by_role('heading', name='Access Checker', exact=True)).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    if state == 'confirmation':
        expect(link).to_have_count(1)
        expect(link).to_be_visible()
        expect(link).to_have_attribute(
            'href', '/auth.login?confirm_plan=2&plan_ref=' + 'a' * 64 + '&review_kind=access'
        )
        assert link.evaluate('(el)=>el.getBoundingClientRect().height>=36')
        link.focus()
        expect(link).to_be_focused()
        callout = link.locator('xpath=ancestor::article')
        assert callout.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
        assert page.get_by_role('button', name='Approve Metadata Visibility').count() == 0
    else:
        expect(link).to_have_count(0)
        if state == 'fresh':
            expect(page.get_by_role('button', name='Approve Metadata Visibility')).to_have_count(1)
        elif state == 'empty':
            expect(page.get_by_text('Confirm Identity Required', exact=True)).to_have_count(0)
    assert page.get_by_text('Sign out and sign in again', exact=False).count() == 0
