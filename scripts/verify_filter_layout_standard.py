#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Reviewed filter surfaces that must consume shared full-width geometry directly
# or through the canonical server-backed registry filter macro.
STANDARD_CONSUMERS = (
    'app/templates/access/activity_audit/partials/_activity_table_card.html',
    'app/templates/access/identity_providers/partials/_registry.html',
    'app/templates/access/permissions/partials/_coverage.html',
    'app/templates/access/permissions/partials/_registry.html',
    'app/templates/access/roles/partials/_registry.html',
    'app/templates/access/users/partials/_filters.html',
    'app/templates/components/integration_coverage.html',
    'app/templates/integrations/observability/alert_source/providers/alertmanager/partials/_capability_registry.html',
    'app/templates/integrations/observability/metrics_source/partials/_capability_registry.html',
    'app/templates/integrations/observability/alert_source/providers/alertmanager/partials/_inventory_card.html',
    'app/templates/integrations/observability/metrics_source/partials/_instance_inventory.html',
    (
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/'
        'partials/_capability_registry.html'
    ),
    (
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/'
        'partials/_integration_coverage.html'
    ),
    'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_registry.html',
    'app/templates/integrations/partials/_domain_workspace.html',
    'app/templates/integrations/partials/_runtime_history.html',
    'app/templates/integrations/partials/_runtime_overview.html',
    'app/templates/integrations/storage/object_storage/providers/minio/partials/_capability_registry.html',
    'app/templates/integrations/storage/object_storage/providers/minio/partials/_coverage.html',
    'app/templates/integrations/storage/object_storage/providers/minio/partials/_registry.html',
    'app/templates/intelligence/partials/_alert_intelligence_alerts.html',
    'app/templates/intelligence/partials/_alert_ops_active.html',
    'app/templates/intelligence/partials/_alert_ops_history.html',
    'app/templates/intelligence/partials/_alert_ops_routing.html',
    'app/templates/intelligence/partials/_alert_ops_silences.html',
    'app/templates/intelligence/partials/_alert_provider_history.html',
    'app/templates/intelligence/partials/_filters.html',
    'app/templates/kubernetes/analytics/components/_record_filter_bar.html',
    'app/templates/kubernetes/analytics/alerts/partials/_table_filters.html',
    'app/templates/kubernetes/governance/tls_certificates/partials/_filters.html',
    'app/templates/kubernetes/inventory/configuration/partials/_table_card.html',
    'app/templates/kubernetes/inventory/ingresses/partials/_table_card.html',
    'app/templates/kubernetes/inventory/namespaces/partials/_table_card.html',
    'app/templates/kubernetes/inventory/nodes/partials/_table_card.html',
    'app/templates/kubernetes/inventory/pods/partials/_table_card.html',
    'app/templates/kubernetes/inventory/services/partials/_table_card.html',
    'app/templates/kubernetes/inventory/storage/partials/_table_card.html',
    'app/templates/kubernetes/inventory/topology/partials/_workspace.html',
    'app/templates/kubernetes/inventory/workloads/partials/_table_card.html',
    'app/templates/kubernetes/operations/secrets/_bulk_filters.html',
    'app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_section.html',
    'app/templates/platform_operations/data_lifecycle/partials/_history.html',
    'app/templates/platform_operations/notifications/partials/_center_page_content.html',
    'app/templates/platform_operations/jobs/executions/partials/_registry.html',
    'app/templates/reports/generated/index.html',
    'app/templates/reports/report_templates/index.html',
    'app/templates/reports/schedules/index.html',
    'app/templates/storage/object_storage/analytics/partials/_controls.html',
    'app/templates/storage/object_storage/analytics/partials/_bucket_forecast_table.html',
    'app/templates/storage/object_storage/inventory/buckets/partials/_table_card.html',
    'app/templates/storage/object_storage/inventory/systems/partials/_table_card.html',
)

HEADER_ACTION_CONSUMERS = (
    'app/templates/kubernetes/inventory/nodes/partials/_table_card.html',
    'app/templates/kubernetes/inventory/namespaces/partials/_table_card.html',
    'app/templates/kubernetes/inventory/workloads/partials/_table_card.html',
    'app/templates/kubernetes/inventory/pods/partials/_table_card.html',
    'app/templates/kubernetes/inventory/services/partials/_table_card.html',
    'app/templates/kubernetes/inventory/ingresses/partials/_table_card.html',
    'app/templates/kubernetes/inventory/storage/partials/_table_card.html',
    'app/templates/kubernetes/inventory/configuration/partials/_table_card.html',
    'app/templates/kubernetes/governance/tls_certificates/partials/_table.html',
    'app/templates/kubernetes/operations/secrets/_bulk_target_table.html',
    'app/templates/storage/object_storage/inventory/systems/partials/_table_card.html',
    'app/templates/storage/object_storage/inventory/buckets/partials/_table_card.html',
)

