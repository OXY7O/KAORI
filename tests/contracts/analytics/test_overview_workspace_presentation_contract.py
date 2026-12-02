import re
from pathlib import Path

OVERVIEW_ROOT = Path('app/templates/kubernetes/analytics/overview')


def read(relative: str) -> str:
    return (OVERVIEW_ROOT / relative).read_text(encoding='utf-8')


def has_jinja_assignment(source: str, variable: str, value: str) -> bool:
    pattern = r'{%\s*set\s+' + re.escape(variable) + r"\s*=\s*([\"'])" + re.escape(value) + r'\1\s*%}'
    return re.search(pattern, source) is not None


def test_kubernetes_overview_title_labels_cover_all_tabs_and_unavailable_states() -> None:
    """#5845: title-owned Guides remain visible with and without worker snapshots."""
    from jinja2 import Environment, FileSystemLoader

    environment = Environment(loader=FileSystemLoader('app/templates'), autoescape=True)
    panel_labels = {
        'partials/_resource_snapshot.html': 'usage',
        'partials/_capacity_snapshot.html': 'capacity',
        'partials/_workload_snapshot.html': 'workload',
        'partials/_storage_snapshot.html': 'storage',
        'partials/_top_consumers_snapshot.html': 'consumers',
        'partials/_forecast_snapshot.html': 'forecast',
        'partials/_alerts_snapshot.html': 'alerts',
        'partials/_actionable_recommendation_summary.html': 'actions',
        'partials/_recommendations.html': 'guidance',
    }
    for filename, key in panel_labels.items():
        source = read(filename)
        environment.parse(source)
        assert 'components/table_label.html' in source
        assert 'components/info_tip.html' in source
        assert source.count('info_tip.render(') == 1
        assert "variant='guide'" in source
        assert f'kubernetes-analytics-overview-{key}-guide' in source
        assert 'overview_surface.snapshot_header_classes()' in source
        if 'overview_surface.metric_grid_classes(' in source:
            assert source.index('{{ overview_' + key + '_guide }}') < source.index(
                'overview_surface.metric_grid_classes('
            )
        accessory = '{{ overview_' + key + '_guide }}'
        accessory_index = source.index(accessory)
        title_group = source[source.rindex('</h2>', 0, accessory_index) : accessory_index]
        result_macro = 'metadata_label' if key in {'consumers', 'guidance'} else 'status_label'
        assert 'table_label.' + result_macro + '(' in title_group, filename
        assert source[accessory_index : source.index('</div>', accessory_index)].strip() == accessory
        if key not in {'actions', 'guidance'}:
            assert (
                "title_accessory=table_label.status_label('Snapshot Unavailable', 'unknown', size='compact') ~ "
                + 'overview_' + key + '_guide'
            ) in source

    controls = read('partials/_health_summary.html')
    overview = read('index.html')
    environment.parse(controls)
    environment.parse(overview)
    assert 'title_accessory=analytics_controls_guide' in controls
    assert "info_tip.render('kubernetes-analytics-overview-controls-guide'" in controls
    assert controls.index("table_label.metadata_label('Evidence Readiness', size='compact')") < controls.index(
        "info_tip.render('kubernetes-analytics-overview-controls-guide'"
    )
    assert "table_label.metadata_label(health_signals|length ~ ' Health Signals', size='compact')" in controls
    assert "table_label.metadata_label(overview_tabs|length ~ ' Views', size='compact')" in overview
    assert "variant='guide'" in overview
    assert overview.index("table_label.metadata_label(overview_tabs|length ~ ' Views'") < overview.index(
        "info_tip.render('kubernetes-analytics-overview-workspace-guide'"
    )
    assert controls.index("table_label.metadata_label(health_signals|length ~ ' Health Signals'") < controls.index(
        "info_tip.render('kubernetes-analytics-overview-health-guide'"
    )
    assert "variant='guide'" in controls
    assert 'Overview' in overview and 'data-analytics-tabset' in overview
    assert 'hx-get="{{ url_for(' in overview
    assert 'Review headroom, forecasts, and alerts before scheduling remediation.' in controls
    assert 'Compare the affected domain with current headroom' not in controls

    shared_source = Path('app/templates/analytics/components/_analysis_surfaces.html').read_text(encoding='utf-8')
    environment.parse(shared_source)
    assert (
        "macro snapshot_unavailable(panel, title, description, icon='database-zap', title_accessory='')"
        in shared_source
    )
    assert '{{ title_accessory }}' in shared_source
    rendered = environment.from_string(
        "{% import 'analytics/components/_analysis_surfaces.html' as surface %}"
        "{{ surface.snapshot_unavailable('usage', 'Example', 'Missing evidence',"
        " title_accessory='Guide') }}"
    ).render()
    assert 'Guide' in rendered
    assert 'Snapshot Unavailable' in rendered
    assert 'Missing evidence' in rendered
    default_rendered = environment.from_string(
        "{% import 'analytics/components/_analysis_surfaces.html' as surface %}"
        "{{ surface.snapshot_unavailable('usage', 'Example', 'Missing evidence') }}"
    ).render()
    assert 'Guide' not in default_rendered
    assert 'Snapshot Unavailable' in default_rendered


