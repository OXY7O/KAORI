from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_overview_uses_server_owned_accessible_workspace_navigation() -> None:
    overview = read('app/templates/integrations/overview.html')

    assert 'components/framed_workspace_tabs.html' in overview
    assert 'framed_workspace_tabs.render_navigation(' in overview
    component = read('app/templates/components/framed_workspace_tabs.html')
    assert 'data-kaori-tab-variant="framed-workspace-v2-server"' in component
    assert "prefix='integration-overview'" in overview
    assert "hx_target='#integration-workspace'" in overview
    assert "hx_select='#integration-workspace'" in overview
    assert "allowedTabs: ['catalog', 'runtime', 'coverage']" not in overview
    assert 'moveTab(currentTab, direction, prefix)' not in overview
    for key in ('catalog', 'runtime', 'coverage'):
        assert f'id="integration-overview-panel-{key}"' in overview
        assert f'data-integration-overview-workspace="{key}"' in overview
        assert f"url_for('integrations.overview', tab='{key}')" in overview
    assert 'rounded-xl border border-kaori-primary/20 bg-kaori-soft p-1.5' not in overview


def test_runtime_summary_uses_filtered_scope_and_runtime_health_is_not_inferred() -> None:
    service = read('app/integrations/service.py')
    workspace = read('app/integrations/overview_workspace.py')

    assert "'runtime_global_stats': global_stats" in workspace
    assert "'runtime_stats': filtered_stats" in workspace
    assert 'global_stats = runtime_stats(fleet)' in workspace
    assert 'filtered_stats = runtime_stats(selected)' in workspace
    assert "'runtime_scope_label': _runtime_scope_label(" in workspace
    assert "else ('healthy' if cluster.status == 'connected' else 'not_observed')" not in service
    assert "'health_status': observation.health_status if observation else 'not_observed'" in service
    assert "'observed_at': observation.observed_at if observation else None" in service


def test_runtime_observation_lookup_is_latest_per_target_in_database() -> None:
    service = read('app/integrations/service.py')
    lookup = service.split('def _latest_runtime_observations', 1)[1].split('def _runtime_overview_rows', 1)[0]

    assert 'func.row_number()' in lookup
    assert '.over(' in lookup
    assert 'IntegrationRuntimeObservation.integration_type' in lookup
    assert 'IntegrationRuntimeObservation.instance_id' in lookup
    assert '.where(ranked.c.row_number == 1)' in lookup
    assert 'IntegrationRuntimeObservation.query.order_by(' not in lookup


def test_runtime_filters_auto_refresh_in_one_row_without_action_buttons() -> None:
    runtime = read('app/templates/integrations/partials/_runtime_overview.html')

    assert 'hx-trigger="change delay:100ms"' in runtime
    assert 'table_ui.filter_layout_classes()' in runtime
    assert 'md:grid-cols-3' not in runtime
    assert runtime.count('table_ui.filter_select_classes()') == 3
    assert 'Apply Filters' not in runtime
    assert '>Reset<' not in runtime


def test_runtime_records_use_inventory_table_and_shared_modal_details() -> None:
    runtime = read('app/templates/integrations/partials/_runtime_overview.html')
    modal = read('app/templates/integrations/partials/_runtime_overview_modal.html')
    routes = read('app/integrations/routes.py')

    assert 'components/table.html' in runtime
    assert 'table-fixed' in runtime
    assert '<col class="w-[10%]">' in runtime
    assert 'table_ui.cell_classes(true) }} whitespace-nowrap' in runtime
    assert "table_ui.table_classes('min-w-[78rem]')" not in runtime
    assert 'record_actions.view_more(' in runtime
    assert "role='runtime-overview'" in runtime
    assert 'integration-runtime-modal-host' in runtime
    assert 'expandable_row' not in runtime
    assert 'record_detail_modal.render(' in modal
    assert 'data-kaori-runtime-overview-modal' in modal
    assert "'integrations/partials/_runtime_overview_modal.html'" in routes