RECORD_FILTER_CLEAR_CONSUMERS = (
    'app/templates/kubernetes/analytics/storage/partials/_persistent_volumes_panel.html',
    'app/templates/kubernetes/analytics/storage/partials/_persistent_volume_claims_panel.html',
    'app/templates/kubernetes/analytics/storage/partials/_filesystem_panel.html',
    'app/templates/kubernetes/analytics/workload/partials/_tenant_quota_section.html',
    'app/templates/kubernetes/analytics/workload/partials/_workload_mapping_section.html',
    'app/templates/kubernetes/analytics/top_consumers/partials/_consumer_detail_section.html',
)


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def require(condition: bool, message: str, errors: list[str]) -> None:
    if not condition:
        errors.append(message)


def main() -> int:
    errors: list[str] = []
    primitives = read('app/templates/components/table_primitives.html')
    table = read('app/templates/components/table.html')
    registry = read('app/templates/components/table_registry.html')
    standard = read('docs/design/components/TABLE_AND_LABEL.md')
    engineering = read('docs/standards/KAORI_ENGINEERING_STANDARD_V1.md')
    quality_gate = read('scripts/quality_gate.sh')

    for token in (
        'macro filter_layout_classes',
        'flex w-full flex-wrap items-end gap-3',
        '[&>label]:flex-1',
        '[&>label]:basis-full',
        '[&>div]:flex-1',
        '[&>div]:basis-full',
        'sm:[&>label]:basis-56',
        'sm:[&>div]:basis-56',
        '[&>[data-kaori-filter-action]]:flex-none',
        '[&>[data-kaori-filter-action]]:basis-auto',
    ):
        require(token in primitives, f'filter primitive missing canonical token: {token}', errors)

    require(
        'table_primitives.filter_layout_classes()' in table,
        'components/table.html must expose the shared filter layout primitive.',
        errors,
    )
    require(
        'class="{{ table_primitives.filter_layout_classes() }} {{ classes }}"' in registry,
        'registry_ui.filter_form() must own canonical full-width filter geometry.',
        errors,
    )
    require(
        'data-kaori-clear-filters' in registry,
        'Shared Clear Filters action must expose one global filter-action marker.',
        errors,
    )

    for token in (
        'lead=true',
        "'order-first' if lead else ''",
        'shrink-0 whitespace-nowrap',
        'data-kaori-filter-action',
    ):
        require(token in registry, f'Shared Clear Filters ordering contract missing: {token}', errors)

    header_actions_index = table.find('{% if header_actions %}')
    permanent_action_index = table.find('<a href="{{ action_href }}"', header_actions_index)
    require(
        header_actions_index >= 0 and permanent_action_index > header_actions_index,
        'Conditional Clear Filters must render before the permanent table-header action.',
        errors,
    )

    for relative in STANDARD_CONSUMERS:
        source = read(relative)
        require(
            'filter_layout_classes()' in source
            or 'registry_ui.filter_form(' in source
            or 'table_registry.filter_form(' in source
            or 'filter_bar_classes()' in source,
            f'{relative} must use canonical full-width filter geometry.',
            errors,
        )

    record_filter = read('app/templates/kubernetes/analytics/components/_record_filter_bar.html')
    require(
        'registry_ui.clear_filters_action(' in record_filter and 'lead=false' in record_filter,
        'Analytics record filters must reuse the shared Clear Filters owner without reordering filter-row fields.',
        errors,
    )
    for relative in RECORD_FILTER_CLEAR_CONSUMERS:
        source = read(relative)
        require(
            'record_filter.reset_link(' in source,
            f'{relative} must expose Clear Filters when local record filters are active.',
            errors,
        )

    require(
        'data-kaori-table-header-actions' in table and "header_actions=''" in table,
        'Inventory-style table headers must expose one shared header action group.',
        errors,
    )
    for relative in HEADER_ACTION_CONSUMERS:
        source = read(relative)
        require(
            'header_actions=inventory_header_actions' in source,
            f'{relative} must place conditional Clear Filters in the shared header action group.',
            errors,
        )
        require(
            'mb-3 flex justify-end' not in source,
            f'{relative} must not float Clear Filters above the filter fields.',
            errors,
        )

    topology = read('app/templates/kubernetes/inventory/topology/partials/_workspace.html')
    topology_script = read('app/static/js/kubernetes/inventory/topology.js')
    topology_pattern = read('docs/design/patterns/KUBERNETES_TOPOLOGY.md')
    for token in (
        'topology-clear-filters-button',
        "marker='topology-filter-form'",
        "action_label='Reload Snapshot'",
        'hidden=not topology_filters_active',
    ):
        require(token in topology, f'Topology missing canonical filter/header token: {token}', errors)
    require(
        'Refresh Graph' not in topology,
        'Topology must use Reload Snapshot rather than ambiguous Refresh Graph copy.',
        errors,
    )
    for token in (
        "$('topology-reload-button')?.addEventListener('click', fetchGraph)",
        "clearFiltersButton?.addEventListener('click'",
        "scopeSelect.value = 'all'",
        "depthSelect.value = '1'",
        "searchInput.value = ''",
        'clearFiltersButton.hidden = !hasActiveFilters()',
    ):
        require(token in topology_script, f'Topology Clear Filters/reload behavior missing: {token}', errors)
    require(
        topology_script.count("searchInput.value = ''") == 1,
        'Topology search reset must belong only to Clear Filters, not the display Reset action.',
        errors,
    )
    require(
        'It is a JavaScript data fetch, not an HTMX page refresh.' in topology_pattern,
        'Topology documentation must distinguish Reload Snapshot from HTMX navigation.',
        errors,
    )

    # The Provider Registry screenshot that initiated this standard had two
    # visible fields inside a three-column desktop grid. Fixed-grid ownership
    # must not return here even when optional filters are hidden.
    domain_workspace = read('app/templates/integrations/partials/_domain_workspace.html')
    require(
        'xl:grid-cols-3' not in domain_workspace,
        'Integration domain registry must not reserve an orphan third filter column.',
        errors,
    )

    integration_workspace = read('app/templates/integrations/components/_workspace.html')
    require(
        'macro filter_grid_classes' not in integration_workspace,
        'Integration workspace must not expose the retired fixed-grid filter helper.',
        errors,
    )

    integration_coverage = read('app/templates/components/integration_coverage.html')
    require(
        'xl:grid-cols-12' not in integration_coverage and 'xl:col-span-' not in integration_coverage,
        'Integration Coverage filters must not retain fixed desktop grid spans.',
        errors,
    )

    namespace_policy = read('app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_section.html')
    require(
        'md:grid-cols-[minmax(0,1fr)_18rem]' not in namespace_policy,
        'Namespace Policy filters must share remaining row width instead of fixing the select to 18rem.',
        errors,
    )

    alerts_filters = read('app/templates/kubernetes/analytics/alerts/partials/_table_filters.html')
    require(
        'lg:grid-cols-4' not in alerts_filters and 'lg:grid-cols-3' not in alerts_filters,
        'Kubernetes Alerts table filters must not use fixed desktop column counts.',
        errors,
    )

    # #5226: the parent is a dispatcher; scope selection is a dialog, not
    # a registry filter row. Enforce geometry at the actual record consumers.
    intelligence_workspace = read('app/templates/intelligence/partials/_alert_intelligence_workspace.html')
    intelligence_context = read('app/templates/intelligence/partials/_alert_intelligence_context.html')
    intelligence_scope = read('app/templates/intelligence/partials/_alert_scope_form.html')
    intelligence_standard = read('docs/design/components/INTELLIGENCE_WORKSPACE_STANDARD.md')
    require(
        "{% if payload.tab != 'overview' %}" in intelligence_workspace
        and "{% include 'intelligence/partials/_alert_intelligence_context.html' %}" in intelligence_workspace
        and '<dialog id="alert-scope-dialog"' in intelligence_context
        and "{% include 'intelligence/partials/_alert_scope_form.html' %}" in intelligence_context
        and 'class="space-y-4 px-5 py-5 sm:px-6"' in intelligence_scope
        and 'Overview is selector-free and read-only.' in intelligence_standard,
        'Alert Intelligence must keep scope selection in the reviewed operational dialog.',
        errors,
    )
    for partial in (
        '_alert_ops_active.html',
        '_alert_ops_history.html',
        '_alert_ops_routing.html',
        '_alert_ops_silences.html',
        '_alert_provider_history.html',
    ):
        require(
            f"{{% include 'intelligence/partials/{partial}' %}}" in intelligence_workspace,
            f'Alert Intelligence workspace must delegate record filters to {partial}.',
            errors,
        )

    intelligence_filters = ''.join(
        read(relative)
        for relative in STANDARD_CONSUMERS
        if relative.startswith('app/templates/intelligence/')
    )
    require(
        'lg:col-span-' not in intelligence_filters,
        'Intelligence filter fields must not retain grid-only column-span residue.',
        errors,
    )

    notification_center = read('app/templates/platform_operations/notifications/partials/_center_page_content.html')
    require(
        'lg:w-48' not in notification_center and 'lg:min-w-[20rem]' not in notification_center,
        'Notification Center filters must share the full row instead of reserving fixed desktop widths.',
        errors,
    )

    # Action-aware exception: fields fill the remaining space while actions
    # retain content width. This is allowed by the standard and avoids giant
    # Apply/Clear buttons.
    bucket_filter = read('app/templates/storage/object_storage/analytics/partials/_bucket_table.html')
    bucket_header = bucket_filter.partition('</header>')[0]
    bucket_form = bucket_filter.partition('<form id="object-storage-bucket-table-filter"')[2].partition('</form>')[0]
    for token in (
        'class="{{ table_ui.filter_layout_classes() }} {{ table_ui.inventory_filter_bar_classes() }}"',
        '<label for="object-storage-bucket-search"',
        'class="{{ table_ui.filter_label_classes() }}">Search Bucket</label>',
        "table_ui.search_field('bucket_q', bucket_table.search, 'Filter by bucket name',",
        "id='object-storage-bucket-search')",
        "change[event.target.name !== 'bucket_q']",
    ):
        require(
            token in bucket_form,
            f'Object Storage bucket filter must use canonical shared form geometry: {token}',
            errors,
        )
    for token in (
        'class="flex shrink-0 items-center justify-end"',
        'registry_ui.clear_filters_action(',
        'lead=false',
    ):
        require(
            token in bucket_header,
            f'Object Storage bucket header must own compact Clear Filters: {token}',
            errors,
        )
    require(
        'registry_ui.clear_filters_action(' not in bucket_form,
        'Object Storage bucket Clear Filters must remain in the header, not occupy a filter field.',
        errors,
    )
    require(
        'sm:max-w-md' not in bucket_filter and 'Apply Filter' not in bucket_form,
        'Object Storage bucket filters must fill the row without capped fields or Apply buttons.',
        errors,
    )

    bucket_forecast_filter = read('app/templates/storage/object_storage/analytics/partials/_bucket_forecast_table.html')
    for token in (
        'table_ui.filter_layout_classes()',
        'registry_ui.clear_filters_action(',
        'data-kaori-table-header-actions',
        'forecast_watch',
        'forecast_history_state',
        'record_pagination.render(',
        "table_ui.table_classes('min-w-[840px]')",
    ):
        require(
            token in bucket_forecast_filter,
            f'Bucket Forecast table missing standard filter/table token: {token}',
            errors,
        )

    for token in (
        'full-width and content-aware',
        'orphan empty column',
        'explicit action groups may remain content-width',
        '`Clear Filters` keeps one interaction owner',
        '`Clear Filters` belongs in that same header action group',
        '`Clear Filters` is the leading action',
        'never pushes, displaces, or visually collides',
        'filters never use `max-w-*`',
    ):
        require(token in standard, f'Table/filter design standard missing rule: {token}', errors)

    require(
        'canonical filter rows use the shared full-width wrapping geometry' in engineering,
        'Engineering Standard must register the full-width filter-layout rule.',
        errors,
    )
    require(
        'python scripts/verify_filter_layout_standard.py' in quality_gate,
        'quality_gate.sh must run the canonical filter-layout verifier.',
        errors,
    )

    if errors:
        for error in errors:
            print(f'ERROR: {error}')
        return 1

    print(
        f'KAORI Filter Layout standard passed: {len(STANDARD_CONSUMERS)} reviewed filter surfaces '
        'use full-width wrapping ownership and action-aware exceptions remain bounded.'
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
