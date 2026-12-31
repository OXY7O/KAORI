"""Chromium qualification of the exact Full Preflight batch modal."""

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('ready', [True, False])
@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_combined_batch_modal(page, ready, width, height, theme):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    env.globals.update(url_for=lambda *a, **kw: '/batch', csrf_token=lambda: 'fixture')
    env.filters.update(environment_name=lambda value, **_: value, user_datetime=str)
    rows = [
        dict(
            name=f'node-{n}',
            role='control_plane' if n == 1 else 'worker',
            local_grant='No Current Record' if ready else 'Active Record',
            combined_grant='No Current Record' if ready else 'Draft Recorded',
        )
        for n in (1, 2, 3)
    ]
    html = env.get_template('infrastructure_automation/_combined_credential_batch_dialog.html').render(
        details={'connection': {'id': 2}},
        pilot_access={'rows': rows, 'combined_batch_guard': 'a' * 64 if ready else None},
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body><button data-kaori-dialog-open data-dialog-target="automation-combined-credential-batch-dialog">Prepare Access Batch</button>{html}</body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    opener = page.get_by_role('button', name='Prepare Access Batch', exact=True)
    opener.click()
    dialog = page.get_by_role('dialog')
    expect(dialog).to_be_visible()
    expect(dialog.locator('[data-kaori-batch-overview]')).to_be_visible()
    assert dialog.locator('[data-kaori-batch-row]:visible').count() == 3
    if width > 640:
        expect(dialog.locator('[data-kaori-batch-column-header]')).to_be_visible()
        assert (
            dialog.get_by_text('Local Credential', exact=True).evaluate_all(
                '(els) => els.filter(e=>e.getClientRects().length).length'
            )
            == 1
        )
    else:
        expect(dialog.locator('[data-kaori-batch-column-header]')).not_to_be_visible()
    for row in rows:
        expect(dialog.get_by_text(row['name'], exact=True)).to_be_visible()
    assert dialog.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    box = dialog.bounding_box()
    assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
    assert box['y'] >= 0 and box['y'] + box['height'] <= height + 1
    assert dialog.locator('input[name=token],input[name=signature]').count() == 0
    footer = dialog.locator('footer')
    assert footer.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert footer.get_by_role('button', name='Close', exact=True).evaluate('(el)=>el.getBoundingClientRect().height>=40')
    if ready:
        expect(dialog.get_by_role('button', name='Request Six Drafts')).to_be_visible()
        expect(dialog.locator('input[name=guard]')).to_have_value('a' * 64)
    else:
        expect(dialog.get_by_role('button', name='Request Six Drafts')).to_have_count(0)
        expect(dialog.get_by_text('A new batch requires', exact=False)).to_be_visible()
    page.keyboard.press('Escape')
    expect(dialog).not_to_be_visible()
    expect(opener).to_be_focused()
