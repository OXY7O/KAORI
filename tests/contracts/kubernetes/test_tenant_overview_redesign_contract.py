from pathlib import Path

from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[3]


def test_tenant_overview_owns_registered_worker_sync_without_provider_mutation() -> None:
    registry = (ROOT / 'app/definitions/catalogs/platform_operations/jobs/registered_jobs.yaml').read_text(
        encoding='utf-8'
    )
    config = (ROOT / 'app/config/default.py').read_text(encoding='utf-8')
    routes = (ROOT / 'app/kubernetes/tenant/routes.py').read_text(encoding='utf-8')
    overview = (ROOT / 'app/kubernetes/tenant/overview.py').read_text(encoding='utf-8')
    adapter = (ROOT / 'app/kubernetes/tenant/job_adapter.py').read_text(encoding='utf-8')
    task = (ROOT / 'app/kubernetes/tenant/tasks.py').read_text(encoding='utf-8')
    sync_service = (ROOT / 'app/kubernetes/tenant/sync_service.py').read_text(encoding='utf-8')

    assert 'key: kubernetes.tenant.sync' in registry
    assert 'queue_name: inventory' in registry
    assert 'default_interval_minutes: 60' in registry
    assert 'app.kubernetes.tenant.tasks' in config
    assert 'app.kubernetes.tenant.tasks.sync_tenant_inventory' in config
    assert "TENANT_SYNC_JOB_KEY = 'kubernetes.tenant.sync'" in adapter
    assert 'enqueue_canonical_job(' in adapter
    assert '@shared_task(' in task
    assert "name='app.kubernetes.tenant.tasks.sync_tenant_inventory'" in task
    assert 'build_tenant_inventory_snapshot' in sync_service
    assert 'NamespaceInventory' in sync_service
    assert 'TenantNamespace' in sync_service
    assert 'reconcile_' not in sync_service

    assert "@tenant_bp.post('/inventory-sync')" in routes
    assert "@permission_required('tenant.manage')" in routes
    assert 'dispatch_tenant_inventory_sync' in routes
    assert "_INVENTORY_JOB_KEY = 'kubernetes.tenant.sync'" in overview
    assert 'job_key=_INVENTORY_JOB_KEY' in overview
    assert "trigger_type='manual'" in overview


def test_sync_all_inventory_includes_tenant_domain_but_not_overview_button() -> None:
    jobs_routes = (ROOT / 'app/platform_operations/jobs/routes.py').read_text(encoding='utf-8')
    overview = (ROOT / 'app/templates/kubernetes/tenant/overview.html').read_text(encoding='utf-8')
    sync_workspace = (ROOT / 'app/templates/kubernetes/tenant/partials/_sync_workspace.html').read_text(
        encoding='utf-8'
    )

    assert "job_keys.append('kubernetes.inventory.sync')" in jobs_routes
    assert "job_keys.append('kubernetes.tenant.sync')" in jobs_routes
    assert "job_keys.append('object_storage.inventory.sync')" in jobs_routes
    assert "current_user.has_permission('tenant.manage')" in jobs_routes
    assert 'Sync All Inventory' not in overview
    assert 'Sync All Inventory' not in sync_workspace


def test_tenant_sync_matches_tls_background_behavior() -> None:
    routes = (ROOT / 'app/kubernetes/tenant/routes.py').read_text(encoding='utf-8')
    task = (ROOT / 'app/kubernetes/tenant/tasks.py').read_text(encoding='utf-8')
    sync_workspace = (ROOT / 'app/templates/kubernetes/tenant/partials/_sync_workspace.html').read_text(
        encoding='utf-8'
    )
    live_state = (ROOT / 'app/templates/kubernetes/tenant/partials/_sync_live_state.html').read_text(encoding='utf-8')

    assert 'hx-post="{{ url_for(\'tenant.inventory_sync\') }}"' in sync_workspace
    assert 'hx-target="#tenant-sync-workspace"' in sync_workspace
    assert 'tenantInventorySyncFinished from:body' in sync_workspace
    assert 'hx-trigger="every 1s"' in live_state
    assert "'tenantInventorySyncFinished': True" in routes
    assert "'kaori:notifications-changed': True" in routes
    assert 'if is_htmx:' in routes
    assert 'queue_transient_feedback(' in routes
    assert 'create_notification(' in task
    assert "'Tenant Sync Completed'" in task
    assert "'Tenant Sync Completed With Exceptions'" in task
    assert 'notification_deck_user_ids' in task