def test_runtime_footer_uses_standard_showing_and_rows_copy() -> None:
    runtime = read('app/templates/integrations/partials/_runtime_overview.html')
    registry = read('app/templates/integrations/components/_provider_registry.html')

    assert "item_label='Integration'" in runtime
    assert 'provider_registry.pagination_footer(' in runtime
    assert '>Rows</span>' in registry
    assert 'pagination.start_item' in registry
    assert 'pagination.end_item' in registry
    assert 'pagination.total_items' in registry


def test_runtime_htmx_route_is_limited_to_its_own_target() -> None:
    routes = read('app/integrations/routes.py')

    assert "htmx_target() == 'integration-runtime-overview'" in routes
    assert "and context['active_tab'] == 'runtime'" in routes
    assert "@integrations_bp.get('/runtime/<string:detail_key>/details')" in routes


def test_portfolio_and_domain_coverage_use_neutral_card_semantics() -> None:
    overview = read('app/templates/integrations/overview.html')
    service = read('app/integrations/service.py')

    for label in ('Configured Targets', 'Ready for Use', 'Readiness Review', 'Not Configured'):
        assert label in overview
    assert 'Connection and Authority Boundary' not in overview
    assert 'Integration Portfolio Overview' not in overview
    assert 'Integration Domain Coverage' in overview
    assert 'Available Domains' in overview
    assert 'Planned Domains' in overview
    assert 'Provider Workspaces' in overview
    assert 'Ready Coverage' in overview
    assert 'Planned Provider Ownership' in overview
    assert 'Coverage Boundary' not in overview
    assert "info_tip.render('integration-domain-coverage-guide'," in overview
    assert "coverage|selectattr('lifecycle', 'equalto', 'available')|list" in overview
    assert 'No targets registered' in overview
    assert 'integration_status(item.posture_state, item.posture_label' in overview
    assert "coverage|rejectattr('lifecycle', 'equalto', 'available')|list" in overview
    assert 'coverage_stats.available_domains' in overview
    assert "table_ui.table_classes('min-w-[56rem]')" not in overview
    assert 'for domain in ordered_domain_definitions()' in service
    assert 'for module in registry.all()' in service
    assert "'category': module.domain.label" in service
    assert "'capability': module.capability.label" in service
    assert 'capability_definitions_for_domain(domain.key)' in service
    assert 'Compute & Infrastructure' not in service
    assert 'Vault · OpenBao' not in service
    assert "'readiness_percent'" in service
    assert "'degraded': summary['degraded']" in service
    assert "'blocked': summary['blocked']" in service
    assert "'attention_targets'" in service


def test_zero_capability_attention_has_human_readable_copy() -> None:
    from app.integrations.overview_extensions import _capability_attention_display

    assert _capability_attention_display(0) == 'No Capability Attention'
    assert _capability_attention_display(1) == '1 Item Needs Attention'
    assert _capability_attention_display(3) == '3 Items Need Attention'


def test_integration_overview_uses_violet_identity_icons_and_semantic_status_badges() -> None:
    workspace = read('app/templates/integrations/components/_workspace.html')
    overview = read('app/templates/integrations/overview.html')
    runtime = read('app/templates/integrations/partials/_runtime_overview.html')

    assert 'macro palette_icon_classes' in workspace
    assert 'macro palette_icon(' in workspace
    assert 'border-brand-outline bg-kaori-soft text-kaori-primary' in workspace
    assert 'data-kaori-integration-overview-violet-icons' in overview
    assert 'data-kaori-runtime-overview-violet-icons' in runtime

    # Identity and navigation icons stay in the KAORI violet family.
    assert "palette_icon(item.icon, 'brand', size='lg')" in overview
    assert "palette_icon(item.icon, 'brand')" in overview
    assert "palette_icon('layout-grid', 'brand', size='lg')" in overview
    assert "palette_icon('blocks', 'brand', size='lg')" in overview
    assert "palette_icon('package-search', 'brand', size='lg')" in overview
    assert "palette_icon(row.provider_icon, 'brand', size='lg', rounded='md')" in runtime
    assert 'provider_icon_tone' not in overview
    assert 'provider_icon_tone' not in runtime
    assert 'domain_icon_tone' not in overview

    # Summary cards use violet identity icons; condition meaning remains in semantic labels.
    assert "metric_card('Ready for Use'" in overview and "'badge-check', 'brand')" in overview
    assert "metric_card('Readiness Review'" in overview and "'scan-search', 'brand')" in overview
    assert "metric_card('Not Configured'" in overview and "'circle-dashed', 'brand')" in overview
    for label in ('Healthy', 'Degraded', 'Unhealthy', 'Not Observed', 'Capability Attention'):
        assert f"('{label}', runtime_stats." in runtime
    assert runtime.count("'brand')") >= 5

    # Semantic status adapter remains responsible for ready/warning/error meaning.
    assert 'integration_status(' in overview
    assert "integration_status(row.health_status, display='indicator')" in runtime


