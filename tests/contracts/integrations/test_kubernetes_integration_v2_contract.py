import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_tab_v2_is_shared_by_kubernetes_and_integration_overview() -> None:
    component = read('app/templates/components/framed_workspace_tabs.html')
    detail = read('app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/detail.html')
    overview = read('app/templates/integrations/overview.html')
    tab_v1 = read('app/templates/components/workspace_tabs.html')

    assert 'KAORI Tab Style 2' in component
    assert 'data-kaori-tab-variant="framed-workspace-v2"' in component
    assert '@keydown.arrow-right.prevent' in component
    assert ':tabindex=' in component
    assert 'components/framed_workspace_tabs.html' in detail
    assert 'framed_workspace_tabs.render(' in detail
    assert "prefix='kubernetes'" in detail
    assert 'components/framed_workspace_tabs.html' in overview
    assert 'framed_workspace_tabs.render_navigation(' in overview
    assert "prefix='integration-overview'" in overview
    assert 'data-kaori-tab-variant="framed-workspace-v2-server"' in component
    assert 'KAORI Tab Style 1' in tab_v1
    registry = read('docs/design/components/TAB_STYLES.md')
    framed_contract = read('docs/design/components/FRAMED_WORKSPACE_TABS.md')
    segmented_contract = read('docs/design/components/SEGMENTED_TABS.md')
    assert 'Tab Style 2 — Framed Workspace Tabs' in registry
    assert 'components/framed_workspace_tabs.html' in registry
    assert 'Tab Style 3 — Compact Segmented Tabs' in registry
    assert 'framed-workspace-v2' in framed_contract
    assert 'Tab Style 3 — Compact Segmented Tabs' in segmented_contract


def test_kubernetes_registry_uses_one_line_htmx_filters_and_inventory_table() -> None:
    registry = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_registry.html'
    )
    routes = read('app/integrations/orchestration/container_orchestrator/routes.py')
    frontpage_service = read('app/integrations/orchestration/container_orchestrator/frontpage.py')

    assert 'components/table.html' in registry
    assert 'data-kaori-one-line-filters' in registry
    assert 'min-w-[840px]' not in registry
    assert 'table_ui.filter_layout_classes()' in registry
    assert 'xl:grid-cols-[minmax(0,1.5fr)_repeat(3,minmax(0,1fr))]' not in registry
    assert 'table-fixed' not in registry
    assert 'provider_registry.connection_registry_table_classes()' in registry
    assert '[overflow-wrap:anywhere]' in registry
    assert 'input changed delay:300ms' in registry
    assert 'change delay:100ms from:select' in registry
    assert 'Apply Filters' not in registry
    assert '>Reset<' not in registry
    assert 'item_label="Connections"' in registry
    assert 'table_ui.row_classes()' in registry
    assert 'hover:bg-surface-hover' not in registry
    for name in ('q', 'environment', 'readiness', 'coverage'):
        assert f"request.args.get('{name}'" in routes
    assert "target == 'kubernetes-connection-registry'" in routes
    assert 'normalized_query' in frontpage_service
    assert "row.get('coverage_summary')" in frontpage_service


def test_kubernetes_activity_is_navigation_and_capability_modal_scope_isolated() -> None:
    registry = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_registry.html'
    )
    capability = (
        read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_workspace.html'
        )
        + read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_registry.html'
        )
        + read('app/templates/integrations/components/_capability_readiness.html')
    )
    modal = read('app/templates/integrations/components/_record_detail_modal.html')
    controller = read('app/static/js/native_dialogs.js')

    assert "url_for('integrations.kubernetes_detail', cluster_id=row.cluster_id)" in registry
    assert '>Manage<' in registry or 'Manage\n' in registry
    activity_link = registry[registry.index("url_for('integrations.kubernetes_detail', cluster_id=row.cluster_id)") :]
    assert '@click=' not in activity_link.split('</a>', 1)[0]

    assert 'data-kaori-capability-native-dialogs' in capability
    actions = read('app/templates/integrations/components/_record_actions.html')
    assert 'record_actions.view_more(' in capability
    assert "role='capability'" in capability
    assert 'data-kaori-dialog-open' in actions
    assert 'data-dialog-target="{{ dialog_target }}"' in actions
    assert 'record_detail_modal.render(' in capability
    assert 'data-kaori-native-dialog' in modal
    assert 'onclick=' not in modal
    assert 'dialog.showModal()' in controller


