"""Synthetic browser verification of the Access Checker identity handoff."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from playwright.sync_api import expect

from app.infrastructure_automation.host_routes import _checker_registry

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('state', ['confirmation', 'fresh', 'empty', 'unavailable', 'many', 'filtered'])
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
    if state in ('many', 'filtered'):
        metadata = [
            dict(metadata[0], id=f'fixture-{i}', username=f'maker-{i}') for i in range(8 if state == 'many' else 3)
        ]
    html = env.get_template('infrastructure_automation/access_checker.html').render(
        connection={'id': 2, 'name': 'Kubespray Fixture'},
        metadata_rows=metadata,
        rows=[],
        fresh=state in ('fresh', 'many', 'filtered'),
        confirmation_needed=state != 'empty',
        confirm_ref='a' * 64 if state == 'confirmation' else None,
        metadata_registry=_checker_registry(
            metadata, 'metadata', ('username',), args={'metadata_q': 'no-match'} if state == 'filtered' else {}
        ),
        credential_registry=_checker_registry(
            [],
            'credential',
            ('host', 'principal', 'state'),
            args={'credential_q': 'worker', 'credential_state': 'draft', 'credential_per_page': 10}
            if state == 'filtered'
            else {},
        ),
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
    guide = page.locator('[data-kaori-independent-review-guide]')
    expect(guide).to_be_visible()
    assert guide.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    queue = guide.locator('#checker-metadata-registry')
    expect(guide.get_by_role('link', name='Credential & SSH Trust Review')).to_have_attribute('href', '#checker-credential-registry')
    if state == 'empty':
        expect(queue.locator('[data-kaori-metadata-empty]')).to_be_visible()
        assert queue.locator('table,form,nav').count() == 0
        assert queue.bounding_box()['height'] < (230 if width < 640 else 180)
        title = queue.get_by_text('No Metadata Requests', exact=True)
        tip = queue.get_by_role('button', name='Open guide: OpenBao Metadata Review')
        expect(tip).to_have_count(1)
        expect(title.locator('..').get_by_role('button', name='Open guide: OpenBao Metadata Review')).to_have_count(1)
        title_box, tip_box = title.bounding_box(), tip.bounding_box()
        assert tip_box['x'] <= title_box['x'] + title_box['width'] + 16
        assert tip_box['y'] < title_box['y'] + title_box['height'] + 32
    elif state in ('many', 'filtered'):
        expect(queue.locator('[data-kaori-metadata-review-table]')).to_be_visible()
        expect(queue.get_by_role('searchbox')).to_be_visible()
        assert queue.get_by_role('button', name='Approve Metadata Visibility').count() == (5 if state == 'many' else 0)
    else:
        expect(queue.locator('[data-kaori-metadata-compact-list]')).to_be_visible()
        assert queue.locator('table,nav').count() == 0
    assert page.get_by_text('Sign out and sign in again', exact=False).count() == 0

    credentials = page.locator('#checker-credential-registry')
    if state == 'filtered':
        metadata_clear = queue.get_by_role('link', name='Clear Filters', exact=True)
        credential_clear = credentials.get_by_role('link', name='Clear Filters', exact=True)
        for clear, registry in (
            (metadata_clear, 'checker-metadata-registry'),
            (credential_clear, 'checker-credential-registry'),
        ):
            expect(clear).to_be_visible()
            expect(clear).to_have_attribute('data-kaori-canonical-registry-clear', registry)
        m = parse_qs(urlsplit(metadata_clear.get_attribute('href')).query)
        c = parse_qs(urlsplit(credential_clear.get_attribute('href')).query)
        assert m == {
            'connection_id': ['2'],
            'credential_q': ['worker'],
            'credential_state': ['draft'],
            'credential_page': ['1'],
            'credential_per_page': ['10'],
            'metadata_page': ['1'],
            'metadata_per_page': ['5'],
        }
        assert c == {
            'connection_id': ['2'],
            'metadata_q': ['no-match'],
            'metadata_page': ['1'],
            'metadata_per_page': ['5'],
            'credential_page': ['1'],
            'credential_per_page': ['10'],
        }
    else:
        assert queue.get_by_role('link', name='Clear Filters', exact=True).count() == 0
        assert credentials.get_by_role('link', name='Clear Filters', exact=True).count() == 0
