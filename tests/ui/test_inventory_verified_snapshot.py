"""Browser QA for the already verified historical inventory snapshot."""

from pathlib import Path
from urllib.parse import urlencode

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_verified_inventory_shows_no_duplicate_review_or_publication(page, width, height, theme):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    env.globals.update(
        url_for=lambda endpoint, **kw: '/' + endpoint + '?' + urlencode(kw), csrf_token=lambda: 'fixture'
    )
    content = env.get_template('infrastructure_automation/_inventory_check_content.html').render(
        connection_id=2,
        inventory_check_modal=True,
        pod_cidr='10.233.64.0/18',
        service_cidr='10.233.0.0/18',
        preview={'control_planes': 1, 'workers': 2},
        review_status='verified',
        review_snapshot='a' * 64,
        review_sign_in_required=True,
        decision_request=None,
    )
    status = env.get_template('infrastructure_automation/_inventory_publication_status.html').render(
        connection_id=2,
        review_status='verified',
        receipt_state='historical_aligned',
        parser_verified=True,
        reviewed_snapshot_needs_publish=False,
        publish_review_id=None,
        publisher_status=None,
        parser_fingerprint=None,
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head>'
        f'<body class="bg-surface-page text-content-primary font-sans"><main class="p-4 space-y-4">{content}{status}</main></body></html>'
    )
    expect(page.get_by_text('Inventory Published and Verified.', exact=False)).to_be_visible()
    expect(page.get_by_role('button', name='Request Inventory Review')).to_have_count(0)
    expect(page.get_by_role('button', name='Publish Inventory')).to_have_count(0)
    expect(page.get_by_role('button', name='Verify Ansible Inventory')).to_have_count(0)
    expect(page.get_by_role('button', name='Open Publication Status')).to_be_visible()
    expect(page.get_by_text('Verified Snapshot', exact=True)).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    assert page.get_by_text('sign in again', exact=False).count() == 0