def test_integration_overview_uses_canonical_label_roles() -> None:
    overview = read('app/templates/integrations/overview.html')
    runtime = read('app/templates/integrations/partials/_runtime_overview.html')
    adapter = read('app/templates/integrations/components/_semantic_status.html')

    assert 'components/table_label.html' in overview
    assert 'components/table_label.html' in runtime

    # Context and count metadata use the shared metadata label. Only scope gets an icon.
    assert "table_label.metadata_label(available_provider_count ~ ' Providers'" in overview
    assert 'Planned Providers' not in overview
    assert "table_label.metadata_label(provider_name, size='compact')" in overview
    assert "table_label.metadata_label(runtime_scope_label, 'filter'" in runtime
    assert (
        "table_label.metadata_label(runtime_stats.total ~ ' of ' ~ runtime_global_stats.total ~ ' Targets'" in runtime
    )

    # Repeated lifecycle/readiness states use a semantic dot instead of a Lucide icon.
    assert "integration_status('ready', 'Available', display='indicator')" in overview
    assert "integration_status(row.health_status, display='indicator')" in runtime
    assert "integration_status(row.readiness, display='indicator')" in runtime

    # Planned lifecycle is text-first and page-local compact-label bundles are removed.
    assert "table_label.status_label('Planned', 'unknown'" in overview
    assert 'kaori-context-label inline-flex min-h-6' not in overview
    assert 'rounded-md bg-status-unknown-soft px-2 py-1 text-xs' not in overview

    # Adapter exposes explicit label roles while preserving audited legacy callers.
    assert "display='icon'" in adapter
    assert "display == 'indicator'" in adapter
    assert "display == 'text'" in adapter
    assert "display == 'special'" in adapter


def test_integration_overview_readiness_copy_is_explicit_and_actionable() -> None:
    overview = read('app/templates/integrations/overview.html')

    assert 'Validated targets eligible for governed use.' in overview
    for short_copy in (
        'Usable endpoint or Kubernetes connection.',
        'Disabled, degraded, blocked, or unvalidated.',
        'Connection setup incomplete or unusable.',
    ):
        assert short_copy in overview
    assert 'readiness validation cannot start until configuration is complete.' in overview
    assert 'Validated targets eligible for governed use' in overview


def test_overview_generic_instance_loader_does_not_drop_object_storage() -> None:
    extensions = read('app/integrations/overview_extensions.py')
    workspace = read('app/integrations/overview_workspace.py')

    assert (
        "SPECIALIZED_OVERVIEW_TYPES = frozenset({'container_orchestrator', 'metrics_source', 'alert_source'})"
        in extensions
    )
    assert "'object_storage'" not in extensions.split('SPECIALIZED_OVERVIEW_TYPES =', 1)[1].split('\n\n', 1)[0]
    assert 'IntegrationInstance.integration_type.in_(integration_types)' in extensions
    portfolio = read('app/integrations/overview_sql.py')
    runtime = read('app/integrations/overview_runtime_sql.py')
    minio = read('app/integrations/storage/object_storage/providers/minio/__init__.py')
    assert 'provider_counts, stats = overview_portfolio_counts()' in workspace
    assert 'identity.integration_type.in_([module.integration_type for module in modules])' in portfolio
    assert '~identity.integration_type.in_(specialized)' in portfolio
    assert 'for implementation in registry.implementations_for_type(module.integration_type):' in runtime
    assert 'implementation.runtime_overview_builder is None' in runtime
    assert 'runtime_overview_builder=build_runtime_overview_rows' in minio