def test_tenant_sync_workspace_context_is_constructed_from_sync_state() -> None:
    workspace = (ROOT / 'app/kubernetes/tenant/workspace.py').read_text(encoding='utf-8')

    assert 'def get_tenant_sync_workspace_context(*, sync_state: dict[str, Any] | None = None)' in workspace
    assert 'resolved_sync_state = sync_state if sync_state is not None else build_tenant_sync_state()' in workspace
    assert "'tenant_collection_snapshot': _tenant_collection_snapshot(resolved_sync_state)" in workspace
    assert "'tenant_sync_state': resolved_sync_state" in workspace
    assert 'get_tenant_sync_workspace_context(sync_state=sync_state)' in workspace
    assert 'sync_state=sync_state' in workspace


def test_tenant_estate_credentials_and_findings_render_committed_zero_counts() -> None:
    workspace = (ROOT / 'app/kubernetes/tenant/workspace.py').read_text(encoding='utf-8')
    overview = (ROOT / 'app/templates/kubernetes/tenant/overview.html').read_text(encoding='utf-8')
    builder = workspace.split('def get_tenant_overview_context(', 1)[1].split(
        'def get_tenant_operations_summary_context(', 1
    )[0]

    assert 'findings = get_active_tenant_governance_findings()' in builder
    assert "'tenant_credential_count': TenantCredential.query.count()" in builder
    assert "'tenant_governance_finding_count': len(findings)" in builder
    assert "'tenant_attention_rows': _tenant_attention_rows(findings)" in builder
    assert "('key-round', 'Credentials', tenant_credential_count," in overview
    assert "('shield-alert', 'Findings', tenant_governance_finding_count," in overview

    # A real committed zero must render as 0, not disappear as an undefined value.
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    grid = env.get_template('components/resource_posture_grid.html').module
    html = grid.render(
        [
            ('key-round', 'Credentials', 0, 'Human & machine identities', 'info'),
            ('shield-alert', 'Findings', 0, 'Active Tenant Governance findings', 'normal'),
        ],
        columns=5,
    )
    for label in ('Credentials', 'Findings'):
        start = html.index(f'>{label}</p>')
        end = html.index('</article>', start)
        assert '>0</p>' in html[start:end]


def test_tenant_overview_uses_tls_style_collection_snapshot_and_contextual_sync_actions() -> None:
    overview = (ROOT / 'app/templates/kubernetes/tenant/overview.html').read_text(encoding='utf-8')
    sync_workspace = (ROOT / 'app/templates/kubernetes/tenant/partials/_sync_workspace.html').read_text(
        encoding='utf-8'
    )
    snapshot_context = (ROOT / 'app/templates/kubernetes/tenant/partials/_collection_snapshot_context.html').read_text(
        encoding='utf-8'
    )
    live_state = (ROOT / 'app/templates/kubernetes/tenant/partials/_sync_live_state.html').read_text(encoding='utf-8')

    assert 'kubernetes/tenant/partials/_sync_workspace.html' in overview
    assert 'kubernetes/tenant/partials/_collection_snapshot_context.html' in sync_workspace
    assert 'components/snapshot_context_bar.html' in snapshot_context
    assert 'snapshot_context.render' in snapshot_context
    assert "title='Tenant Collection Snapshot'" in snapshot_context
    assert "latest_supporting='Source: '" in snapshot_context
    assert 'Tenant Inventory Operations' in live_state
    assert 'components/info_tip.html' in live_state
    assert "info_tip.render('tenant-inventory-operations-guide'" in live_state
    assert "'Tenant Inventory Operations Guide'" in live_state
    assert "variant='guide'" in live_state
    assert "placement='right'" in live_state
    assert live_state.index('table_label.status_label(tenant_sync_state.label') < live_state.index(
        "info_tip.render('tenant-inventory-operations-guide'"
    )
    assert 'does not provision resources' in live_state
    assert 'Configure Sync manages the registered automatic Tenant inventory schedule.' in live_state
    assert 'does not provision namespaces' in live_state
    assert 'Automatic Sync' in sync_workspace
    assert 'Last Successful' in sync_workspace
    assert 'Next Scheduled' in sync_workspace
    assert 'Automatic Sync:' not in live_state
    assert 'Last Successful:' not in live_state
    assert 'Next Scheduled:' not in live_state
    assert 'Sync Tenant' in sync_workspace
    assert 'Configure Sync' in sync_workspace
    assert "job_key='kubernetes.tenant.sync'" in sync_workspace
    assert 'tenant.inventory_sync' in sync_workspace
    assert 'Quick Actions' not in overview
    assert 'Add Tenant' not in overview
    assert 'Resource Profiles' not in overview
    assert 'Provision Namespace' not in overview


