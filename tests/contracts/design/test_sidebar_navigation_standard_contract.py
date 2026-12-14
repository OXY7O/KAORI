from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding='utf-8')


def _navigation_source() -> str:
    return _read('app/common/workspace_navigation.py') + '\n' + _read('app/common/workspace_navigation_catalog.py')


def test_sidebar_navigation_standard_is_enforced() -> None:
    result = subprocess.run(
        [sys.executable, 'scripts/verify_sidebar_navigation_standard.py'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert 'KAORI sidebar navigation standard passed' in result.stdout


def test_sidebar_v22_uses_two_real_levels_below_section_groups() -> None:
    sidebar = _read('app/templates/components/navigation/sidebar.html')
    model = _navigation_source()

    assert '<details class="sidebar-menu space-y-1"' in sidebar
    assert 'data-kaori-sidebar-workspace="{{ item[\'key\'] }}"' in sidebar
    assert 'data-kaori-sidebar-workspace-trigger="{{ item[\'key\'] }}"' in sidebar
    assert 'data-kaori-sidebar-capability="{{ child[\'key\'] }}"' in sidebar
    assert "{% for child in item['children'] %}" in sidebar
    assert 'sidebar-submenu' in sidebar

    assert 'class WorkspaceCapabilityDefinition:' in model
    assert 'capabilities: tuple[WorkspaceCapabilityDefinition, ...]' in model
    assert "'children': children" in model
    assert "'children': ()" in model
    assert 'def build_workspace_navigation(' not in model


def test_sidebar_mapping_access_avoids_jinja_dict_method_collisions() -> None:
    sidebar = _read('app/templates/components/navigation/sidebar.html')

    assert "{% for item in section['items'] %}" in sidebar
    assert 'section.items' not in sidebar
    for key in ('label', 'key', 'active', 'icon', 'children'):
        assert f"item['{key}']" in sidebar
    for key in ('href', 'label', 'key', 'active', 'icon'):
        assert f"child['{key}']" in sidebar


def test_current_workspace_capabilities_are_sidebar_children() -> None:
    model = _navigation_source()

    for workspace in (
        "key='kubernetes'",
        "key='object_storage'",
        "key='artifact_registry'",
        "key='intelligence'",
        "key='reports'",
        "key='operations_center'",
        "key='integrations'",
        "key='access'",
        "key='settings'",
    ):
        assert workspace in model

    for capability in (
        "'overview', 'Overview'",
        "'inventory', 'Inventory'",
        "'operations',",
        "'governance', 'Governance'",
        "'tenant', 'Tenant'",
        "'analytics',",
        "'Analytics',",
        "'analytics.overview'",
        "'recommendations', 'Recommendations'",
        "'alert_intelligence',",
        "'generate',",
        "'data_lifecycle',",
        "'identity_providers',",
    ):
        assert capability in model

    for future in (
        "key='compute'",
        "key='network'",
        "key='reliability'",
        "key='finops'",
        "key='automation'",
    ):
        assert future not in model


def test_app_shell_renders_only_page_level_integrated_route_navigation() -> None:
    layout = _read('app/templates/layouts/app.html')
    presentation = _read('app/bootstrap/presentation.py')

    assert 'data-kaori-domain-workspace-nav' not in layout
    assert 'workspace_navigation' not in layout
    assert 'workspace_tabs.render_navigation(' in layout
    assert 'build_workspace_navigation' not in presentation
    assert "'workspace_navigation':" not in presentation

    assert '{% import "components/workspace_tabs.html" as workspace_tabs %}' in layout
    assert 'data-kaori-capability-navigation="{{ capability_navigation.key }}"' in layout
    assert 'workspace_tabs.render_navigation(' in layout
    assert "prefix='detail-' ~ capability_navigation.key" in layout


def test_level_three_detail_navigation_replaces_sidebar_level_three() -> None:
    model = _navigation_source()
    layout = _read('app/templates/layouts/app.html')

    for capability in (
        "'kubernetes_inventory': (",
        "'kubernetes_operations': (",
        "'kubernetes_governance': (",
        "'kubernetes_tenant': (",
        "'kubernetes_analytics': (",
        "'object_storage_inventory': (",
        "'object_storage_analytics': (",
    ):
        assert capability in model

    assert "'Topology', 'waypoints', 'inventory.topology'" in model
    assert "'Nodes', 'server', 'inventory.nodes'" in model
    assert "'ConfigMaps'," in model
    assert "'Secrets'," in model
    assert "'TLS Certificates'," in model
    assert "'Resource Profiles'," in model
    assert "'Buckets & Containers'," in model
    assert "'Capacity & Usage'," in model
    assert 'workspace_tabs.render_navigation(' in layout


def test_kubernetes_operations_workflows_keep_the_correct_active_detail_tab() -> None:
    model = _navigation_source()

    for endpoint in ('create_configmap', 'update_configmap', 'delete_configmap'):
        assert f"'kubernetes_operations.{endpoint}': 'configmaps'" in model
    assert "'kubernetes_operations': 'secrets'" in model
    assert "'kubernetes_operations.overview': 'overview'" in model
    assert (
        "CapabilityViewDefinition(\n            'overview',\n            'Overview',\n            'layout-dashboard',\n            'kubernetes_operations.overview'"
        in model
    )
    assert "'kubernetes_operations.overview',\n            _KUBERNETES_OPERATION_PERMISSIONS" in model


def test_registry_domain_and_harbor_routes_keep_registry_sidebar_active() -> None:
    model = _navigation_source()

    assert "'integrations.registry': 'registry'" in model
    assert "('harbor.', 'registry')" in model
    assert "'harbor.'" in model


def test_navigation_context_is_preserved_without_becoming_navigation_identity() -> None:
    model = _navigation_source()
    presentation = _read('app/bootstrap/presentation.py')

    assert "'kubernetes': ('cluster_id',)" in model
    assert "'object_storage': ('system_id',)" in model
    assert "'kubernetes_analytics': ('cluster_id', 'time_range')" in model
    assert "'object_storage_analytics': ('system_id', 'time_range')" in model
    assert "'kubernetes_operations': ('cluster_id', 'namespace')" in model
    assert '_preserved_context' in model
    assert "'sidebar_navigation': build_sidebar_navigation(" in presentation
    assert 'active_capability_override=' in presentation
    assert 'build_capability_navigation(request.endpoint, current_user, request.args)' in presentation


def test_analytics_overview_keeps_route_navigation_and_subordinate_summary_tabs() -> None:
    model = _navigation_source()
    overview = _read('app/templates/kubernetes/analytics/overview/index.html')

    assert "capability_key == 'kubernetes_analytics' and resolved_endpoint == 'analytics.overview'" not in model
    assert '{% block page_capability_navigation %}' not in overview
    assert "content_tabs.render_buttons('overview-content'" in overview


def test_navigation_documentation_registers_corrected_hierarchy() -> None:
    sidebar_standard = _read('docs/design/components/SIDEBAR_NAVIGATION.md')
    workspace_standard = _read('docs/design/components/DOMAIN_WORKSPACE_NAVIGATION.md')
    design_system = _read('docs/design/DESIGN_SYSTEM.md')
    ownership = _read('docs/design/components/REUSABLE_COMPONENT_OWNERSHIP.md')

    assert 'KAORI Sidebar Navigation Standard v2.2' in sidebar_standard
    assert 'Level 1 — Workspace / Domain' in sidebar_standard
    assert 'Level 2 — Capability' in sidebar_standard
    assert 'KAORI Page Workspace Navigation Standard v1.1' in workspace_standard
    assert 'Page level 3 — Detailed View / Resource View' in workspace_standard
    assert 'two-level Workspace → Capability sidebar navigation contract' in design_system
    assert '`app/common/workspace_navigation.py`' in ownership


def test_navbar_mobile_label_does_not_use_jinja_namespace_builtin() -> None:
    navbar = _read('app/templates/components/navigation/navbar.html')

    assert "namespace(label='Welcome')" not in navbar
    assert "mobile_page_candidates = breadcrumb_items | rejectattr('label', 'equalto', 'KAORI') | list" in navbar
    assert "mobile_page_label = mobile_page_candidates[-1].label if mobile_page_candidates else 'Welcome'" in navbar
    assert '{{ mobile_page_label }}' in navbar


def test_navbar_breadcrumb_compacts_middle_path_without_changing_semantic_authority() -> None:
    navbar = _read('app/templates/components/navigation/navbar.html')
    navbar_js = _read('app/static/js/navbar.js')
    standard = _read('docs/design/components/SIDEBAR_NAVIGATION.md')

    assert "desktop_breadcrumb_items = breadcrumb_items | rejectattr('label', 'equalto', 'KAORI') | list" in navbar
    assert 'breadcrumb_compacted = desktop_breadcrumb_items|length > 3' in navbar
    assert 'breadcrumb_hidden_items = desktop_breadcrumb_items[1:-1] if breadcrumb_compacted else []' in navbar
    assert 'max-w-[9rem]' in navbar
    assert 'max-w-[12rem]' in navbar
    assert 'data-breadcrumb-overflow-trigger' in navbar
    assert 'aria-label="Show hidden breadcrumb path"' in navbar
    assert 'aria-controls="breadcrumb-overflow-path"' in navbar
    assert ':aria-expanded="breadcrumbOpen.toString()"' in navbar
    assert '@click.outside="breadcrumbOpen = false"' in navbar

    assert 'breadcrumbOpen: false' in navbar_js
    assert 'toggleBreadcrumb()' in navbar_js
    assert 'this.restoreFocus(breadcrumbReturnTarget)' in navbar_js

    assert '5 levels including `KAORI`' in standard
    assert '4 visible breadcrumb items' in standard
    assert 'maximum width of **9rem**' in standard
    assert 'maximum width of **12rem**' in standard


def test_breadcrumb_hierarchy_matches_workspace_capability_detail_scope() -> None:
    breadcrumb = _read('app/common/navigation.py')

    assert "BreadcrumbItem('Kubernetes', 'boxes')" in breadcrumb
    assert "BreadcrumbItem('Object Storage', 'database')" in breadcrumb
    assert "BreadcrumbItem('Inventory')" in breadcrumb
    assert "BreadcrumbItem('Operations')" in breadcrumb
    assert "BreadcrumbItem('Analytics', 'chart-no-axes-combined')" in breadcrumb
    assert "BreadcrumbItem('Dashboards', 'layout-dashboard')" not in breadcrumb


def test_level_three_integrated_workspace_tabs_do_not_float() -> None:
    layout = _read('app/templates/layouts/app.html')
    workspace_tabs = _read('app/templates/components/workspace_tabs.html')
    content_tabs = _read('app/templates/components/content_tabs.html')

    assert 'workspace_tabs.render_navigation(' in layout
    assert 'content_tabs.render_links(' not in layout
    assert 'data-kaori-tab-variant="integrated-workspace-server"' in workspace_tabs
    assert 'w-full min-w-0 overflow-x-auto' in workspace_tabs
    # Header peers use the approved minimal focus; local and modal tabs retain their underline.
    from jinja2 import Environment

    component = Environment(autoescape=True).from_string(workspace_tabs).module
    header = str(component.header_active_classes()).strip().split()
    local = str(component.active_classes()).strip().split()
    modal = str(component.active_classes(True)).strip().split()
    assert header == ['bg-kaori-soft', 'text-kaori-primary-dark', 'dark:text-kaori-accent']
    assert local == ['border-kaori-primary', *header]
    assert modal == ['border-kaori-primary', 'text-kaori-primary-dark', 'dark:text-kaori-accent']
    assert 'border-b-2' not in str(component.header_item_classes())
    assert 'border-b-2' in str(component.item_classes())
    assert 'border-transparent text-content-secondary hover:bg-surface-hover' in workspace_tabs
    assert 'workspace_tabs.header_band_classes()' in layout
    assert 'data-kaori-page-navigation-header' in layout
    assert 'header=true' in layout
    assert 'group/page-content' in layout
    assert 'rounded-xl border border-outline-default bg-surface-card' in content_tabs


def test_kubernetes_analytics_overview_always_uses_layout_route_navigation() -> None:
    layout = _read('app/templates/layouts/app.html')
    model = _navigation_source()
    overview = _read('app/templates/kubernetes/analytics/overview/index.html')

    assert '{% block page_capability_navigation %}' in layout
    assert "capability_key == 'kubernetes_analytics' and resolved_endpoint == 'analytics.overview'" not in model
    assert '{% block page_capability_navigation %}' not in overview
    assert "content_tabs.render_buttons('overview-content'" in overview


def test_integrated_workspace_client_and_server_share_visual_tokens_and_navigation_hooks() -> None:
    from jinja2 import Environment

    component = Environment(autoescape=True).from_string(_read('app/templates/components/workspace_tabs.html')).module
    client = component.render(
        [
            ('overview', 'Overview', 'layout-dashboard', '2', '/overview'),
            ('activity', 'Activity', 'history', '3'),
        ],
        prefix='peer',
    )
    server = component.render_navigation(
        [
            ('overview', 'Overview', 'layout-dashboard', '2', '/overview'),
            ('activity', 'Activity', 'history', '3', '/activity'),
        ],
        'overview',
        prefix='peer',
        hx_target='#workspace',
    )
    for html in (client, server):
        assert str(component.rail_classes()) in html
        assert str(component.item_classes()) in html
        assert str(component.active_classes()) in html
        assert str(component.inactive_classes()) in html
        assert 'id="peer-tab-count-overview"' in html
        assert 'id="peer-tab-count-activity"' in html
        assert 'href="/overview"' in html
    assert 'role="tablist"' in client
    assert 'aria-controls="peer-panel-overview"' in client
    assert '@keydown.arrow-right.prevent' in client
    assert '@keydown.home.prevent' in client
    assert server.count('aria-current="page"') == 1
    assert 'hx-target="#workspace"' in server
    assert 'hx-push-url="true"' in server
    active = server.split('id="peer-tab-count-overview"', 1)[1].split('</span>', 1)[0]
    inactive = server.split('id="peer-tab-count-activity"', 1)[1].split('</span>', 1)[0]
    assert str(component.active_badge_classes()) in active
    assert str(component.inactive_badge_classes()) in inactive
    assert str(component.active_badge_classes()) not in inactive
    assert str(component.rail_classes(True)) == 'w-full min-w-0 overflow-x-auto'


def test_header_integrated_navigation_preserves_page_owned_boundaries() -> None:
    layout = _read('app/templates/layouts/app.html')
    shared = _read('app/templates/components/workspace_tabs.html')
    notification = _read('app/templates/integrations/delivery/notification_channels/index.html')
    lifecycle = _read('app/templates/secrets_pki/_lifecycle_navigation.html')
    assert 'group-has-[#global-flash-messages]/page-content:mt-0' in shared
    assert layout.index('_flash_messages.html') < layout.index('{% block page_capability_navigation %}')
    assert notification.index('id="notification-channels-workspace"') < notification.index(
        'workspace_tabs.header_band_classes()'
    )
    assert notification.index('workspace_tabs.header_band_classes()') < notification.index('page_hero.shell_classes()')
    assert "hx_target='#notification-channels-workspace'" in notification
    assert "hx_select='#notification-channels-workspace'" in notification
    kubernetes_admin = _read('app/templates/platform_operations/kubernetes/index.html')
    assert kubernetes_admin.index('workspace_tabs.header_band_classes()') < kubernetes_admin.index(
        'page_hero.shell_classes()'
    )
    assert 'workspace_tabs.render(' in kubernetes_admin
    assert 'kubernetes:load-secret-reveal from:window once' in kubernetes_admin
    assert 'window.history.replaceState' in kubernetes_admin
    for source in (notification, lifecycle, kubernetes_admin):
        assert 'workspace_tabs.header_band_classes()' in source
        assert 'data-kaori-page-navigation-header' in source
        assert 'header=true' in source


def test_level_three_minimal_focus_navigation_is_count_free_and_preserves_routes() -> None:
    from jinja2 import Environment

    component = Environment(autoescape=True).from_string(_read('app/templates/components/workspace_tabs.html')).module
    labels = (
        'Overview',
        'Topology',
        'Nodes',
        'Namespaces',
        'Workloads',
        'Pods',
        'Services',
        'Ingresses',
        'Storage',
        'Configuration',
    )
    tabs = [(label.lower(), label, 'box', 'Review Required', '/' + label.lower()) for label in labels]
    html = component.render_navigation(tabs, 'nodes', prefix='inventory', header=True, hx_target='#workspace')
    assert html.count('<a ') == len(labels)
    assert html.count('aria-current="page"') == 1
    assert 'Review Required' not in html
    assert '-tab-count-' not in html
    assert 'border-b-2' not in html
    assert 'border-kaori-primary' not in html
    assert 'bg-surface-card' not in html
    assert 'min-w-max gap-1' in html
    assert 'overflow-x-auto' in html
    assert 'min-h-11' in html and 'whitespace-nowrap' in html
    assert 'focus-visible:ring-outline-focus' in html
    active = html.split('id="inventory-nav-nodes"', 1)[1].split('</a>', 1)[0]
    inactive = html.split('id="inventory-nav-overview"', 1)[1].split('</a>', 1)[0]
    assert str(component.header_active_classes()) in active
    assert str(component.header_active_classes()) not in inactive
    assert str(component.header_inactive_classes()) in inactive
    assert 'aria-current="page"' in active
    assert 'href="/nodes"' in active
    assert 'hx-target="#workspace"' in active
    assert 'hx-push-url="true"' in active
    for label in labels:
        assert f'>{label}</span>' in html
    local = component.render_navigation(tabs, 'nodes', prefix='local')
    assert 'Review Required' in local and 'local-tab-count-nodes' in local
    assert 'border-b-2' in local


def test_retired_hero_navigation_pilot_has_no_remaining_shared_hooks() -> None:
    hero = _read('app/templates/components/page_hero.html')
    tabs = _read('app/templates/components/workspace_tabs.html')
    notification = _read('app/templates/integrations/delivery/notification_channels/index.html')
    assert 'macro navigation_footer(' not in hero
    assert 'macro navigation_body_classes(' not in hero
    assert 'macro hero_item_classes(' not in tabs
    assert 'hero=true' not in notification
    assert 'page_hero.shell_classes()' in notification
    assert notification.index('workspace_tabs.render_navigation(') < notification.index('page_hero.shell_classes()')


def test_client_header_navigation_shares_server_minimal_focus_without_changing_local_tabs() -> None:
    from jinja2 import Environment

    component = Environment(autoescape=True).from_string(_read('app/templates/components/workspace_tabs.html')).module
    tabs = [
        ('overview', 'Overview', 'layout-dashboard', '2', '/overview'),
        ('secret-reveal', 'Secret Reveal', 'scan-eye', 'Review Required'),
    ]
    header = component.render(tabs, prefix='admin', header=True)
    local = component.render(tabs, prefix='local')
    for classes in (
        component.rail_classes(True),
        component.header_item_classes(),
        component.header_active_classes(),
        component.header_inactive_classes(),
    ):
        assert str(classes) in header
    assert 'min-w-max gap-1' in header
    assert 'border-b-2' not in header and 'border-kaori-primary' not in header
    assert 'Review Required' not in header and '-tab-count-' not in header
    assert 'href="/overview"' in header and 'data-kaori-tab-fallback="server-navigation"' in header
    assert 'role="tablist"' in header and 'aria-controls="admin-panel-secret-reveal"' in header
    assert '@keydown.arrow-right.prevent' in header and '@keydown.home.prevent' in header
    assert 'setTab(' in header and 'moveTab(' in header
    assert 'border-b-2' in local and 'Review Required' in local
    assert 'local-tab-count-secret-reveal' in local


def test_direct_above_hero_integrated_tab_consumers_use_header_mode() -> None:
    import re

    templates = ROOT / 'app/templates'
    offenders = []
    for path in templates.rglob('*.html'):
        if path.is_relative_to(templates / 'components') or path.is_relative_to(templates / 'layouts'):
            continue
        source = path.read_text(encoding='utf-8')
        hero = re.search(r'page_hero\.(?:shell_classes|operational_dashboard)\(', source)
        if not hero:
            continue
        before_hero = source[: hero.start()]
        for call in re.finditer(
            r'\{\{\s*workspace_tabs\.(?:render|render_navigation)\(.*?\}\}', before_hero, re.DOTALL
        ):
            if 'header=true' not in call.group() or 'workspace_tabs.header_band_classes()' not in before_hero:
                offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, f'Above-Hero integrated navigation must use shared header mode: {offenders}'
