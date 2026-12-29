"""Real Chromium rendering of the managed issuer card, with synthetic metadata only."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from playwright.sync_api import Page, expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    'stage', ['owner-renewal', 'owner-waiting', 'checker-waiting', 'checker-ready', 'owner-unavailable']
)
@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_managed_issuer_card_real_browser(page: Page, stage: str, width: int, height: int, theme: str):
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )
    env.globals['url_for'] = lambda endpoint, **kwargs: '/' + endpoint
    env.filters['environment_name'] = lambda value, **kwargs: value
    owner = stage.startswith('owner')
    ready = stage == 'checker-ready'
    pending = stage not in ('owner-renewal', 'owner-unavailable')
    role = 'Owner' if owner else 'Checker'
    challenge = (
        {
            'digest': 'a' * 64,
            'statement': 'fixture-private-statement',
            'expires': datetime(2026, 12, 29, 7, tzinfo=UTC),
            'proof_delivered': ready,
        }
        if pending
        else None
    )
    markup = env.get_template('secrets_pki/issuer_preparation.html').render(
        projection={
            'managed_workflow': True,
            'managed_controller_state': 'unavailable' if stage == 'owner-unavailable' else 'idle',
            'admin': False,
            'owner': owner,
            'checker': not owner,
            'revoker': False,
            'state': 'draft' if pending else 'expired',
            'revision': 3,
            'grants': [
                {
                    'id': role,
                    'principal': 1 if owner else 2,
                    'principal_label': 'Fixture Owner' if owner else 'Fixture Checker',
                    'permission': role,
                    'state': 'active',
                    'display_state': 'active',
                    'blocks_request': True,
                    'revision': 3,
                    'expires_label': '29 Dec 2026 09:00 UTC',
                    'approve': False,
                }
            ],
            'challenge': challenge,
        },
        deployment_ref='b' * 64,
        form=SimpleNamespace(csrf_token='fixture'),
        fresh=True,
        secure=True,
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body class="bg-surface-page text-content-primary font-sans"><main class="mx-auto max-w-7xl p-4">{markup}</main></body></html>'
    )
    card = page.locator('[data-kaori-managed-issuer-action]')
    expect(card).to_be_visible()
    assert card.count() == 1
    assert page.locator('input[name="inspection_token"],input[name="signature"]').count() == 0
    assert 'fixture-private-statement' not in page.content()
    unavailable = stage == 'owner-unavailable'
    if unavailable:
        expect(card.get_by_text('Evidence Preparation Unavailable')).to_be_visible()
        assert card.get_by_role('button', name='Request Renewal').count() == 0
    label = (
        'Check Status'
        if unavailable
        else 'Request Renewal'
        if not pending
        else 'Approve Issuer'
        if ready
        else 'Check Status'
    )
    action = card.get_by_role('button' if (not pending or ready) and not unavailable else 'link', name=label)
    expect(action).to_be_visible()
    action.focus()
    expect(action).to_be_focused()
    assert card.evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth + 1')
    assert action.evaluate('(el) => el.getBoundingClientRect().height >= 36')
    assert page.locator('[data-kaori-managed-issuer-action] form').count() == (1 if ready or (not pending and not unavailable) else 0)