def test_integration_hero_navigation_does_not_scroll_outer_shell() -> None:
    domain = read('app/templates/integrations/domain.html')
    hero = read('app/templates/integrations/partials/_hero.html')
    shell = read('app/templates/layouts/app.html')

    # A fragment on a cross-page link can scroll the outer, clipped app
    # viewport instead of the nested KAORI main scroller.
    assert "href=\"{{ url_for('integrations.overview', tab='runtime') }}\"" in domain
    assert '}}#integration-workspace"' not in domain
    assert '}}#integration-workspace"' not in hero
    assert "href=\"{{ url_for('integrations.overview', tab='runtime') }}\"" in hero
    assert "href=\"{{ url_for('integrations.overview', tab='catalog') }}\"" in hero

    # Retain existing HTMX partial replacement and server-owned runtime tab.
    assert 'hx-target="#integration-workspace"' in hero
    assert 'hx-select="#integration-workspace"' in hero
    assert 'hx-push-url="true"' in hero
    assert "hx_swap='outerHTML show:none'" in read('app/templates/integrations/overview.html')
    assert 'data-kaori-main-scroll' in shell
    assert 'h-full overflow-hidden' in shell


def test_integration_portfolio_snapshot_owns_metadata_and_workspace_guides() -> None:
    from jinja2 import Environment

    overview = read('app/templates/integrations/overview.html')
    sql = read('app/integrations/overview_sql.py')
    Environment().parse(overview)

    header = overview.split('aria-labelledby="integration-portfolio-title"', 1)[1].split(
        '<div class="{{ integration_ui.metric_grid_classes(4) }}">', 1
    )[0]
    assert '{% import "components/info_tip.html" as info_tip %}' in overview
    assert 'info_tip.render(' not in header
    assert "table_label.metadata_label(table_label.count_text(stats.total, 'Target') , icon='plug-zap')" in header
    catalog = overview.split('aria-labelledby="provider-catalog-title"', 1)[1].split('</header>', 1)[0]
    runtime = read('app/templates/integrations/partials/_runtime_overview.html')
    runtime_header = runtime.split('</header>', 1)[0]
    assert catalog.count("info_tip.render('integration-provider-catalog-guide'") == 1
    assert runtime_header.count("info_tip.render('integration-runtime-overview-guide'") == 1
    assert overview.count("info_tip.render('integration-domain-coverage-guide'") == 1
    for guide_header in (catalog, runtime_header):
        assert "variant='guide'" in guide_header
        assert "placement='right'" in guide_header
    assert "current_user.has_permission('jobs.view')" in header
    assert 'Review Jobs' in header

    assert "integration_ui.metric_card('Configured Targets', stats.configured" in overview
    assert "integration_ui.metric_card('Ready for Use', stats.ready" in overview
    assert "integration_ui.metric_card('Readiness Review', stats.readiness_review" in overview
    assert "integration_ui.metric_card('Not Configured', stats.not_configured" in overview

    for detail in (
        'Usable endpoint or Kubernetes connection.',
        'Disabled, degraded, blocked, or unvalidated.',
        'Connection setup incomplete or unusable.',
    ):
        assert detail in overview
        assert len(detail) <= 46
    for meaning in (
        'configuration alone is not readiness',
        'canonical active/enabled lifecycle and validated ready state',
        'still awaiting validation',
        'readiness validation cannot start',
        'External providers remain authoritative',
    ):
        assert meaning in catalog

    assert 'stats.ready' in overview
    assert 'validated' in overview.lower()
    assert 'whitespace-nowrap' not in header
    assert (
        'whitespace-nowrap'
        not in overview.split('<div class="{{ integration_ui.metric_grid_classes(4) }}">', 1)[1].split('</div>', 1)[0]
    )
    assert "totals['readiness_review']" in sql