def test_kubernetes_runtime_health_requires_persisted_observation() -> None:
    service = read('app/integrations/service.py')
    presentation = read('app/integrations/runtime/presentation.py')
    runtime = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_runtime_workspace.html'
    )

    assert 'IntegrationRuntimeObservation.query.filter_by(' in service
    assert "integration_type='container_orchestrator'" in service
    assert 'runtime_observation_state_view(' in service
    assert 'def runtime_observation_state_view(' in presentation
    assert "'health_status': 'not_observed'" in presentation
    assert "'health_score_display': 'N/A'" in presentation
    assert 'without inferring health from connection state' in presentation
    assert "runtime_gate_label = 'Observation Required'" in runtime
    assert 'Not Observed' in runtime
    assert 'Persisted Runtime Refresh evidence' in runtime
    assert (
        'Runtime health gates current operation; Full Validation readiness remains independently evaluated.' in runtime
    )
    assert 'Validation Readiness' in runtime


def test_kubernetes_actions_are_permission_aware() -> None:
    detail = read('app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/detail.html')
    detail_posture = read('app/templates/integrations/components/_provider_detail_posture.html')
    capability = (
        read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_workspace.html'
        )
        + read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_registry.html'
        )
        + read('app/templates/integrations/components/_capability_readiness.html')
    )
    runtime = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_runtime_workspace.html'
    )
    connection = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_connection_contract.html'
    )

    assert "current_user.has_permission('clusters.sync')" in detail
    assert 'show_primary_action' in detail_posture
    assert "current_user.has_permission('integrations.manage')" in detail
    routes = read('app/integrations/orchestration/container_orchestrator/routes.py')
    assert "@integrations_bp.get('/kubernetes')" in routes
    assert 'def kubernetes() -> ResponseReturnValue:' in routes
    assert "url_for('integrations.kubernetes')" in detail or 'url_for("integrations.kubernetes")' in detail
    assert 'cluster.list_clusters' not in detail
    assert 'Back to Registry' in detail_posture
    assert "current_user.has_permission('clusters.sync')" in capability
    assert "current_user.has_permission('clusters.sync')" in runtime
    assert "current_user.has_permission('clusters.manage')" in connection


def test_validation_rbac_excludes_secrets_from_baseline_and_labels_optional_access() -> None:
    rbac = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_minimum_validation_rbac.html'
    )
    baseline, optional = rbac.split('Optional Governance Secret Reader', maxsplit=1)

    assert 'resources: ["secrets"]' not in baseline
    assert 'resources: ["secrets"]' in optional
    assert 'kind: Role' in optional
    assert 'namespace: &lt;approved-namespace&gt;' in optional
    assert 'can expose Secret data' in optional


def test_source_binding_evidence_is_not_collapsed_into_one_status() -> None:
    source_projection = read('app/integrations/asset_owner_sources.py')
    inventory = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_inventory_lifecycle.html'
    )

    for key in ('source_readiness', 'binding_validation', 'effective_status', 'effective_label'):
        assert f"'{key}'" in source_projection
    shared_sources = read('app/templates/integrations/components/_asset_owner_observability_sources.html')
    for label in ('Source Readiness', 'Binding Validation', 'Effective Resolution'):
        assert label in shared_sources
    assert 'source.status' not in inventory


def test_inventory_freshness_and_capability_dimensions_are_explicit() -> None:
    service = read('app/integrations/service.py')
    inventory = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_inventory_lifecycle.html'
    )
    detail = read('app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/detail.html')

    assert 'ClusterInventory.query.filter_by(cluster_id=cluster.id)' in service
    assert "'inventory_collected_at_display'" in service
    assert "'validated_feature_count'" in service
    assert "'operational_domain_count'" in service
    assert 'Last Collected' in inventory
    assert 'operational_use.inventory_collected_at_display' in inventory
    assert 'Validated Features' in inventory
    assert 'Operational Domains' in inventory
    assert 'Validated Capabilities' in detail


