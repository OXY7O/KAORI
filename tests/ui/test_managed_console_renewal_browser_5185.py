"""Synthetic browser QA for paginated managed console renewal status."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from playwright.sync_api import expect

from app.infrastructure_automation.host_routes import _checker_registry

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize(
    'state,label',
    [
        ('awaiting_evidence', 'Awaiting Independent Evidence'),
        ('evidence_available', 'Evidence Available'),
        ('review_required', 'Renewal Review Required'),
    ],
)
def test_renewal_status_is_bounded_and_cannot_approve(page, width, height, theme, state, label):
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )
    env.globals.update(url_for=lambda endpoint, **kw: '/' + endpoint, csrf_token=lambda: 'fixture')
    env.filters.update(user_datetime=lambda _: 'fixture-time', environment_name=lambda value, **_: value)
    rows = [
        dict(
            host=f'node-{i}',
            principal='maker',
            assignment_id=i + 1,
            state='trust_only',
            revision=0,
            expires=None,
            trust_revision=2,
            trust_available=True,
            trust_expired=False,
            trust_expires=None,
            renewal_status=state,
            renewal_expires=datetime.now(UTC) + timedelta(minutes=10),
            approval_ready=False,
            trust_ready=False,
            renewal_ready=False,
        )
        for i in range(7)
    ]
    html = env.get_template('infrastructure_automation/access_checker.html').render(
        connection={'id': 2, 'name': 'Fixture'},
        metadata_rows=[],
        rows=rows,
        fresh=True,
        form={'csrf_token': 'fixture'},
        metadata_registry=_checker_registry([], 'metadata', ('username',), args={}),
        credential_registry=_checker_registry(rows, 'credential', ('host', 'principal', 'state'), args={}),
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body class="bg-surface-page text-content-primary font-sans p-3">{html}</body></html>'
    )
    table = page.locator('#checker-credential-registry')
    expect(table).to_be_visible()
    expect(table.get_by_text(label, exact=True)).to_have_count(5)
    assert table.locator('button[data-dialog-target^="expired-console-renewal"]').count() == 0
    assert table.locator('input[name="operation"][value="trust"]').count() == 0
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    assert table.locator('nav').count() == 1
