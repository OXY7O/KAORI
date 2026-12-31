"""Actual Violet modal browser layout for bounded prospective Network Readiness."""

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_network_readiness_modal_bounded_read_only(page, width, height, theme):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=select_autoescape())
    wrapper = env.from_string(
        """{% import 'integrations/components/_record_detail_modal.html' as modal %}
        {% call modal.render('network-preview','network-preview','Committed Evidence','Remote Preflight Review',
        'Review current technical readiness and recorded evidence.', icon='server-cog',
        footer_text='Read-only review. No host execution or cluster mutation.', size='standard', auto_open=true,
        cycle_focus=true) %}
        {% include 'infrastructure_automation/_network_readiness.html' %}
        {% endcall %}"""
    )
    hosts = ('control-plane-development-01', 'worker-development-01', 'worker-development-02')
    ips = ('192.168.174.104', '192.168.174.105', '192.168.174.106')
    groups = [
        dict(
            purpose=purpose,
            destination=hosts[dest],
            destination_address=ips[dest],
            protocol=protocol,
            port=port,
            sources=[dict(name=hosts[i], address=ips[i] + '/32') for i in sources],
        )
        for purpose, dest, protocol, port, sources in (
            ('Kubernetes API', 0, 'TCP', 6443, [1, 2]),
            ('Kubelet', 1, 'TCP', 10250, [0]),
            ('Kubelet', 2, 'TCP', 10250, [0]),
            ('Calico VXLAN', 0, 'UDP', 4789, [1, 2]),
            ('Calico VXLAN', 1, 'UDP', 4789, [0, 2]),
            ('Calico VXLAN', 2, 'UDP', 4789, [0, 1]),
        )
    ]
    html = wrapper.render(network_readiness=dict(path_count=10, rule_group_count=6, groups=groups))
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head>'
        f'<body class="bg-surface-page text-content-primary font-sans p-3">{html}</body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    dialog = page.get_by_role('dialog', name='Remote Preflight Review')
    expect(dialog).to_be_visible()
    card = dialog.locator('[data-kaori-network-readiness]')
    expect(card.get_by_role('heading', name='Network Readiness')).to_be_visible()
    expect(card.get_by_text('Policy Evidence Required', exact=True)).to_be_visible()
    expect(card.locator('[data-kaori-network-rule-group]')).to_have_count(6)
    expect(card.locator('button,form,input,[hx-post]')).to_have_count(0)
    region = card.get_by_role('region', name='Required inbound peer rule groups')
    box = dialog.bounding_box()
    assert box and box['width'] <= width and box['height'] <= height
    for node in (card, region):
        assert node.evaluate('(n) => n.scrollWidth <= n.clientWidth + 1')
    assert region.evaluate('(n) => n.clientHeight') <= (288 if width == 390 else 384)
    if width != 390:
        assert region.evaluate('(n) => n.scrollHeight <= n.clientHeight + 1')
    region.focus()
    expect(region).to_be_focused()
    if width == 390:
        assert region.evaluate('(n) => n.scrollHeight > n.clientHeight')
        region.press('End')
        page.wait_for_function('(n) => n.scrollTop > 0', arg=region.element_handle(), timeout=2000)
    page.keyboard.press('Escape')
    expect(dialog).not_to_be_visible()