def test_kubernetes_coverage_uses_canonical_asset_coverage_registry() -> None:
    coverage = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_integration_coverage.html'
    )

    assert 'Kubernetes Integration Coverage' in coverage
    assert 'kubernetes-coverage-filter-form' in coverage
    assert 'provider_registry.asset_coverage_colgroup()' in coverage
    assert 'provider_registry.asset_coverage_head(' in coverage
    assert 'Kubernetes Cluster' in coverage
    assert 'Kubernetes API' in coverage
    assert 'Metrics Source' in coverage
    assert 'Alert Source' not in coverage  # owned by shared head
    assert 'row.inventory_coverage.status' in coverage
    assert 'row.metrics_source_operational.status' in coverage
    assert 'row.alertmanager_operational.status' in coverage
    assert 'row.coverage_summary.status' in coverage
    assert 'components/states/_empty_state.html' in coverage
    assert 'provider_registry.pagination_footer(' in coverage
    assert 'Operational Readiness Paths' not in coverage
    assert 'data-kaori-operational-path-card' not in coverage


def test_secret_capability_is_optional_and_kept_out_of_baseline_readiness() -> None:
    compatibility = read(
        'app/integrations/orchestration/container_orchestrator/adapters/kubernetes_api/compatibility.py'
    )
    validation = read('app/integrations/orchestration/container_orchestrator/adapters/kubernetes_api/validation.py')
    service = read('app/integrations/service.py')
    capability = (
        read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_workspace.html'
        )
        + read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_registry.html'
        )
        + read('app/templates/integrations/components/_capability_readiness.html')
    )

    assert "FeatureContract('inventory.secrets', (ApiCandidate('', 'v1', 'secrets'),), required=False)" in compatibility
    assert "'optional_blocked_features'" in compatibility
    assert "if self._contract(key).required and value['status'] == 'blocked'" in compatibility
    assert 'Core Kubernetes readiness is unaffected' in validation
    assert "'requirement_label': 'Required' if required else 'Optional'" in service
    assert 'Optional Capability Access Is Limited' in capability
    assert 'do not broaden the baseline ClusterRole' in capability
    assert 'badge_oob("kubernetes", "validation", validation_state.readiness_label)' in capability


def test_minimum_validation_rbac_uses_copy_friendly_modal() -> None:
    rbac = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_minimum_validation_rbac.html'
    )

    assert 'Open RBAC Examples' in rbac
    assert 'x-teleport="body"' not in rbac
    assert 'record_modal.render(' in rbac
    assert 'setup_reference.navigation(' in rbac
    assert 'Copy Baseline YAML' in rbac
    assert 'Copy Secret Reader YAML' in rbac
    assert '<details' not in rbac