def test_overview_controls_and_readiness_follow_shared_analytics_standard() -> None:
    source = read('partials/_health_summary.html')
    hero = read('partials/_hero.html')

    assert 'class="space-y-6"' in source
    assert 'shared_readiness.frame(' in source
    assert "eyebrow='Analytics Overview'" in source
    assert "'Analytics Controls & Data Readiness'" in source
    assert 'id="analytics-overview-filter"' in source
    assert 'shared_readiness.selector(' in source
    assert 'shared_readiness.controls_grid()' in source
    assert 'shared_readiness.readiness_grid()' in source
    assert 'payload.allowed_time_ranges' in source
    assert 'analytics_workspace.metrics_source_card(payload.metrics_source)' in source
    assert 'embedded=true' not in source
    assert 'payload.last_analyzed_at' not in source
    assert 'Latest Analytics Data Snapshot' in source
    assert 'Committed worker datasets used by the overview tabs.' in source
    assert 'coverage=' in source
    assert 'id="analytics-overview-filter"' not in hero


def test_metrics_source_status_uses_one_canonical_card_contract() -> None:
    source = Path('app/templates/kubernetes/analytics/components/_metrics_source_status.html').read_text(
        encoding='utf-8'
    )

    assert 'macro render(status' in source
    assert 'shared_readiness.source_card(' in source
    assert 'metric_source_state=status.state' in source
    assert "first_icon='zap'" in source
    assert "second_icon='clock-3'" in source
    assert 'Metrics Source Status' in source
    assert 'Query Ready' in source
    assert 'Query Degraded' in source
    assert 'Response' in source
    assert 'Checked At' in source
    assert 'flat=' not in source
    assert 'compact=' not in source


def test_overview_major_sections_reuse_shared_intro_outside_cards() -> None:
    """#4736 Visual UAT: contextual introductions before Health and Analytics tabs."""
    from jinja2 import Environment

    health = read('partials/_health_summary.html')
    overview = read('index.html')

    for source in (health, overview):
        Environment(autoescape=True).parse(source)
        assert '{% import "components/section_intro.html" as section_intro %}' in source
        assert source.count('section_intro.render(') == 1
        assert 'section class="space-y-4"' in source

    assert health.index('</form>') < health.index('section_intro.render(')
    assert health.index('section_intro.render(') < health.index(
        '<section class="{{ overview_surface.snapshot_shell_classes() }}">'
    )
    assert 'aria-labelledby="analytics-overview-health-review-heading"' in health
    assert "'Operational Health Review'" in health
    assert 'evidence coverage, and priority risks' in health
    assert health.count('Operational Health Summary</h2>') == 1
    assert "health_signals|length ~ ' Health Signals'" in health

    assert overview.index('id="overview-health-summary"') < overview.index('section_intro.render(')
    assert overview.index('section_intro.render(') < overview.index('id="analytics-overview-workspace"')
    assert 'aria-labelledby="analytics-overview-domain-review-heading"' in overview
    assert "'Explore Analytics Domains'" in overview
    assert 'committed evidence, operational signals' in overview
    assert overview.count('Analytics Overview Workspace</h2>') == 1
    assert overview.count('content_tabs.render_buttons(') == 1
    assert 'hx-trigger="load delay:150ms once"' in overview
    assert 'hx-trigger="kaori:analytics-tab-activated once"' in overview


