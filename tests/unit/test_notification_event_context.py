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


@pytest.mark.parametrize(
    ('event_type', 'metadata', 'message', 'expected_type', 'expected_name'),
    [
        ('automation_host_registered', {'host_name': 'control-01'}, '', 'Linux Host', 'control-01'),
        ('automation_host_registered', {'host_id': 'host-17'}, '', 'Linux Host', 'Host name not recorded'),
        (
            'kubernetes_capability_validation_queued',
            {'cluster_name': 'Kubernetes X300'},
            '',
            'Kubernetes Cluster',
            'Kubernetes X300',
        ),
        (
            'kubernetes_capability_validation_queued',
            {'cluster_id': 'cluster-17'},
            'KAORI queued full capability validation for Kubernetes X300.',
            'Kubernetes Cluster',
            'Kubernetes X300',
        ),
        (
            'kubernetes_capability_validation_queued',
            {'cluster_id': 'cluster-17'},
            'Unrecognized historical message.',
            'Kubernetes Cluster',
            'Cluster name not recorded',
        ),
        (
            'container_orchestrator_full_validation_completed',
            {'instance_name': 'Kubernetes X300 Kubernetes API'},
            '',
            'Kubernetes Connection',
            'Kubernetes X300 Kubernetes API',
        ),
    ],
)
def test_resource_target_uses_recorded_identity_not_event_title(
    event_type, metadata, message, expected_type, expected_name
):
    context = build_event_context(event_type, metadata, 'Repeated event title', recorded_message=message)
    assert context['target_type'] == expected_type
    assert context['target_name'] == expected_name


@pytest.mark.parametrize(
    ('title', 'expected'),
    [
        ('Ssh import review approved', 'SSH Import Review Approved'),
        ('OpenBao deployment receipt verified', 'OpenBao Deployment Receipt Verified'),
        ('inventory review superseded', 'Inventory Review Superseded'),
        ('ssh and MFA checks', 'SSH And MFA Checks'),
        ('Openbao TLS and API readiness', 'OpenBao TLS And API Readiness'),
    ],
)
def test_notification_title_case_preserves_product_names_and_acronyms(title, expected):
    from app.platform_operations.notifications.normalization import standardize_activity_title

    assert standardize_activity_title(title) == expected
    assert standardize_activity_title(expected) == expected
