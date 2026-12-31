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
    assert page.locator('[data-kaori-managed-issuer-action] form').count() == (
        1 if ready or (not pending and not unavailable) else 0
    )


@pytest.mark.parametrize('width,height', [(1440, 900), (1369, 866), (800, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('legacy_display_state', [False, True])
def test_grant_history_bounded_and_accessible(page, width, height, theme, legacy_display_state):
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
    grants = [
        dict(
            id=str(i),
            principal_label=f'Fixture Account {i}',
            permission='Owner',
            state='active' if i == 0 else 'expired',
            display_state='active' if i == 0 else 'expired',
            blocks_request=i == 0,
            revision=i + 1,
            expires_label='29 Dec 2026 09:00 UTC',
            approve=False,
        )
        for i in range(23)
    ]
    grants += [
        dict(
            id=f'checker-{i}',
            principal_label=f'Checker {i}',
            permission='Checker',
            state='draft' if i == 0 else 'expired',
            display_state='draft' if i == 0 else 'expired',
            blocks_request=i == 0,
            revision=i + 1,
            expires_label='29 Dec 2026 09:00 UTC',
            approve=i == 0,
        )
        for i in range(101)
    ]
    if legacy_display_state:
        next(grant for grant in grants if grant['id'] == 'checker-0').pop('display_state')
    grants += [
        dict(
            id='revoker-0',
            principal_label='Revoker 0',
            permission='Revoker',
            state='active',
            display_state='active',
            blocks_request=True,
            revision=1,
            expires_label='29 Dec 2026 09:00 UTC',
            approve=False,
        )
    ]
    html = env.get_template('secrets_pki/issuer_preparation.html').render(
        projection=dict(
            managed_workflow=True,
            managed_controller_state='idle',
            admin=False,
            owner=True,
            checker=False,
            revoker=False,
            state='active',
            revision=8,
            grants=grants,
            challenge=None,
        ),
        deployment_ref='b' * 64,
        form=SimpleNamespace(csrf_token='fixture'),
        fresh=True,
        secure=True,
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body><main class="mx-auto max-w-7xl p-4">{html}</main></body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    page.add_script_tag(path=ROOT / 'app/static/vendor/lucide/lucide.min.js')
    page.evaluate('lucide.createIcons()')
    cards = page.locator('[data-kaori-issuer-role-row]')
    assert cards.count() == 3
    assert cards.locator('[data-kaori-issuer-grant-record]:visible').count() == 3
    if width > 1000:
        heights = cards.evaluate_all('(els) => els.map(el => el.getBoundingClientRect().height)')
        assert max(heights) - min(heights) <= 1
    card = cards.filter(has=page.get_by_role('heading', name='Owner', exact=True))
    assert card.locator('[data-kaori-issuer-grant-record]:visible').count() == 1
    trigger = card.get_by_role('button', name='View Owner Grant History')
    expect(trigger).to_be_visible()
    trigger.click()
    dialog = page.get_by_role('dialog', name='Owner Grant History')
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text('Current & Previous Grants', exact=True)).to_be_visible()
    assert dialog.locator('[data-kaori-grant-action-column]').count() == 0
    if width > 1000:
        expect(dialog.locator('[data-kaori-grant-history-header]:visible')).to_be_visible()
    expect(dialog.get_by_text('1 Current', exact=True)).to_be_visible()
    expect(dialog.get_by_text('22 Previous', exact=True)).to_be_visible()
    first_row = dialog.locator('[data-kaori-grant-history-record]:visible').first
    assert first_row.locator('svg[data-lucide="user-round"]').count() == 1
    assert first_row.locator('svg[data-lucide="calendar-clock"]').count() == 1
    assert dialog.locator('[data-kaori-grant-history-record]:visible').count() == 5
    expect(dialog.get_by_text('Showing 1–5 of 23 Records')).to_be_visible()
    expect(dialog.get_by_role('button', name='Go to page 1')).to_have_attribute('aria-current', 'page')
    dialog.get_by_role('button', name='Go to page 3').click()
    expect(dialog.get_by_text('Showing 11–15 of 23 Records')).to_be_visible()
    dialog.get_by_role('button', name='Go to page 5').click()
    assert dialog.locator('[data-kaori-grant-history-record]:visible').count() == 3
    expect(dialog.get_by_text('Fixture Account 22', exact=True)).to_be_visible()
    expect(dialog.get_by_role('button', name='Next Page')).to_be_disabled()
    assert dialog.evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')
    page.keyboard.press('Escape')
    expect(dialog).not_to_be_visible()
    expect(trigger).to_be_focused()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth + 1')
    checker = cards.filter(has=page.get_by_role('heading', name='Checker', exact=True))
    checker.get_by_role('button', name='View Checker Grant History').click()
    checker_dialog = page.get_by_role('dialog', name='Checker Grant History')
    expect(checker_dialog.get_by_text('Showing 1–5 of 101 Records')).to_be_visible()
    assert checker_dialog.locator('[data-kaori-grant-history-index]:visible').count() <= 5
    assert checker_dialog.locator('[data-kaori-grant-history-record]:visible').count() == 5
    assert checker_dialog.locator('[data-kaori-grant-action-column]').count() >= 1
    action = checker_dialog.locator('form').filter(has=page.get_by_role('button', name='Approve Scoped Grant'))
    expect(action.get_by_role('button')).to_be_visible()
    button = action.get_by_role('button')
    row = checker_dialog.locator('[data-kaori-grant-history-record]:visible').first
    badge = row.get_by_text('Draft', exact=True)
    button_box, badge_box = button.bounding_box(), badge.bounding_box()
    assert button_box and badge_box
    if width >= 768:
        assert button_box['x'] >= badge_box['x'] + badge_box['width'] + 8, (button_box, badge_box)
    else:
        assert button_box['y'] >= badge_box['y'] + badge_box['height'] + 4, (button_box, badge_box)
    button.focus()
    expect(button).to_be_focused()
    assert button.evaluate("(el) => { const r=el.getBoundingClientRect(); return el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)); }")
    assert action.locator('input[name=policy_id]').input_value() == 'checker-0'
    assert action.locator('input[name=operation]').input_value() == 'grant_approve'
    assert action.locator('input[name=revision]').input_value() == '1'
    page.keyboard.press('Escape')
    expect(checker_dialog).not_to_be_visible()

    revoker = cards.filter(has=page.get_by_role('heading', name='Revoker', exact=True))
    revoker.get_by_role('button', name='View Revoker Grant History').click()
    single = page.get_by_role('dialog', name='Revoker Grant History')
    expect(single.get_by_text('1 Record', exact=True)).to_be_visible()
    assert single.locator('[data-kaori-grant-action-column]').count() == 0
    assert single.get_by_role('button', name='Previous Page').count() == 0
    assert single.get_by_role('button', name='Next Page').count() == 0
    page.keyboard.press('Escape')
    expect(single).not_to_be_visible()


@pytest.mark.parametrize('stage', ['active', 'pending', 'unavailable', 'unverified'])
@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_custody_summary_hides_internal_paths_and_reflects_current_state(page, stage, width, height, theme):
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
    projection = (
        None
        if stage == 'unverified'
        else dict(
            managed_workflow=True,
            managed_controller_state='unavailable' if stage == 'unavailable' else 'idle',
            admin=False,
            owner=False,
            checker=False,
            revoker=False,
            state='active' if stage == 'active' else 'expired' if stage == 'unavailable' else 'draft',
            revision=8,
            grants=[],
            challenge=dict(
                digest='a' * 64,
                statement='secret-fixture',
                expires=datetime(2026, 12, 29, 7, tzinfo=UTC),
                proof_delivered=True,
            )
            if stage == 'pending'
            else None,
        )
    )
    html = env.get_template('secrets_pki/issuer_preparation.html').render(
        projection=projection,
        deployment_ref='b' * 64,
        form=SimpleNamespace(csrf_token='fixture'),
        fresh=True,
        secure=True,
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body><main class="mx-auto max-w-7xl p-4">{html}</main></body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    page.add_script_tag(path=ROOT / 'app/static/vendor/lucide/lucide.min.js')
    page.evaluate('lucide.createIcons()')
    summary = page.locator('[data-kaori-issuer-custody-summary]')
    expect(summary).to_be_visible()
    labels = {
        'active': 'Active Revision Recorded',
        'pending': 'Awaiting Review',
        'unavailable': 'Renewal Required',
        'unverified': 'Not Recorded',
    }
    expect(summary.get_by_text(labels[stage], exact=True)).to_be_visible()
    expect(summary.get_by_text('Verified' if stage != 'unverified' else 'Not Verified', exact=True)).to_be_visible()
    if stage == 'unavailable':
        expect(summary.get_by_text('Unavailable', exact=True)).to_be_visible()
    assert not page.get_by_text('/run/kaori/issuer-authority', exact=True).is_visible()
    trigger = page.get_by_role('button', name='View Evidence Details')
    trigger.click()
    modal = page.get_by_role('dialog', name='Public Verification Files')
    expect(modal).to_be_visible()
    expect(modal.get_by_text('/run/kaori/issuer-authority', exact=True)).to_be_visible()
    expect(modal.get_by_text('3 File Types', exact=True)).to_be_visible()
    assert modal.locator('svg[data-lucide="folder-lock"]').count() == 1
    assert modal.locator('[data-kaori-issuer-custody-file] svg[data-lucide="file-code-2"]').count() == 3
    assert modal.evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')
    assert modal.locator('[data-kaori-issuer-custody-file]').evaluate_all(
        '(rows) => rows.every(row => row.scrollWidth <= row.clientWidth + 1)'
    )
    page.keyboard.press('Escape')
    expect(modal).not_to_be_visible()
    expect(trigger).to_be_focused()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth+1')