def test_operational_health_summary_has_separate_vertical_rhythm() -> None:
    source = read('partials/_health_summary.html')

    assert source.count('<section class="{{ overview_surface.snapshot_shell_classes() }}"') == 1
    assert 'shared_readiness.frame(' in source
    assert 'class="space-y-6"' in source
    assert 'Operational Health Summary' in source
    assert "health_signals|length ~ ' Health Signals'" in source
    assert 'grid gap-px bg-outline-subtle sm:grid-cols-2 lg:grid-cols-3' in source
    assert 'Operational Reading' in source
    assert 'Recommended Review Path' in source


def test_overview_workspace_splits_long_domains_into_dedicated_tabs() -> None:
    source = read('index.html')

    assert 'id="analytics-overview-workspace"' in source
    assert 'embedded=true' in source
    assert 'class="p-4 sm:p-5"' in source
    assert 'show_badges=false' in source
    assert 'nowrap=true' in source

    for tab_id, label in (
        ('utilization', 'Usage'),
        ('capacity', 'Capacity'),
        ('workloads', 'Workload'),
        ('storage', 'Storage'),
        ('consumers', 'Consumers'),
        ('forecast', 'Forecast'),
        ('alerts', 'Alerts'),
        ('action-summary', 'Actions'),
        ('recommendations', 'Guidance'),
    ):
        assert f"('{tab_id}', '{label}'" in source

    assert '{% for tab in overview_tabs %}' in source
    assert 'id="overview-content-panel-{{ tab_id }}"' in source

    for old_label in (
        'Resource & Capacity',
        'Workloads & Storage',
        'Forecast & Signals',
        'Actions & Recommendations',
    ):
        assert old_label not in source


def test_overview_domain_snapshots_are_informative_and_compact() -> None:
    expectations = {
        'partials/_resource_snapshot.html': (
            'Current Resource Pressure',
            'Pressure Posture',
            'How To Read',
            'What To Do',
        ),
        'partials/_capacity_snapshot.html': (
            'Worker Capacity Snapshot',
            'How To Read',
            'Recommended Action',
        ),
        'partials/_workload_snapshot.html': (
            'Resource Governance Signals',
            'Request Coverage',
            'Limit Policy',
            'Recommended Action',
        ),
        'partials/_storage_snapshot.html': (
            'PVC Capacity Utilization',
            'Storage Risk Context',
            'Recommended Action',
        ),
        'partials/_alerts_snapshot.html': (
            'Alert Triage Queue',
            'Immediate Review',
            'Planned Follow-Up',
            'Anomaly Context',
        ),
        'partials/_actionable_recommendation_summary.html': (
            'Recommendation Source Queue',
            'Operational Triage',
            'Before Execution',
            'Next Review Focus',
            'Decision Principle',
        ),
    }

    for relative, markers in expectations.items():
        source = read(relative)
        assert 'rounded-2xl border border-brand-outline bg-kaori-primary' not in source
        assert 'overview_surface.snapshot_shell_classes()' in source
        assert 'overview_surface.snapshot_header_classes()' in source
        assert 'overview_surface.snapshot_header_icon_classes()' in source
        for marker in markers:
            assert marker in source