def test_capability_workspace_uses_registry_modal_and_consistent_typography() -> None:
    capability = (
        read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_workspace.html'
        )
        + read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_registry.html'
        )
        + read('app/templates/integrations/components/_capability_readiness.html')
    )
    modal = read('app/templates/integrations/components/_record_detail_modal.html')

    for marker in (
        'data-kaori-capability-workspace-v8',
        'data-kaori-capability-readiness',
        'data-kaori-capability-explorer',
        'data-kaori-capability-matrix',
        'data-kaori-capability-matrix-header',
        'data-kaori-capability-matrix-row',
        'data-kaori-capability-layout',
        'data-kaori-capability-full-width',
        'data-kaori-readiness-score',
        'data-kaori-capability-gate-decision',
        'data-kaori-next-operational-action',
    ):
        assert marker in capability
    assert 'Capability Registry' in capability
    assert 'Search Capability' in capability
    assert 'All Requirements' in capability
    assert 'All Statuses' in capability
    assert "hx-get=\"{{ url_for('integrations.kubernetes_capability_registry'" in capability
    assert 'hx-indicator="#kubernetes-capability-loading"' in capability
    assert 'x-model.debounce.150ms="query"' not in capability
    assert 'x-show="visible({{ loop.index0 }})"' not in capability
    assert 'lg:grid-cols-[minmax(0,1fr)_22rem]' not in capability
    assert 'xl:grid-cols-[minmax(0,1fr)_24rem]' not in capability
    assert '2xl:grid-cols-[minmax(0,1fr)_25rem]' not in capability
    assert 'Kubernetes Capability Readiness' in capability
    assert 'Validation Decision' not in capability
    assert 'data-kaori-capability-side-panel' not in capability
    assert 'Operational Gate' in capability
    assert 'Next Operational Action' in capability
    assert 'Validation Workflow' not in capability
    assert 'Resource' in capability
    assert 'Core Contract' in capability
    assert 'record_actions.view_more(' in capability
    assert "'capability-detail-modal-' ~ loop.index" in capability
    assert 'record_detail_modal.render(' in capability
    assert 'data-kaori-capability-modal-content' in capability
    assert 'data-kaori-capability-modal-v2' in capability
    assert 'data-kaori-capability-modal-v3' in capability
    shared_detail = read('app/templates/integrations/components/_provider_capability_detail.html')
    assert 'capability_detail.contract(context_rows,' in capability
    assert "decision_marker='data-kaori-capability-decision-summary'" in capability
    assert "snapshot_marker='data-kaori-capability-contract-snapshot'" in capability
    assert 'Capability Contract' in shared_detail
    assert "capability_detail.grouped_section('Validation Evidence'" in capability
    assert "capability_detail.grouped_section('Operational Decision'" in capability
    assert "capability_detail.field('Impact'" in capability
    assert "capability_detail.field('Next Action'" in capability
    assert 'capability_detail.boundary(' in capability
    assert 'Evidence Boundary' in shared_detail
    assert 'Full Validation owns API/RBAC readiness; runtime and inventory remain separate.' in capability
    assert 'Verification Command' in capability
    assert 'technical_check.render(' not in capability
    assert 'font-sans' in capability
    assert 'font-mono' not in capability

    assert '<dialog id="{{ modal_id }}"' in modal
    assert 'data-kaori-native-dialog' in modal
    assert 'method="dialog"' in modal
    assert 'max-w-6xl' in modal
    assert 'max-w-5xl' in modal
    assert 'data-kaori-dialog-size="{{ size }}"' in modal
    assert 'data-kaori-dialog-close' in modal
    assert 'onclick=' not in modal
    assert 'x-teleport' not in modal


def test_kubernetes_detail_workspaces_use_connected_standard_surfaces() -> None:
    connection = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_connection_contract.html'
    )
    capability = (
        read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_workspace.html'
        )
        + read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_registry.html'
        )
        + read('app/templates/integrations/components/_capability_readiness.html')
    )
    inventory = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_inventory_lifecycle.html'
    )
    runtime = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_runtime_workspace.html'
    )

    assert 'data-kaori-connection-contract-v2' in connection
    assert 'data-kaori-connection-summary' in connection
    assert 'data-kaori-connection-evidence' in connection
    operational_context = read('app/templates/integrations/components/_provider_operational_context.html')
    assert 'data-kaori-operational-context' in operational_context
    assert 'Connection Summary' in connection
    assert 'Connection Evidence' in connection
    assert 'operational_context.render(' in connection
    assert 'Step {{ loop.index }}' in operational_context
    assert '_minimum_validation_rbac.html' in connection
    assert 'font-sans' in connection
    assert 'font-mono' not in connection

    assert 'data-kaori-capability-workspace-v8' in capability
    assert 'data-kaori-capability-readiness' in capability
    assert 'Kubernetes Full Validation' in capability
    assert 'data-kaori-capability-filters' in capability
    assert 'data-kaori-capability-record' in capability
    assert 'Kubernetes Capability Readiness' in capability
    assert 'data-kaori-capability-full-width' in capability
    assert 'font-mono' not in capability

    assert 'data-kaori-inventory-lifecycle-v4' in inventory
    assert 'data-kaori-inventory-lifecycle-v5' in inventory
    assert 'data-kaori-inventory-lifecycle-decision' in inventory
    assert 'Bound Observability Sources' in read(
        'app/templates/integrations/components/_asset_owner_observability_sources.html'
    )
    assert 'components/table.html' in inventory
    assert 'Inventory &amp; Lifecycle Decision' in inventory
    assert 'Retention Boundary' in inventory
    assert 'Removed With Connection' in inventory
    assert 'Retained After Removal' in inventory
    assert 'Next Lifecycle Action' in inventory
    assert 'xl:grid-cols-[minmax(0,1fr)_28rem]' not in inventory
    assert '<aside' not in inventory

    assert 'data-kaori-runtime-workspace-v8' in runtime
    assert 'data-kaori-runtime-decision-summary' in runtime
    assert 'Primary Finding' in runtime
    assert 'Diagnostic Evidence' in runtime
    assert 'data-kaori-runtime-diagnostic-list' in runtime
    assert 'data-kaori-runtime-diagnostic-row' in runtime
    assert 'data-kaori-runtime-observation-boundary' in runtime


