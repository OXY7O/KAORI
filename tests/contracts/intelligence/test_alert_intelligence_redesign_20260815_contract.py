from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_alert_intelligence_is_alert_operations_workspace() -> None:
    page = read('app/templates/intelligence/partials/_alert_intelligence_page.html')
    workspace = read('app/templates/intelligence/partials/_alert_intelligence_workspace.html')
    summary = read('app/templates/intelligence/partials/_alert_intelligence_summary.html')
    service = read('app/intelligence/alert_intelligence/service.py')

    assert 'Alert Operations' in page
    assert 'Review alerts, take ownership, track delivery, and verify recovery.' in page
    assert page.count('page_hero.meta_label(') == 3
    assert '_alert_intelligence_summary.html' in page
    assert '_alert_intelligence_workspace.html' in page
    assert "'resolved'" in service
    assert "if tab == 'history':" in service
    for label in ('Overview', 'Active Alerts', 'Routing & Channels', 'Templates', 'Silences', 'Resolved'):
        assert label in page
    for label in ('Active Alerts', 'Acknowledged', 'Silenced', 'Resolved Today'):
        assert label in summary
    assert 'components/workspace_tabs.html' in page
    assert 'workspace_tabs.render_navigation(' in page
    assert page.index('workspace_tabs.render_navigation(') < page.index('page_hero.shell_classes()')
    assert "hx_target='#alert-intelligence-page-content'" in page
    assert 'hx-sync="#alert-intelligence-page-content:replace"' in page
    assert 'content_tabs.render_links' not in workspace


def test_active_alert_filters_are_tab_local_auto_refresh_and_keep_clear_filters() -> None:
    workspace = read('app/templates/intelligence/partials/_alert_intelligence_workspace.html')
    active = read('app/templates/intelligence/partials/_alert_ops_active.html')

    context = read('app/templates/intelligence/partials/_alert_intelligence_context.html')
    context_form = read('app/templates/intelligence/partials/_alert_scope_form.html')
    assert 'data-kaori-native-dialog' in context
    assert 'Change Scope' in context
    assert 'id="alert-intelligence-context-form"' not in workspace
    assert 'id="alert-intelligence-context-form"' in context_form
    assert 'id="alert-intelligence-domain-select"' in context_form
    assert 'id="alert-intelligence-asset-select"' in context_form
    assert 'hx-trigger="submit"' in context_form
    assert 'name="domain"' in context_form
    assert 'name="asset"' in context_form
    assert 'Apply Scope' in context_form
    assert 'hx-trigger="change"' in context_form
    assert 'hx-params="tab,domain"' in context_form
    assert 'id="alert-operations-filter-form"' in active
    assert 'id="alert-operations-active-registry"' in active
    assert 'alert-operations-active-loading' in active
    assert 'loading_bar.render' in active
    assert 'Active Alert Triage' in active
    assert 'Triage Guidance' not in active
    assert 'bg-kaori-soft' in active
    assert 'Quick Views' not in active
    assert 'hx-trigger="change, input changed delay:350ms"' in active
    assert 'from:select' not in active.split('id="alert-operations-filter-form"', 1)[1].split('</form>', 1)[0]
    assert 'Search' in active
    assert 'Severity' in active
    assert 'Workflow' in active
    registry = read('app/templates/components/table_registry.html')
    assert '{% import "components/table_registry.html" as registry_ui %}' in active
    assert "registry_ui.clear_filters_link('alert_intelligence.index'," in active
    assert 'query_params=clear_query' in active
    assert "label='Clear Filters'" in registry
    assert 'Reset Filters' not in active
    assert '>Apply<' not in active


def test_alert_operations_sections_own_distinct_operator_responsibilities() -> None:
    overview = read('app/templates/intelligence/partials/_alert_ops_overview.html')
    active = read('app/templates/intelligence/partials/_alert_ops_active_table.html')
    case_workspace = read('app/templates/intelligence/partials/_alert_ops_case_workspace.html')
    routing = read('app/templates/intelligence/partials/_alert_ops_routing.html')
    templates = read('app/templates/intelligence/partials/_alert_ops_templates.html')
    silences = read('app/templates/intelligence/partials/_alert_ops_silences.html')
    history = read('app/templates/intelligence/partials/_alert_ops_history.html')

    for required in ('Alert Operations Snapshot', 'Lifecycle Control', 'Operational Readiness'):
        assert required in overview
    workspace = read('app/templates/intelligence/partials/_alert_intelligence_workspace.html')
    assert 'Ownership Boundary' in workspace
    assert "variant='guide'" in workspace
    assert 'operational_callout.render' not in overview
    assert 'Review' in active
    for required in (
        'Acknowledge',
        'Update Owner',
        'Mark Mitigating',
        'Silence Delivery',
        'Resolution Summary',
        'Verification Evidence',
    ):
        assert required in case_workspace
    for required in ('Routing & Channels', 'Policy Registry', 'Channel Readiness', 'View Channels', 'New Policy'):
        assert required in routing
    assert "table_ui.table_classes('w-full table-fixed')" in routing
    assert 'overflow-x-auto' not in routing
    assert 'Policy Details' in routing
    assert '<details class="group py-2.5">' in routing
    assert 'data-resource-detail-toggle' in routing
    assert 'alert_intelligence.routing_policy_details' in routing
    assert 'table_registry.footer' in routing
    assert 'max-h-[30rem]' not in routing
    assert 'data-dialog-target="alert-channel-readiness-dialog"' in routing
    assert 'Routing Guidance' not in routing
    assert 'Routing Guidance' in workspace
    assert 'Template Registry' in templates
    assert '<details class="group bg-surface-card">' in templates
    assert 'Save Override' in templates
    assert 'Active Delivery Silences' in silences
    assert 'table_registry.footer' in silences
    for required in ('Resolved Alerts', 'Resolved Alert Posture', 'Evidence Retention'):
        assert required in history
    resolved_modal = read('app/templates/intelligence/partials/_alert_ops_resolved_case_modal.html')
    activity = read('app/templates/intelligence/partials/_alert_ops_case_activity_streams.html')
    for required in ('Resolution Evidence', 'Postmortem & Learning', 'Verification & Closure'):
        assert required in resolved_modal
    for required in ('Incident Timeline', 'Notification Delivery Ledger'):
        assert required in activity
    assert 'table_registry.filter_form' in history
    assert 'table_registry.footer' in history


def test_alert_operations_registry_tables_use_canonical_five_row_pagination() -> None:
    service = read('app/intelligence/alert_intelligence/service.py')

    assert "page=args.get('routing_page', 1)" in service
    assert "per_page=args.get('routing_per_page', 5)" in service
    assert "page=args.get('silence_page', 1)" in service
    assert "per_page=args.get('silence_per_page', 5)" in service
    assert "per_page=args.get('history_per_page', 5)" in service
    assert "'routing_pagination': routing_pagination" in service
    assert "'silence_pagination': silence_pagination" in service


def test_alert_intelligence_web_paths_stay_database_and_snapshot_only() -> None:
    service = read('app/intelligence/alert_intelligence/service.py')
    routes = read('app/intelligence/alert_intelligence/routes.py')
    worker = read('app/platform_operations/notifications/alert_delivery/tasks.py')

    for forbidden in ('load_alerts_by_source', 'load_alert_stream'):
        assert forbidden not in service
        assert forbidden not in routes
    assert "AlertCase.source_type == 'recommendation'" in service
    assert 'reconcile_alert_cases' not in worker
    assert 'reconcile_recommendation_alert_cases' in worker
    assert 'dispatch_case_notifications' in worker