def test_utilization_pressure_visual_is_not_compressed_into_small_cards() -> None:
    source = read('partials/_resource_snapshot.html')

    assert 'xl:grid-cols-12' in source
    assert 'xl:col-span-8' in source
    assert 'xl:col-span-4' in source
    assert 'Headroom' in source
    assert 'Normal · Below 75%' in source
    assert 'Warning · 75% To 90%' in source
    assert 'Critical · Above 90%' in source
    assert 'grid-cols-4 gap-3' not in source


def test_forecast_snapshot_uses_one_chart_and_one_resource_outlook() -> None:
    source = read('partials/_forecast_snapshot.html')
    shared_chart = Path('app/templates/components/forecast_projection_chart.html').read_text(encoding='utf-8')

    assert 'Combined Forecast Projection' in source
    assert 'Resource Outlook' in source
    assert 'How To Read' in source
    assert 'What To Do' in source
    assert 'components/forecast_projection_chart.html' in source
    assert 'forecast_projection_chart.render(' in source
    assert 'Warning 75%' in shared_chart
    assert 'Critical 90%' in shared_chart
    assert source.count('<svg') == 0
    assert shared_chart.count('<svg') == 1
    assert 'Trend Interpretation' not in source


def test_top_consumers_use_calm_ranked_surfaces_without_divider_noise() -> None:
    source = read('partials/_top_consumers_snapshot.html')

    assert 'Top Consumer Snapshot' in source
    assert 'Ranked Records' in source
    assert 'grid gap-4 p-4 sm:p-5 lg:grid-cols-2' in source
    assert '2xl:grid-cols-4' not in source
    assert '<ol class="space-y-2 p-3 sm:p-4"' in source
    assert "overview_surface.ranked_item_classes('px-3 py-2.5 transition-colors hover:bg-kaori-mist')" in source
    assert 'overview_surface.snapshot_shell_classes()' in source
    assert 'min-w-0 overflow-hidden rounded-xl border border-outline-default bg-surface-card' in source
    assert 'accent_classes' not in source
    assert 'border-violet-' not in source
    assert 'border-cyan-' not in source
    assert 'border-emerald-' not in source
    assert 'border-amber-' not in source
    assert 'bg-violet-' not in source
    assert 'bg-cyan-' not in source
    assert 'bg-emerald-' not in source
    assert 'bg-amber-' not in source
    assert 'text-violet-' not in source
    assert 'text-cyan-' not in source
    assert 'text-emerald-' not in source
    assert 'text-amber-' not in source
    assert 'border border-outline-subtle bg-surface-hover' in source
    assert 'Compute Demand' in source
    assert 'Working Set' in source
    assert 'Persistent Storage' in source
    assert 'Workload Density' in source
    assert 'components/states/_empty_state.html' in source
    assert has_jinja_assignment(source, 'empty_state_label', 'Sync Required')
    assert "overview_surface.empty_evidence_classes('m-3 px-4 py-6 text-center sm:m-4')" not in source
    assert 'break-words text-sm font-semibold' in source
    assert 'progress_bar' not in source
    assert 'divide-y divide-outline-subtle' not in source
    assert 'truncate' not in source
    assert 'How To Read' in source
    assert 'Recommended Action' in source


def test_action_summary_fills_triage_column_with_execution_context() -> None:
    source = read('partials/_actionable_recommendation_summary.html')

    assert 'Before Execution' in source
    assert 'Confirm Accountable Owner' in source
    assert 'Validate Current Evidence' in source
    assert 'Prepare Change And Rollback' in source
    assert 'Next Review Focus' in source
    assert 'highest_source.label' in source
    assert 'highest_source.count' in source


def test_overview_recommendations_are_always_visible_and_paginated() -> None:
    for filename in (
        'partials/_actionable_recommendation_summary.html',
        'partials/_recommendations.html',
    ):
        source = read(filename)
        assert '<details' not in source
        assert '<summary' not in source
        assert 'group-open:' not in source

    recommendations = read('partials/_recommendations.html')
    assert 'data-kaori-recommendation-pager' in recommendations
    assert 'data-page-size="3"' in recommendations
    assert "recommendation_pager.controls(recommendations|length, 'Actions', 3)" in recommendations