def test_kubernetes_runtime_uses_neutral_surfaces_with_controlled_brand_identity() -> None:
    detail = read('app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/detail.html')
    runtime = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_runtime_workspace.html'
    )
    inventory = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_inventory_lifecycle.html'
    )
    history = read('app/templates/integrations/partials/_runtime_history.html')

    assert 'data-kaori-runtime-workspace-v8' in runtime
    assert 'data-kaori-runtime-main-layout' in runtime
    assert 'data-kaori-runtime-decision-summary' in runtime
    assert 'data-kaori-runtime-primary-finding' in runtime
    assert 'Primary Finding' in runtime
    assert 'Evidence Boundary' in runtime
    assert 'bg-surface-card' in runtime
    assert "palette_icon('gauge', 'brand'" in runtime
    assert "runtime_history_variant='violet-v2'" not in detail
    assert "runtime_history_variant='violet-v2'" not in runtime

    assert 'data-kaori-inventory-lifecycle-v4' in inventory
    assert 'bg-surface-card' in inventory
    assert 'integration_ui.palette_icon' in inventory
    assert "palette_icon('database', 'brand'" in inventory
    assert 'data-kaori-runtime-history-standard-v2' in history
    assert 'dark:text-kaori-accent' in history


def test_connection_contract_uses_controlled_kaori_icon_palette() -> None:
    connection = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_connection_contract.html'
    )

    assert 'data-kaori-connection-icon-palette' in connection
    assert 'data-kaori-palette-icon="brand"' in connection
    assert 'data-kaori-palette-icon="info"' in connection
    assert 'data-kaori-palette-icon="success"' in connection
    assert 'bg-kaori-soft text-kaori-primary' in connection
    assert 'bg-status-info-soft text-status-info' in connection
    assert 'bg-status-normal-soft text-status-normal' in connection
    assert 'bg-status-warning-soft text-status-warning' in connection
    assert "if connection.verify_ssl else 'bg-status-warning-soft text-status-warning'" in connection
    assert 'data-kaori-violet-command-strip' not in connection
    assert 'data-kaori-violet-command-center' not in connection


def test_kubernetes_registry_bulk_loads_provider_bindings() -> None:
    coverage = read('app/integrations/coverage.py')
    frontpage_service = read('app/integrations/orchestration/container_orchestrator/frontpage.py')

    assert 'def bound_sources_for_scopes(' in coverage
    assert 'contains_eager(IntegrationBinding.instance)' in coverage
    assert 'source_maps = {' in coverage
    assert 'bound_sources_for_scopes(' in frontpage_service
    assert "('metrics_source', 'alert_source')" in frontpage_service
    assert 'contains_eager(KubernetesConnection.cluster)' in frontpage_service
    assert '_build_registry_row(connection, bound_sources=bound_sources)' in frontpage_service


def test_kubernetes_integration_overview_uses_controlled_kaori_icon_palette() -> None:
    page = read('app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/frontpage.html')
    coverage = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_integration_coverage.html'
    )
    registry = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_registry.html'
    )
    provider_registry = read('app/templates/integrations/components/_provider_registry.html')

    assert 'data-kaori-kubernetes-integration-icon-palette' in page
    assert 'provider_registry.asset_coverage_head(' in coverage
    assert 'Kubernetes Cluster' in coverage
    assert 'Kubernetes API' in coverage
    assert 'registry_header("Kubernetes Integration Coverage"' in coverage
    assert 'palette_icon("boxes", "brand")' in coverage or "palette_icon('boxes', 'brand')" in coverage
    assert "'tone': 'info'" not in coverage
    assert "'tone': 'warning'" not in coverage
    assert "'provider_tone'" not in coverage
    assert 'data-kaori-kubernetes-registry-icon-palette' in registry
    assert 'connection_icon_tone = "success" if row.readiness == "ready"' in registry
    assert (
        'palette_icon("server-cog", connection_icon_tone)' in registry
        or "palette_icon('server-cog', connection_icon_tone)" in registry
    )
    assert '{% macro registry_header(' in provider_registry
    assert "tone='brand'" in provider_registry
    assert "action_html=''" in provider_registry
    assert 'result_count=none' in provider_registry
    assert 'table_label.result_count(result_count)' in provider_registry
    assert '{{ action_html }}' in provider_registry