def test_runtime_overview_lifecycle_action_moves_to_authorized_header() -> None:
    from jinja2 import Environment

    runtime = read('app/templates/integrations/partials/_runtime_overview.html')
    Environment().parse(runtime)

    header = runtime.split('<header', 1)[1].split('</header>', 1)[0]
    after_pagination = runtime.split('provider_registry.pagination_footer(runtime_pagination', 1)[1]

    assert header.count('Open Data Lifecycle') == 1
    assert "current_user.has_permission('platform_operations.view_data_lifecycle')" in header
    assert "url_for('platform_operations.data_lifecycle.index', domain='runtime_observation')" in header
    assert header.index('Open Data Lifecycle') < header.index('Reload Evidence')
    assert 'class="{{ table_ui.action_classes() }}"' in header
    assert 'Runtime Evidence Lifecycle' not in runtime
    assert 'Open Data Lifecycle' not in after_pagination
    assert 'data-kaori-runtime-overview-violet-icons' in runtime
    assert 'provider_registry.pagination_footer(runtime_pagination' in runtime
    assert '<div id="integration-runtime-modal-host"></div>' in runtime
    assert 'hx-target="#integration-runtime-overview"' in header
    assert 'hx-push-url="true"' in header
    assert 'No Integration Targets Registered' in runtime
    assert 'No Runtime Targets Match These Filters' in runtime


def test_runtime_overview_modal_uses_single_readable_evidence_context() -> None:
    from jinja2 import Environment

    modal = read('app/templates/integrations/partials/_runtime_overview_modal.html')
    Environment().parse(modal)

    assert 'record_detail_modal.render(' in modal
    assert 'data-kaori-runtime-overview-modal' in modal
    assert modal.count('data-kaori-runtime-overview-evidence-context') == 1
    assert 'data-kaori-runtime-overview-diagnostic-evidence' in modal
    assert 'data-kaori-runtime-overview-evidence-boundary' in modal
    assert 'data-kaori-runtime-overview-recommended-action' in modal
    assert modal.count('class="grid gap-px bg-outline-subtle sm:grid-cols-2"') == 1
    assert 'grid gap-px border-t border-outline-subtle bg-outline-subtle sm:grid-cols-2' in modal
    assert 'border-t border-outline-subtle px-4 py-4 sm:px-5' in modal

    for heading in (
        'Current Runtime Gate',
        'Capability Context',
        'Diagnostic Evidence',
        'Evidence Boundary',
        'Recommended Action',
    ):
        assert heading in modal

    assert "integration_status(detail.health_status, display='indicator')" in modal
    assert "integration_status(detail.readiness, display='indicator')" in modal
    assert "detail.capability_profile or 'Not Observed'" in modal
    assert 'detail.capability_attention_display' in modal
    assert "detail.message or 'No runtime or validation diagnostic message" in modal
    assert 'Runtime health comes only from a persisted observation.' in modal
    assert "if detail.health_status != 'healthy' else" in modal
    assert 'href="{{ workspace_url }}"' in modal
    assert '{{ workspace_label }}' in modal
    assert '[overflow-wrap:anywhere]' in modal
    assert 'bg-surface-hover' in modal
    assert "footer_text='Runtime evidence is persisted independently" in modal


def test_runtime_overview_metric_summary_is_inset_from_header_and_filters() -> None:
    from jinja2 import Environment

    runtime = read('app/templates/integrations/partials/_runtime_overview.html')
    workspace = read('app/templates/integrations/components/_workspace.html')
    Environment().parse(runtime)

    after_header = runtime.split('</header>', 1)[1]
    region = after_header.split('data-kaori-runtime-metrics-region', 1)[1].split(
        'table_ui.inventory_filter_bar_classes()', 1
    )[0]
    assert 'class="px-5 py-4 sm:px-6"' in after_header
    assert after_header.index('data-kaori-runtime-metrics-region') < after_header.index(
        'table_ui.inventory_filter_bar_classes()'
    )
    assert 'class="{{ integration_ui.metric_grid_classes(5) }}"' in region
    assert 'overflow-hidden rounded-xl border border-outline-subtle' in region
    assert 'metric_grid_classes(5) }} border-b border-outline-subtle' not in region
    assert 'integration_ui.metric_card(label, value, helper, icon, tone)' in region
    assert 'sm:grid-cols-2 xl:grid-cols-5' in workspace
    assert "('Healthy', runtime_stats.healthy" in region
    assert "('Degraded', runtime_stats.degraded" in region
    assert "('Unhealthy', runtime_stats.unhealthy" in region
    assert "('Not Observed', runtime_stats.not_observed" in region
    assert "('Capability Attention', runtime_stats.capability_attention" in region
    assert 'provider_registry.pagination_footer(runtime_pagination' in runtime
    assert 'hx-trigger="change delay:100ms"' in runtime
    assert 'Open Data Lifecycle' in runtime
    assert 'Reload Evidence' in runtime