def test_overview_hero_uses_canonical_lazy_context_card_body() -> None:
    source = read('partials/_hero_posture.html')
    loading = read('partials/_hero_posture_loading.html')
    shared_hero = Path('app/templates/components/page_hero.html').read_text(encoding='utf-8')

    for template in (source, loading):
        assert 'page_hero.context_card_body(' in template
        assert "'Open Cluster Integrations'" in template
        assert template.count("('") >= 2
        assert 'context_posture_header' not in template
        assert 'context_posture_note' not in template
        assert 'context_bottom_notice' not in template

    assert 'macro context_card_body' in shared_hero
    assert 'metrics[:2]' in shared_hero


def test_overview_readiness_and_interpretation_surface_hierarchy_is_canonical() -> None:
    health = read('partials/_health_summary.html')
    resource = read('partials/_resource_snapshot.html')
    capacity = read('partials/_capacity_snapshot.html')
    workload = read('partials/_workload_snapshot.html')
    top_consumers = read('partials/_top_consumers_snapshot.html')
    surfaces = Path('app/templates/analytics/components/_analysis_surfaces.html').read_text(encoding='utf-8')

    assert 'analytics_workspace.metrics_source_card(payload.metrics_source)' in health
    assert 'shared_readiness.snapshot_card(' in health
    assert 'overview_surface.attention_strip_classes()' in health
    assert 'overview_surface.interpretation_grid_classes()' in health
    assert 'bg-surface-card' in surfaces
    assert 'bg-surface-muted' in surfaces
    assert (
        "overview_surface.context_panel_classes('border-t border-outline-subtle px-4 py-4 sm:px-5 xl:col-span-4"
        in resource
    )
    assert 'overview_surface.interpretation_grid_classes()' in resource
    assert 'overview_surface.interpretation_grid_classes()' in capacity
    assert 'overview_surface.interpretation_callout' in workload
    assert 'overview_surface.interpretation_grid_classes()' in top_consumers


def test_overview_status_tones_use_shared_semantic_normalization() -> None:
    health = read('partials/_health_summary.html')
    resource = read('partials/_resource_snapshot.html')
    capacity = read('partials/_capacity_snapshot.html')
    workload = read('partials/_workload_snapshot.html')
    storage = read('partials/_storage_snapshot.html')
    action_summary = read('partials/_actionable_recommendation_summary.html')
    recommendations = read('partials/_recommendations.html')
    table_label = Path('app/templates/components/table_label.html').read_text(encoding='utf-8')

    assert 'table_label.semantic_tone(signal.tone or signal.status)|trim' in health
    assert 'table_label.semantic_tone(item.tone or item.status)|trim' in health
    assert 'table_label.semantic_tone(item.tone or item.status)|trim' in resource
    assert 'table_label.semantic_tone(item.tone or item.status)|trim' in capacity
    assert 'table_label.semantic_tone(workload.tone or workload.status)|trim' in workload
    assert 'table_label.semantic_tone(storage.tone or storage.status)|trim' in storage
    assert 'table_label.semantic_tone(summary.tone or summary.status)|trim' in action_summary
    assert 'table_label.semantic_tone(recommendation.severity_tone or recommendation.severity)|trim' in recommendations
    for alias in ('green', 'amber', 'red', 'gray', 'blue', 'purple'):
        assert alias in table_label