def test_tenant_estate_descriptions_fit_compact_desktop_tiles_without_truncation() -> None:
    overview = (ROOT / 'app/templates/kubernetes/tenant/overview.html').read_text(encoding='utf-8')
    shared_grid = (ROOT / 'app/templates/components/resource_posture_grid.html').read_text(encoding='utf-8')

    assert "'Committed tenant records'" in overview
    assert "'Ready / registered clusters'" in overview
    assert "'Committed Tenant ownership records'" not in overview
    assert "'Ready / registered Kubernetes clusters'" not in overview
    assert "('building-2', 'Tenants', tenant_count" in overview
    assert "('server', 'Managed Clusters', (ready_clusters|length)" in overview
    assert 'resource_posture_grid.render(estate_metrics, columns=5)' in overview
    assert 'header_badge=table_label.metadata_label((estate_metrics|length)' in overview
    assert "~ ' Indicators', icon='layout-grid')" in overview
    assert 'break-words' in shared_grid
    assert 'whitespace-nowrap' not in shared_grid
    assert len('Committed tenant records') <= 28
    assert len('Ready / registered clusters') <= 28


def test_tenant_overview_keeps_multicluster_posture_compact_and_canonical() -> None:
    workspace = (ROOT / 'app/kubernetes/tenant/workspace.py').read_text(encoding='utf-8')
    overview = (ROOT / 'app/templates/kubernetes/tenant/overview.html').read_text(encoding='utf-8')
    cluster_estate = (ROOT / 'app/templates/kubernetes/tenant/partials/_cluster_estate.html').read_text(
        encoding='utf-8'
    )
    table = (ROOT / 'app/templates/components/table.html').read_text(encoding='utf-8')
    routes = (ROOT / 'app/kubernetes/tenant/routes.py').read_text(encoding='utf-8')

    assert 'Multi-Cluster Posture' in overview
    assert 'kubernetes/tenant/partials/_cluster_estate.html' in overview
    assert 'components/table.html' in cluster_estate
    assert 'components/pagination.html' in cluster_estate
    assert "table_ui.table_classes('min-w-[900px] !table-fixed')" in cluster_estate
    assert 'table_ui.cluster_identity_with_status(' in cluster_estate
    assert 'macro cluster_identity_with_status' in table
    assert 'row.provider_status|title' in cluster_estate
    assert 'row.provider_tone' in cluster_estate
    assert 'status_indicator_label(status_text, status_tone)' in table
    assert 'pagination_ui.footer_classes()' in cluster_estate
    assert 'pagination.allowed_per_page' in cluster_estate
    assert 'hx-get="{{ url_for(\'tenant.cluster_estate\') }}"' in cluster_estate
    assert "endpoint='tenant.cluster_estate'" in cluster_estate
    assert "href_endpoint='tenant.index'" in cluster_estate
    assert 'def get_tenant_cluster_estate_context(' in workspace
    assert 'build_capacity_governance_summaries([str(cluster.id) for cluster in clusters])' in workspace
    assert 'build_capacity_governance_summary(cluster.id)' not in workspace
    assert 'paginate_sequence(' in workspace
    assert "@tenant_bp.get('/overview/cluster-estate')" in routes
    assert 'Committed Allocation' not in cluster_estate
    assert 'Allocation Budget' not in cluster_estate
    assert 'Remaining Headroom' not in cluster_estate
    assert 'Capacity Evidence Unavailable' not in cluster_estate
    assert 'Open Capacity' in cluster_estate
    assert 'CPU N/A' not in cluster_estate
    assert 'Memory N/A' not in cluster_estate
    assert 'Actual Utilization' not in cluster_estate


def test_operational_attention_is_bounded_and_recent_activity_is_richer() -> None:
    workspace = (ROOT / 'app/kubernetes/tenant/workspace.py').read_text(encoding='utf-8')
    template = (ROOT / 'app/templates/kubernetes/tenant/overview.html').read_text(encoding='utf-8')

    Environment(autoescape=True).parse(template)
    # Single canonical card for one operational purpose; Tenant Estate is the other card.
    assert template.count('operational_section_card.render(') == 2
    assert "'Operational Attention & Activity'" in template
    assert 'tenant-attention-list-title' in template
    assert 'tenant-recent-activity-title' in template
    assert 'Needs Attention' in template
    assert 'Recent Tenant Activity' in template
    assert 'xl:grid-cols-12' in template
    assert 'xl:col-span-7' in template
    assert 'xl:col-span-5' in template
    assert 'xl:border-l xl:border-t-0' in template

    # Summary labels count only the bounded preview, not the full governance estate.
    assert "tenant_attention_rows|selectattr('tone', 'equalto', 'critical')|list|length" in template
    assert "tenant_attention_rows|selectattr('tone', 'equalto', 'warning')|list|length" in template
    assert "tenant_recent_activity_rows|length ~ ' Recent events shown'" in template
    assert 'Preview counts from the latest committed rows.' in template
    assert 'limit: int = 3' in workspace
    assert 'tenant_attention_rows' in workspace
    assert 'tenant_recent_activity_rows' in workspace

    # Two separate drill-through destinations, but only one action in the outer card header.
    assert "action_href=url_for('intelligence.recommendations')" in template
    assert "action_label='Open Intelligence'" in template
    assert "section_link_button.render(url_for('tenant.operations', tab='activity')" in template
    assert "'Open Activity', icon='arrow-right')" in template

    # Retain source-backed status, kind, detail, time, and empty-state behavior.
    assert "'kind': 'Tenant'" in workspace
    assert "'kind': 'Access'" in workspace
    assert "'kind': 'Credential'" in workspace
    assert "'status': lifecycle" in workspace
    assert 'Latest Tenant, access & credential changes.' in template
    assert '{{ item.kind }}' in template
    assert 'table_label.status_label(item.status, item.tone)' in template
    assert '{{ item.time }}' in template
    assert 'Showing {{ tenant_recent_activity_rows|length }} latest committed event' in template
    assert 'Showing 0 latest committed events.' in template
    assert 'No active attention items' in template
    assert 'No recent Tenant activity' in template
    assert 'Committed governance finding' in template
    assert 'xl:items-stretch' not in template
    assert 'Access Attention' not in template
    assert 'Governance Posture' not in template
    assert 'Recent Tenant Changes' not in template


