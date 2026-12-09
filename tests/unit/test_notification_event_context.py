"""Characterize notification event context projection and source precedence."""

import pytest

from app.platform_operations.notifications.event_catalog import build_event_context


@pytest.mark.parametrize(
    'event_type,metadata,title,expected_label,expected_detail',
    [
        (
            'authentication',
            {'access_action': 'login', 'authentication_provider': 'OIDC', 'task_id': 'task-1'},
            'User signed in',
            'Background task',
            'Task task-1',
        ),
        (
            'authentication',
            {'authentication_provider': 'OIDC'},
            'User signed in',
            'Authentication provider',
            'OIDC',
        ),
        (
            'cluster_connection_test',
            {},
            'Connection test',
            'Interactive test',
            'KAORI web action',
        ),
        (
            'kubernetes_inventory_sync',
            {},
            'Inventory sync',
            'Inventory worker',
            'Synchronous inventory action',
        ),
        (
            'user_preference',
            {},
            'Preference updated',
            'Preference scope',
            'Authenticated user account',
        ),
    ],
)
def test_event_source_attribution_precedence(event_type, metadata, title, expected_label, expected_detail):
    context = build_event_context(event_type, metadata, title)

    assert context['source_label'] == expected_label
    assert context['source_detail'] == expected_detail


def test_authentication_context_preserves_descriptor_order():
    context = build_event_context(
        'authentication',
        {
            'authentication_provider': 'OIDC',
            'browser': 'Firefox',
            'operating_system': 'Linux',
            'environment': 'Production',
            'cluster_name': 'cluster-1',
        },
        'User signed in',
    )

    assert context['context_items'] == [
        {'label': 'Module', 'value': 'Access', 'tone': 'blue'},
        {'label': 'Action', 'value': 'Sign in', 'tone': 'indigo'},
        {'label': 'Provider', 'value': 'OIDC', 'tone': 'blue'},
        {'label': 'Client', 'value': 'Firefox on Linux', 'tone': 'amber'},
        {'label': 'Environment', 'value': 'Production', 'tone': 'emerald'},
        {'label': 'Cluster', 'value': 'cluster-1', 'tone': 'indigo'},
    ]


def test_cluster_event_does_not_duplicate_target_as_context_item():
    context = build_event_context(
        'cluster_connection_test',
        {'cluster_name': 'cluster-1', 'environment': 'Staging'},
        'Connection test',
    )

    assert context['target_name'] == 'cluster-1'
    assert context['context_items'] == [
        {'label': 'Module', 'value': 'Integrations', 'tone': 'blue'},
        {'label': 'Environment', 'value': 'Staging', 'tone': 'amber'},
    ]