def test_overview_loading_tracker_reports_real_lazy_section_progress() -> None:
    index = read('index.html')
    hero = read('partials/_hero.html')
    tracker = read('partials/_load_tracker.html')
    oob = read('partials/_composite_tabs_oob.html')
    shared = Path('app/templates/analytics/components/_section_load_tracker.html').read_text(encoding='utf-8')
    runtime = Path('app/static/js/analytics/section_load_tracker.js').read_text(encoding='utf-8')
    health = read('partials/_health_summary.html')
    loading_bar = Path('app/templates/components/loading_bar.html').read_text(encoding='utf-8')
    stylesheet = Path('frontend/styles.css').read_text(encoding='utf-8')

    assert 'kubernetes/analytics/overview/partials/_load_tracker.html' in index
    assert 'data-overview-lazy-section="true"' in index
    assert 'data-overview-lazy-section="true"' not in hero
    assert 'data-overview-load-state="idle"' in index
    assert 'hx-trigger="load delay:150ms once"' in index
    assert 'hx-trigger="kaori:analytics-tab-activated once"' in index
    assert 'data-overview-composite-dependent="true"' in index
    assert 'data-overview-load-state="loaded"' in oob
    assert 'data-overview-refresh-request="true"' in health
    assert 'section_tracker.render' in tracker
    assert 'data-analytics-section-load-tracker' in shared
    assert '<script' not in tracker
    assert "document.body.addEventListener('htmx:beforeRequest'" in runtime
    assert "document.body.addEventListener('htmx:afterSettle'" in runtime
    assert 'Requested Sections' in runtime
    assert "setState(section, 'failed')" in runtime
    assert "filename='js/analytics/section_load_tracker.js'" in index
    assert 'kaori-loading-bar-segment' in loading_bar
    assert '@keyframes kaori-loading-bar-indeterminate' in stylesheet


def test_capacity_is_the_shared_overview_snapshot_style_baseline() -> None:
    surfaces = Path('app/templates/analytics/components/_analysis_surfaces.html').read_text(encoding='utf-8')
    panel_files = (
        'partials/_resource_snapshot.html',
        'partials/_capacity_snapshot.html',
        'partials/_workload_snapshot.html',
        'partials/_storage_snapshot.html',
        'partials/_top_consumers_snapshot.html',
        'partials/_forecast_snapshot.html',
        'partials/_alerts_snapshot.html',
        'partials/_actionable_recommendation_summary.html',
        'partials/_recommendations.html',
    )

    for marker in (
        'macro snapshot_shell_classes',
        'macro snapshot_header_classes',
        'macro snapshot_header_icon_classes',
        'macro metric_grid_classes',
        'macro metric_icon_classes',
        'macro semantic_icon_classes',
        'macro metric_cell_classes',
        'macro ranked_item_classes',
        'macro guidance_card_classes',
    ):
        assert marker in surfaces

    for relative in panel_files:
        source = read(relative)
        assert 'data-analytics-overview-panel=' in source
        assert 'overview_surface.snapshot_shell_classes()' in source
        assert 'overview_surface.snapshot_header_classes()' in source
        assert 'overview_surface.snapshot_header_icon_classes()' in source

    for relative in (
        'partials/_resource_snapshot.html',
        'partials/_capacity_snapshot.html',
        'partials/_workload_snapshot.html',
        'partials/_storage_snapshot.html',
        'partials/_forecast_snapshot.html',
        'partials/_alerts_snapshot.html',
        'partials/_actionable_recommendation_summary.html',
    ):
        source = read(relative)
        assert 'overview_surface.metric_grid_classes(' in source
        assert 'overview_surface.metric_cell_classes()' in source


def test_primary_overview_evidence_stays_bright_and_guidance_is_bounded() -> None:
    consumers = read('partials/_top_consumers_snapshot.html')
    forecast = read('partials/_forecast_snapshot.html')
    storage = read('partials/_storage_snapshot.html')
    alerts = read('partials/_alerts_snapshot.html')
    action_summary = read('partials/_actionable_recommendation_summary.html')

    assert "overview_surface.ranked_item_classes('px-3 py-2.5 transition-colors hover:bg-kaori-mist')" in consumers
    assert "surface_classes='bg-surface-card'" in forecast
    assert 'overview_surface.interpretation_callout' in forecast
    assert 'overview_surface.guidance_card_classes' in storage
    assert 'overview_surface.interpretation_callout' in alerts
    assert 'overview_surface.nested_evidence_card_classes' in action_summary