def test_tenant_overview_uses_shared_kaori_components() -> None:
    overview = (ROOT / 'app/templates/kubernetes/tenant/overview.html').read_text(encoding='utf-8')
    sync_workspace = (ROOT / 'app/templates/kubernetes/tenant/partials/_sync_workspace.html').read_text(
        encoding='utf-8'
    )
    snapshot_context = (ROOT / 'app/templates/kubernetes/tenant/partials/_collection_snapshot_context.html').read_text(
        encoding='utf-8'
    )

    assert 'components/operational_section_card.html' in overview
    assert 'components/resource_posture_grid.html' in overview
    assert 'components/section_intro.html' in overview
    assert 'components/section_link_button.html' in overview
    cluster_estate = (ROOT / 'app/templates/kubernetes/tenant/partials/_cluster_estate.html').read_text(
        encoding='utf-8'
    )

    assert 'components/table_label.html' in overview
    assert 'operational_section_card.render' in overview
    assert 'resource_posture_grid.render' in overview
    assert 'components/table.html' in cluster_estate
    assert 'components/pagination.html' in cluster_estate
    assert 'components/action_button.html' in sync_workspace
    assert 'kubernetes/tenant/partials/_collection_snapshot_context.html' in sync_workspace
    assert 'components/snapshot_context_bar.html' in snapshot_context
    assert 'snapshot_context.render' in snapshot_context


def test_tenant_hero_identity_is_non_redundant() -> None:
    base = (ROOT / 'app/templates/kubernetes/tenant/base.html').read_text(encoding='utf-8')
    routes = (ROOT / 'app/kubernetes/tenant/routes.py').read_text(encoding='utf-8')

    assert "page_hero.intro(tenant_page_icon, 'Kubernetes Tenant', tenant_page_icon)" in base
    assert "tenant_page_title='Overview'" in routes
    assert 'Kubernetes Tenant Overview' not in base


def test_tenant_cluster_and_registry_labels_use_loaded_totals() -> None:
    root = ROOT / 'app/templates/kubernetes/tenant/partials'
    estate = (root / '_cluster_estate.html').read_text(encoding='utf-8')
    membership = (root / '_tenant_memberships_workspace.html').read_text(encoding='utf-8')
    access = (root / '_access_inventory_workspace.html').read_text(encoding='utf-8')
    assert "table_label.count_text(pagination.total_items, 'Cluster')" in estate
    assert estate.index('table_label.count_text(') < estate.index('tenant-cluster-estate-guide')
    assert "variant='guide'" in estate
    assert "table_label.count_text(membership_pagination.total_items, 'Membership')" in membership
    assert "table_label.count_text(group_pagination.total_items, 'Group')" in membership
    assert "table_label.count_text(access_grant_pagination.total_items, 'Grant')" in access
    for view in ('capsule', 'native'):
        assert f"active_access_inventory_view == '{view}' and access_evidence_pagination is defined" in access


def test_registry_filter_refresh_includes_owning_tab_counts() -> None:
    root = ROOT / 'app/templates/kubernetes/tenant/partials'
    for filename, target in (
        ('_membership_registry.html', 'tenant-membership-registries'),
        ('_group_registry.html', 'tenant-membership-registries'),
        ('_access_grant_registry.html', 'tenant-access-inventory-workspace'),
        ('_external_capsule_access_inventory.html', 'tenant-access-inventory-workspace'),
        ('_native_namespace_rbac_inventory.html', 'tenant-access-inventory-workspace'),
    ):
        source = (root / filename).read_text(encoding='utf-8')
        assert source.count(f"'{target}',") == 3