def test_runtime_final_lock_checks_authorized_lifecycle_header_instead_of_legacy_footer() -> None:
    runtime = read('app/templates/integrations/partials/_runtime_overview.html')
    verifier = read('scripts/verify_integrations_final_lock.py')

    header = runtime.split('</header>', 1)[0]
    assert 'Open Data Lifecycle' in header
    assert 'Runtime Evidence Lifecycle' not in runtime
    assert "runtime_header = runtime_overview.split('</header>', 1)[0]" in verifier
    assert "'components/states/_empty_state.html'" in verifier
    assert 'No Integration Targets Registered' in verifier
    assert 'No Runtime Targets Match These Filters' in verifier
    assert "current_user.has_permission('platform_operations.view_data_lifecycle')" in verifier
    assert "url_for('platform_operations.data_lifecycle.index', domain='runtime_observation')" in verifier
    assert "runtime_header.count('Open Data Lifecycle') == 1" in verifier
    assert "'Reload Evidence' in runtime_header" in verifier
    assert "'Runtime Evidence Lifecycle' not in runtime_overview" in verifier
    assert 'provider_registry.pagination_footer(runtime_pagination' in verifier
    assert '<div id="integration-runtime-modal-host"></div>' in verifier
    assert 'Runtime Overview must expose authorized Data Lifecycle governance in header' in verifier
    assert "'Runtime Evidence Lifecycle' in runtime_overview" not in verifier


def test_provider_catalog_aligns_card_tracks_without_hiding_attention() -> None:
    from jinja2 import Environment

    overview = read('app/templates/integrations/overview.html')
    Environment().parse(overview)
    catalog = overview.split('{% for item in catalog', 1)[1].split('</article>', 1)[0]
    assert 'lg:row-span-5 lg:grid lg:grid-rows-subgrid lg:gap-y-0' in catalog
    tracks = ('identity', 'metrics', 'coverage', 'attention', 'action')
    offsets = [catalog.index(f'data-provider-card-track="{track}"') for track in tracks]
    assert offsets == sorted(offsets)
    assert catalog.count('data-provider-card-track=') == len(tracks)
    assert offsets[3] < catalog.index('{% if item.attention > 0 %}') < offsets[4]
    assert 'mt-auto' not in catalog
    assert 'line-clamp' not in catalog
    assert 'item.readiness_percent' in catalog
    assert 'item.total' in catalog and 'item.ready' in catalog
    assert 'url_for(item.workspace_endpoint)' in catalog


def test_overview_workspace_intro_owns_admin_origin_approval_navigation() -> None:
    overview = read('app/templates/integrations/overview.html')
    routes = read('app/integrations/routes.py')
    intro = overview.split('data-kaori-integration-overview-intro', 1)[1].split(
        '<section id="integration-workspace"', 1
    )[0]
    assert 'components/section_intro.html' in overview
    assert 'components/section_link_button.html' in overview
    assert "section_intro.render('Integration Workspace'" in intro
    assert 'Review providers, runtime readiness, and domain coverage.' in intro
    assert (
        "current_user.has_permission('integrations.manage') and current_user.has_permission('system.manage')" in intro
    )
    assert "section_link_button.render(url_for('integrations.origin_approvals')" in intro
    assert overview.count("url_for('integrations.origin_approvals')") == 1
    assert 'Manage Origin Approvals' not in overview
    assert overview.index('integration-portfolio-title') < overview.index('data-kaori-integration-overview-intro')
    assert "@integrations_bp.route('/origin-approvals', methods=['GET', 'POST'])" in routes
    assert (
        "@permission_required('integrations.manage')\n@permission_required('system.manage')\ndef origin_approvals"
        in routes
    )
