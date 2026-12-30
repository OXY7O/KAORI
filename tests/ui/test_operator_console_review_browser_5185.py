"""Browser qualification of the one-card Development console modal."""

from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from playwright.sync_api import expect

from app.infrastructure_automation.host_routes import _checker_registry

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize(
    'state,fresh',
    [
        ('ready', True),
        ('ready', False),
        ('renewable', True),
        ('renewable', False),
        ('awaiting_custody', True),
        ('review_required', True),
    ],
)
def test_operator_console_modal_is_bounded_non_authorizing(page, width, height, theme, state, fresh):
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )
    env.globals.update(url_for=lambda endpoint, **_: '/' + endpoint, csrf_token=lambda: 'fixture')
    env.filters.update(user_datetime=lambda _: 'fixture', environment_name=lambda value, **_: value)
    data = dict(
        state=state,
        batch_ref='a' * 64,
        request_ref='b' * 64,
        rows=[
            dict(host=host, assignment_id=i + 1, revision=3)
            for i, host in enumerate(('k8s-master-01', 'k8s-worker-01', 'k8s-worker-02'))
        ],
    )
    html = env.get_template('infrastructure_automation/access_checker.html').render(
        connection={'id': 2, 'name': 'Fixture'},
        metadata_rows=[],
        rows=[],
        fresh=fresh,
        console_review=data,
        confirmation_needed=not fresh,
        confirm_ref='c' * 64 if not fresh else None,
        metadata_registry=_checker_registry([], 'metadata', ('username',), args={}),
        credential_registry=_checker_registry([], 'credential', ('host', 'principal', 'state'), args={}),
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body class="bg-surface-page text-content-primary font-sans p-3">{html}</body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    label = 'Renew Console Evidence' if state == 'renewable' else 'Review Console Evidence'
    opener = page.get_by_role('button', name=label, exact=True)
    if state in ('ready', 'renewable') and fresh:
        expect(opener).to_have_count(1)
        assert {'min-h-8', 'bg-surface-card', 'border-outline-default'} <= set(opener.get_attribute('class').split())
        dialog = page.locator('#operator-console-observation')
        expect(dialog).to_have_count(1)
        opener.click()
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role('heading', name=label, exact=True)).to_be_visible()
        expect(dialog.locator('input[name^="observed_"]')).to_have_count(3)
        submit = dialog.get_by_role('button', name='Record Observations')
        expect(submit).to_be_visible()
        expect(
            dialog.locator('[data-kaori-console-observation-card]').get_by_role('button', name='Record Observations')
        ).to_be_visible()
        expect(dialog.locator('footer').get_by_role('button', name='Record Observations')).to_have_count(0)
        expect(dialog.locator('footer').get_by_role('button', name='Close', exact=True)).to_be_visible()
        assert submit.evaluate('(button)=>button.form&&button.form.contains(button)')

        assert dialog.locator('input[name="confirm_observation"]').get_attribute('required') is not None
        label = dialog.locator('label:has(input[name="confirm_observation"]) span')
        expect(label).to_contain_text('I independently observed these host keys.')
        if width > 640:
            assert label.evaluate(
                """el => {const r=document.createRange();r.selectNodeContents(el);return r.getClientRects().length === 1}"""
            )
        assert dialog.locator('input[name="operation"]').count() == 0
        assert dialog.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
        for row in dialog.locator('input[name^="observed_"]').all():
            assert row.evaluate('(e)=>e.getBoundingClientRect().width>100')
        box = dialog.bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
        assert box['y'] >= 0 and box['y'] + box['height'] <= height + 1
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(dialog).not_to_be_visible()
        opener.click()
        expect(dialog).to_be_visible()
        page.keyboard.press('Escape')
        expect(dialog).not_to_be_visible()
    else:
        expect(opener).to_have_count(0)
        assert page.locator('#operator-console-observation').count() == 0
        if state == 'awaiting_custody':
            expect(page.get_by_text('Awaiting Custody Review', exact=True)).to_be_visible()
        if state == 'review_required':
            expect(page.get_by_text('Console Review Required', exact=True)).to_be_visible()
    assert page.get_by_role('button', name='Publish Console Evidence').count() == 0
