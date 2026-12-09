"""Guide label only on approved title-level KAORI Info Tips (#1680)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = ROOT / 'app' / 'templates'

TITLE_GUIDE_TEMPLATES = (
    *(
        f'kubernetes/inventory/{resource}/partials/_table_card.html'
        for resource in (
            'configuration',
            'ingresses',
            'namespaces',
            'nodes',
            'pods',
            'services',
            'storage',
            'workloads',
        )
    ),
    'kubernetes/inventory/overview/partials/_resources_by_cluster.html',
    'kubernetes/inventory/topology/partials/_workspace.html',
    'kubernetes/governance/tls_certificates/partials/_table.html',
    'storage/object_storage/inventory/systems/partials/_table_card.html',
    'storage/object_storage/inventory/buckets/partials/_table_card.html',
    'artifact_registry/partials/_inventory_workspace.html',
    'access/activity_audit/partials/_activity_table_card.html',
    'access/activity_audit/partials/_administrative_evidence.html',
    'access/permissions/partials/_registry.html',
    'access/permissions/partials/_coverage.html',
    'access/roles/partials/_registry.html',
    'access/authentication_security/partials/_page_content.html',
    'access/users/partials/_directory.html',
    'access/identity_providers/form.html',
    'access/identity_providers/partials/_registry.html',
    'access/identity_providers/partials/_directory_provisioning_strip.html',
    'access/identity_providers/partials/_sso_configuration.html',
    'access/identity_providers/partials/_ldap_configuration.html',
    'artifact_registry/partials/_security_workspace.html',
    'integrations/partials/_domain_workspace.html',
    'integrations/overview.html',
    'integrations/delivery/notification_channels/index.html',
    'integrations/delivery/notification_channels/partials/_channels_workspace.html',
    'platform_operations/data_lifecycle/partials/_domain_workspace.html',
    'platform_operations/data_lifecycle/partials/_history.html',
    'platform_operations/data_lifecycle/partials/_storage.html',
    'kubernetes/tenant/partials/_tenant_discovery.html',
    'kubernetes/tenant/partials/_tenant_form.html',
    'kubernetes/tenant/partials/_tenant_memberships_workspace.html',
    'kubernetes/tenant/partials/_tenant_access_grants_workspace.html',
    'kubernetes/tenant/partials/_tenant_credentials_workspace.html',
    'kubernetes/tenant/partials/_namespace_access_registry.html',
    'kubernetes/tenant/partials/_namespace_form.html',
    'kubernetes/tenant/partials/_capacity_decisions.html',
    'kubernetes/tenant/partials/_capacity_governance.html',
    'kubernetes/tenant/partials/_allocation_change.html',
    'kubernetes/tenant/partials/_allocation_cutover.html',
    'kubernetes/tenant/partials/_capsule_shared_allocation_cutover.html',
    'kubernetes/tenant/partials/_capsule_tenant_quota_cutover.html',
    'kubernetes/tenant/partials/_resource_profile_form.html',
    'kubernetes/tenant/partials/_resource_profile_advanced_controls.html',
    'kubernetes/tenant/partials/_tenant_registry.html',
    'kubernetes/tenant/partials/_group_registry.html',
    'kubernetes/tenant/partials/_membership_registry.html',
    'integrations/source_control/github/uat_detail.html',
    'integrations/source_control/github/partials/_detail_validation.html',
    'integrations/source_control/github/partials/_detail_inventory.html',
)


def _read(template: str) -> str:
    return (TEMPLATES / template).read_text(encoding='utf-8')


def test_title_level_guides_use_canonical_variant_and_preserve_scope() -> None:
    for template in TITLE_GUIDE_TEMPLATES:
        source = _read(template)
        assert 'info_tip.render(' in source, template
        assert "variant='guide'" in source, template
        assert "placement='right'" in source, template

    # #5749 supersedes the earlier Data Lifecycle footer Guide.
    lifecycle = _read('platform_operations/data_lifecycle/index.html')
    assert 'info_tip.render(' not in lifecycle
    assert 'Execution Boundary' in lifecycle
    assert 'data-lifecycle-execution-boundary-description' in lifecycle
    assert "current_user.has_permission('jobs.view')" in lifecycle
    assert "url_for('jobs.executions')" in lifecycle

    policy = _read('platform_operations/data_lifecycle/partials/_domain_workspace.html')
    assert policy.count("variant='guide'") == 9
    for domain in (
        'alert-incident',
        'audit-event',
        'analytics-snapshots',
        'generated-reports',
        'job-executions',
        'notification-delivery',
        'activity-audit',
        'runtime-observations',
        'tenant-audit-evidence',
    ):
        assert f'data-lifecycle-{domain}-policy-guide' in policy

    for template, identifier in (
        ('_history.html', 'data-lifecycle-archive-history-guide'),
        ('_storage.html', 'data-lifecycle-archive-storage-guide'),
    ):
        assert identifier in _read(f'platform_operations/data_lifecycle/partials/{template}')

    # Namespace Access delegates its title-level Guide to the included registry.
    wrapper = _read('kubernetes/tenant/partials/_tenant_namespace_access_workspace.html')
    assert 'kubernetes/tenant/partials/_namespace_access_registry.html' in wrapper

    # Access Guides belong to the active registry/control workspace, not posture summaries.
    for template in (
        'access/activity_audit/partials/_activity_summary_cards.html',
        'access/permissions/index.html',
        'access/roles/index.html',
        'access/identity_providers/partials/_overview.html',
        'access/users/partials/_summary_cards.html',
    ):
        assert 'info_tip.render(' not in _read(template), template

    artifact = _read('artifact_registry/partials/_inventory_workspace.html')
    assert artifact.count("variant='guide'") == 3
    assert 'title_extra=registry_title_tip' in artifact

    for template in (
        'kubernetes/tenant/partials/_tenant_registry.html',
        'kubernetes/tenant/partials/_group_registry.html',
        'kubernetes/tenant/partials/_membership_registry.html',
    ):
        source = _read(template)
        assert 'title_extra=title_info' in source


def test_guide_variant_keeps_inline_field_help_default_icon() -> None:
    component = _read('components/info_tip.html')
    script = (ROOT / 'app/static/js/info_tips.js').read_text(encoding='utf-8')
    assert "variant='icon'" in component
    assert "guide_variant = variant == 'guide' and not button_text" in component
    assert 'data-kaori-info-tip-trigger' in component
    assert 'data-kaori-info-tip-preview' in component
    assert 'aria-controls="{{ id }}-tooltip"' in component
    assert 'portal.appendChild(preview)' in script
    assert "document.addEventListener('htmx:beforeSwap'" in script


# Prevent a repeat of #3306: a generic info tip immediately after a section
# title silently renders the field-level icon-only variant.
GITHUB_TITLE_GUIDES = {
    'integrations/source_control/github/uat_detail.html': 'github-connection-contract-guide',
    'integrations/source_control/github/partials/_detail_validation.html': 'github-full-validation-guide',
    'integrations/source_control/github/partials/_detail_inventory.html': 'github-inventory-lifecycle-guide',
    'integrations/source_control/github/partials/_detail_runtime.html': 'github-runtime-health-guide',
    'integrations/source_control/github/partials/_runtime_deliveries.html': 'github-runtime-deliveries-guide',
}


def test_github_title_guides_explicitly_render_the_labeled_guide_variant() -> None:
    for template, identifier in GITHUB_TITLE_GUIDES.items():
        source = _read(template)
        expressions = re.findall(
            r'info_tip\.render\([\s\S]*?\)',
            source,
        )
        matching = [expression for expression in expressions if f"'{identifier}'" in expression]
        assert len(matching) == 1, (template, identifier)
        assert "variant='guide'" in matching[0], (template, identifier)
        assert "placement='right'" in matching[0], (template, identifier)
        assert 'button_text=' not in matching[0], (template, identifier)

    detail = _read('integrations/source_control/github/uat_detail.html')
    validation = _read('integrations/source_control/github/partials/_detail_validation.html')
    inventory = _read('integrations/source_control/github/partials/_detail_inventory.html')
    runtime = _read('integrations/source_control/github/partials/_detail_runtime.html')
    assert 'title_extra=connection_title_tip' in detail
    for source in (validation, inventory, runtime):
        assert 'title_extra=info_tip.render(' in source

    # Runtime & History now delegates immutable observations to the
    # shared provider-neutral history workspace instead of a job list.
    assert 'integrations/partials/_runtime_history.html' in runtime
    assert "runtime_history_id='github-runtime-history'" in runtime
    assert "runtime_history_route_args={'installation_id': installation.id}" in runtime
    assert 'Operations Center owns JobExecution' in runtime
    assert 'not repository synchronization or provider-side runtime history' in runtime
    assert 'Signed Webhook Deliveries' in runtime
    assert '_runtime_jobs.html' not in runtime

    history = _read('integrations/partials/_runtime_history.html')
    assert 'Recent Runtime Observations' in history
    assert 'data-kaori-runtime-history-standard-v2' in history
    assert 'History follows the shared Data Lifecycle policy.' in history
    assert "current_user.has_permission('platform_operations.view_data_lifecycle')" in history
    assert 'pagination_ui.footer_classes()' in history

    # Assert the rendered trigger, not the obsolete conditional's literal
    # source text: canonical Info Tip also supports the 'action' variant.
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    trigger = str(
        env.get_template('components/info_tip.html').module.render(
            'github-runtime-health-guide',
            'GitHub Runtime Health & Diagnostics',
            'Committed runtime evidence is installation-scoped.',
            placement='right',
            variant='guide',
        )
    )
    assert 'data-kaori-info-tip-variant="guide"' in trigger
    assert '<span>Guide</span>' in trigger
    assert 'data-lucide="info"' in trigger
    assert 'data-lucide="circle-help"' not in trigger