def test_kubernetes_integration_uses_canonical_compact_label_roles() -> None:
    page = read('app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/frontpage.html')
    provider_frontpage = read('app/templates/integrations/components/_provider_frontpage.html')
    coverage = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_integration_coverage.html'
    )
    registry = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_registry.html'
    )
    connection = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_connection_contract.html'
    )
    capability = (
        read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_workspace.html'
        )
        + read(
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_registry.html'
        )
        + read('app/templates/integrations/components/_capability_readiness.html')
    )
    runtime = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_runtime_workspace.html'
    )
    history = read('app/templates/integrations/partials/_runtime_history.html')
    labels = read('app/templates/components/table_label.html')
    standard = read('docs/design/components/INTEGRATIONS_WORKSPACE_STANDARD.md')

    assert 'provider_front.hero(' in page
    assert 'page_hero.context_status_badge(posture_status,' in provider_frontpage
    detail_posture = read('app/templates/integrations/components/_provider_detail_posture.html')
    assert 'page_hero.context_status_badge(source_posture,' in detail_posture
    assert 'hx-swap-oob="innerHTML"' in detail_posture
    assert 'display="indicator"' in coverage
    assert 'display="indicator"' in registry
    assert "display='special'" in connection
    assert 'components/table_label.html' in capability
    assert "display='text'" in capability
    assert "display='indicator'" in capability
    assert 'components/table_label.html' in runtime
    assert "metadata_label((runtime_state.diagnostics|length) ~ ' Checks')" in runtime
    assert "display='indicator'" in runtime
    asset_sources = read('app/templates/integrations/components/_asset_owner_observability_sources.html')
    assert 'display="indicator"' in asset_sources
    assert "integration_status(health_tone, row.effective_status_label, display='indicator')" in history
    assert 'Validation · {{ row.readiness_label }}' in history
    assert labels.count('whitespace-nowrap') >= 4
    assert 'Single-Line Compact Label Contract' in standard


def test_kubernetes_registry_detail_actions_use_shared_semantic_border_authority() -> None:
    template_path = (
        'app/templates/integrations/orchestration/container_orchestrator/providers/'
        'kubernetes/partials/_registry_detail_content.html'
    )
    template = read(template_path)
    baseline = json.loads(read('docs/architecture/ui-style-debt-baseline.json'))

    assert "table_label.tone_border_classes('normal')" in template
    assert template.count("table_label.tone_border_classes('normal')") == 2
    assert "table_label.tone_border_classes('critical')" in template
    assert 'border-status-normal-border' not in template
    assert 'border-status-critical-border' not in template

    assert "current_user.has_permission('clusters.manage')" in template
    assert 'data-delete-url=' in template
    assert 'data-delete-name=' in template
    assert '@click="openDelete($el.dataset.deleteUrl, $el.dataset.deleteName)"' in template
    assert 'Metrics Source' in template
    assert 'Alert Source' in template
    assert 'Open Observability' in template
    assert template_path not in baseline['files']


def test_kubernetes_registry_bindings_use_compact_source_count_label() -> None:
    from jinja2 import Environment

    registry = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_registry.html'
    )
    labels = read('app/templates/components/table_label.html')
    shared = read('app/templates/integrations/components/_provider_registry.html')
    Environment().parse(registry)

    assert '{% import "components/table_label.html" as table_label %}' in registry
    assert "table_label.metadata_label(table_label.count_text(row.source_binding_count, 'Source') )" in registry
    assert 'title="{{ table_label.count_text(row.source_binding_count, \'Consumer association\') }}"' in registry
    assert '{% macro count_text(count, singular, plural=None)' in labels
    assert '{% macro metadata_label(text, icon=None, wrap=false' in labels
    assert 'whitespace-nowrap' in labels
    assert 'Consumer associations</p>' not in registry
    assert (
        '<p class="font-semibold tabular-nums text-content-primary">{{ row.source_binding_count }}</p>' not in registry
    )
    assert 'provider_registry.connection_registry_colgroup()' in registry
    assert 'provider_registry.connection_registry_head()' in registry
    assert '<th class="{{ table_ui.header_cell_classes() }}">Bindings</th>' in shared
    assert "url_for('integrations.kubernetes_detail', cluster_id=row.cluster_id)" in registry
    assert 'provider_registry.pagination_footer(pagination' in registry


