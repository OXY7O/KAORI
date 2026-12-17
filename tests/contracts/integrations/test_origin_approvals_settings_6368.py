"""Navigation relocation preserves the exact-origin decision route and dual access."""

from types import SimpleNamespace

import pytest

from app.common import workspace_navigation


@pytest.mark.parametrize(
    ('permissions', 'visible'),
    [
        (set(), False),
        ({'integrations.manage'}, False),
        ({'system.manage'}, False),
        ({'integrations.manage', 'system.manage'}, True),
    ],
)
def test_origin_approvals_requires_both_permissions_in_canonical_navigation(monkeypatch, permissions, visible):
    monkeypatch.setattr(workspace_navigation, 'url_for', lambda endpoint, **_values: f'/{endpoint}')
    actor = SimpleNamespace(is_authenticated=True, has_permission=permissions.__contains__)
    sections = workspace_navigation.build_sidebar_navigation('integrations.origin_approvals', actor)
    workspaces = {item['key']: item for section in sections for item in section['items']}
    settings = workspaces['settings']
    matches = [
        (item['key'], child)
        for item in workspaces.values()
        for child in item['children']
        if child['href'] == '/integrations.origin_approvals'
    ]
    assert len(matches) == int(visible)
    if visible:
        assert settings['active']
        assert matches[0][0] == 'settings'
        assert matches[0][1]['active']
        assert matches[0][1]['label'] == 'Integration Security'
        assert not workspaces['integrations']['active']
    assert {child['label'] for child in settings['children']} >= {'General', 'Account'}