def test_kubernetes_validation_copy_is_compact_without_changing_capability_or_rbac_contract() -> None:
    from jinja2 import Environment

    capability = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/'
        '_capability_workspace.html'
    )
    rbac = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/'
        '_capsule_rbac_bootstrap.html'
    )
    shared_readiness = read('app/templates/integrations/components/_capability_readiness.html')

    Environment().parse(capability)
    Environment().parse(rbac)

    assert "'label': 'Required Blocks'" in capability
    assert "'description': 'Blocked by API discovery or RBAC.'" in capability
    assert 'Core capability contracts blocked by API discovery or RBAC.' not in capability
    assert "'value': blocked_features|length" in capability
    assert "'tone': 'critical' if blocked_features else 'normal'" in capability
    assert 'capability_readiness.render(' in capability
    assert 'data-kaori-provider-capability-readiness' in shared_readiness

    assert 'Capsule Cluster RBAC Bootstrap' in rbac
    assert 'Reusable ClusterRoles for governed Capsule Access Grants.' in rbac
    assert 'Provision once per cluster and reuse across Tenants.' not in rbac
    assert 'Check RBAC' in rbac
    assert 'Bootstrap Missing Roles' in rbac
    assert 'name="confirm_cluster_rbac"' in rbac
    assert 'data-capsule-rbac-bootstrap' in rbac
    assert "{% include 'components/operation_feedback_oob.html' %}" in rbac

    assert 'metric.description' in shared_readiness
    assert 'whitespace-nowrap' not in shared_readiness
    assert 'text-ellipsis' not in rbac
    assert 'aria-describedby="capsule-rbac-bootstrap-description"' in rbac
    assert '<p id="capsule-rbac-bootstrap-description"' in rbac
    assert 'class="mt-1 max-w-2xl text-xs leading-5 text-content-secondary"' in rbac


def test_kubernetes_connection_registry_cells_follow_header_semantics() -> None:
    """Read-only row identity and timestamp remain readable at narrow widths."""

    from jinja2 import Environment

    registry = read(
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_registry.html'
    )
    Environment().parse(registry)
    populated = registry.split('{% for row in rows %}', 1)[1].split('{% else %}', 1)[0]
    cells = populated.split('<td class="{{ table_ui.cell_classes() }}"')
    assert len(cells) == 6

    # Connection: canonical cluster identity and environment, not an API URL.
    assert '{{ row.cluster_name }}' in cells[1]
    assert '{{ row.environment }}' in cells[1]
    assert '{{ row.server }}' not in cells[1]
    assert 'integration_ui.palette_icon("server-cog", connection_icon_tone)' in cells[1]

    # Endpoint / Scope: complete provider endpoint plus owning API context.
    assert '{{ row.server }}' in cells[2]
    assert 'Kubernetes API' in cells[2]
    assert '{{ row.environment }}' not in cells[2]
    assert '[overflow-wrap:anywhere]' in cells[2]
    assert 'truncate' not in cells[2]

    # Readiness: full observed time, accessible label, no redundant visible prefix.
    assert 'integration_status(row.readiness, display="indicator")' in cells[3]
    assert '<span class="sr-only">Last validation:</span> {{ row.last_validated_at }}' in cells[3]
    assert 'title="Last validation: {{ row.last_validated_at }}"' in cells[3]
    assert 'Validated {{ row.last_validated_at }}' not in cells[3]

    assert '{{ row.compatibility_profile or "Validation Required" }}' in cells[4]
    assert '{{ row.version or "Version not discovered" }}' in cells[4]
    assert "table_label.count_text(row.source_binding_count, 'Source')" in cells[5]

    assert 'provider_registry.connection_registry_colgroup()' in registry
    assert 'provider_registry.pagination_footer(pagination,' in registry
    assert "url_for('integrations.kubernetes_detail', cluster_id=row.cluster_id)" in registry
    assert 'table-fixed' not in registry
