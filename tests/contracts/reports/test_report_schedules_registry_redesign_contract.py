from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / 'app/templates/reports/schedules/index.html'
SERVICE = ROOT / 'app/reports/schedules/service.py'
ROUTES = ROOT / 'app/reports/schedules/routes.py'
PRESENTATION = ROOT / 'app/reports/schedules/presentation.py'


def read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def test_schedules_use_balanced_canonical_hero_actions() -> None:
    template = read(TEMPLATE)

    assert 'data-report-schedules-page="automation-registry-v3"' in template
    assert 'data-schedule-hero-actions="balanced-two"' in template
    assert 'page_hero.context_actions_classes(2)' in template
    assert template.count('page_hero.context_action_classes()') >= 2
    assert 'Create Schedule' in template
    assert 'Job Configuration' in template
    assert 'page_hero.context_actions_classes()' not in template


def test_schedule_registry_and_run_lifecycle_use_framed_canonical_workspaces() -> None:
    template = read(TEMPLATE)
    service = read(SERVICE)

    assert 'components/framed_workspace_tabs.html' in template
    assert 'framed_workspace_tabs.render_navigation(' in template
    assert 'data-schedule-operations-workspace="framed-v3"' in template
    assert "('registry', 'Schedule Registry', 'calendar-range'" in template
    assert "('runs', 'Recent Schedule Runs', 'history'" in template
    assert 'payload.active_workspace' in template
    assert "hx_target='#schedule-operations-workspace'" in template
    assert 'components/workspace_tabs.html' not in template
    assert 'x-data="{ tabs:' not in template

    assert 'data-schedule-registry="true"' in template
    assert 'data-schedule-run-registry="lifecycle-v3"' in template
    assert 'components/table_registry.html' in template
    assert template.count("registry_ui.filter_form('reports.schedules'") >= 2
    assert template.count("registry_ui.footer('reports.schedules'") >= 2
    assert "page_param='run_page'" in template
    assert "per_page_param='run_per_page'" in template
    assert 'schedule-registry-loading' in template
    assert 'schedule-runs-loading' in template
    assert 'xl:grid-cols-6' not in template
    assert 'xl:grid-cols-5' not in template

    assert 'from app.common.pagination import PER_PAGE_OPTIONS, paginate_select' in service
    assert 'paginate_sequence(' not in service
    assert '_filter_schedule_statement(selected_filters, _get_delivery_channel_options()).order_by(' in service
    assert 'paginate_select(' in service
    assert "query_args.get('run_page', 1)" in service
    assert "query_args.get('run_per_page', PER_PAGE_OPTIONS[0])" in service


def test_schedule_automation_posture_is_state_aware_for_storage_and_worker() -> None:
    template = read(TEMPLATE)
    service = read(SERVICE)
    readiness = read(ROOT / 'app/reports/schedules/readiness.py')

    assert 'data-schedule-posture="automation-v2"' in template
    assert 'data-schedule-control-boundary="true"' in template
    assert 'data-schedule-dependency-readiness="true"' in template
    assert 'data-schedule-storage-ready="true"' in template
    assert 'data-schedule-storage-degraded="true"' in template
    assert 'Artifact Storage Ready' in template
    assert 'Artifact Storage Needs Review' in template
    assert "url_for('reports.storage')" in template
    assert "'automation_posture': get_automation_posture(storage_context, worker_context)" in service
    assert 'from app.reports.schedules.readiness import get_automation_posture' in service
    assert 'def get_automation_posture(' in read(ROOT / 'app/reports/schedules/readiness.py')
    for label in [
        'Automation Ready',
        'Ready for Unattended Execution',
        'Artifact Execution Paused',
        'Dispatcher Needs Attention',
    ]:
        assert label in readiness


def test_schedule_tables_and_actions_keep_kaori_contracts() -> None:
    template = read(TEMPLATE)

    for label in [
        'Schedule Registry',
        'Recent Schedule Runs',
        'Schedule Identity',
        'Infrastructure Scope',
        'Report Contract',
        'Timing &amp; Delivery',
        'Execution Guardrail',
        'Delete Report Schedule',
    ]:
        assert label in template

    assert template.index('Schedule Identity') < template.index('Report Contract')
    assert template.index('Report Contract') < template.index('Infrastructure Scope')
    assert template.index('Infrastructure Scope') < template.index('Timing &amp; Delivery')

    assert 'table_ui.table_classes()' in template
    assert 'table_ui.head_classes()' in template
    assert 'table_ui.body_classes()' in template
    assert 'table_ui.row_classes()' in template
    assert 'table_ui.cell_classes()' in template
    assert 'data-kaori-dialog-open' in template
    assert 'schedule-form-dialog' in template
    assert 'data-operation-submit' in template
    assert 'data-loading-label="Queueing Report..."' in template
    assert 'data-loading-label="Deleting Schedule..."' in template
    assert 'onsubmit="return confirm(' not in template
    assert 'bg-emerald-' not in template
    assert 'bg-rose-' not in template
    assert 'bg-amber-' not in template
    assert 'bg-slate-' not in template


def test_recent_schedule_runs_are_a_full_server_backed_lifecycle_registry() -> None:
    template = read(TEMPLATE)
    service = read(SERVICE)
    support = read(ROOT / 'app/reports/schedules/support.py')
    presentation = read(PRESENTATION)

    for label in [
        'Recent Schedule Runs',
        'Schedule',
        'Trigger',
        'Result',
        'Period',
        'Delivery',
        'Lifecycle',
        'Schedule Run Detail',
        'Execution Lifecycle',
        'Delivery Evidence',
        'Execution References',
    ]:
        assert label in template

    assert 'data-schedule-run-lifecycle-table="true"' in template
    assert 'run_search' in template
    assert 'run_schedule' in template
    assert 'run_trigger' in template
    assert 'run_status' in template
    assert 'run_period' in template
    assert "'All Retained'" in service
    assert "'30d'" in service
    assert 'def _get_run_registry(' in service
    assert 'def _get_run_selected_filters(' in service
    assert 'def build_run_filter_options(' in support
    assert 'def format_run_duration(' in presentation
    assert '.limit(limit)' in service  # compact summary sampling remains separate from registry paging
    assert 'payload.recent_runs %}' not in template


def test_schedule_run_rows_use_domain_icons_and_keep_verbose_errors_in_detail_only() -> None:
    template = read(TEMPLATE)
    service = read(SERVICE)
    presentation = read(PRESENTATION)

    assert 'data-lucide="{{ run.schedule_icon }}"' in template
    assert '{{ run.result_summary }}' in template
    assert 'title="{{ run.error_message }}"' not in template
    assert 'def get_run_result_summary(' in presentation
    assert "'Storage unavailable · View details'" in presentation
    assert "'Execution failed · View details'" in presentation
    assert "'result_summary': get_run_result_summary(run)" in presentation
    assert "'schedule_icon': schedule_context['icon']" in presentation
    assert 'serialize_run as _serialize_run' in service
    assert '__serialize_run' not in service
    assert '[_serialize_run(item, schedule_context_map) for item in runs]' in service
    # Full retained execution error stays available in the run detail modal.
    assert '{{ run.error_message }}' in template


def test_schedule_feedback_and_run_now_follow_reports_flow() -> None:
    routes = read(ROUTES)

    assert 'OperationalDeliveryPolicy.AUDIT_ONLY' in routes
    assert 'OperationalDeliveryPolicy.DECK_ON_FAILURE' in routes
    assert "'feedback_delivery': 'toast'" in routes
    assert "title='Report Schedule Created'" in routes
    assert "title='Report Schedule Updated'" in routes
    assert "title='Report Schedule Queued'" in routes
    assert "url_for('reports.generated_reports', focus=report_id, period='all')" in routes
    assert "url_for('reports.generated_report_detail', report_id=report_id)" not in routes


def test_schedule_registry_uses_generic_infrastructure_asset_filter() -> None:
    template = read(TEMPLATE)
    support = read(ROOT / 'app/reports/schedules/support.py')
    registry = read(ROOT / 'app/reports/schedules/registry.py')
    presentation = read(PRESENTATION)

    assert 'Infrastructure Asset' in template
    assert 'name="asset"' in template
    assert 'payload.filter_options.assets' in template
    assert 'Kubernetes Cluster</span>\n                                <select name="cluster"' not in template
    assert "asset = str(query_args.get('asset', '') or '').strip()" in registry
    assert "legacy_cluster = str(query_args.get('cluster', '') or '').strip()" in registry
    assert "asset = f'{KUBERNETES_CLUSTER_ASSET_TYPE}:{legacy_cluster}'" in registry
    assert "schedule['scope_asset_filter_key'] != asset" in registry
    assert 'f\'{OBJECT_STORAGE_SYSTEM_ASSET_TYPE}:{item["value"]}\'' in support
    assert "'scope_asset_filter_key': f'{scope_asset_type}:{scope_asset_id}'" in presentation


def test_schedule_actions_preserve_safe_registry_context_and_form_order() -> None:
    template = read(TEMPLATE)
    routes = read(ROUTES)

    assert 'from app.access.authentication.session import safe_next_url' in routes
    assert 'def _schedule_return_url(value: str | None) -> str:' in routes
    assert "key != 'edit_schedule_id'" in routes
    assert "request.form.get('next')" in routes
    assert 'return redirect(return_url)' in routes
    assert 'name="next" value="{{ request.full_path.rstrip(\'?\') }}"' in template
    assert 'name="next" value="{{ return_url }}"' in template

    identity = template.index('Schedule Identity</h3>')
    contract = template.index('Report Contract</h3>')
    scope = template.index('Infrastructure Scope</h3>')
    timing_delivery = template.index('Timing &amp; Delivery</h3>')
    assert identity < contract < scope < timing_delivery


def test_schedule_run_history_retains_contract_snapshot_after_schedule_deletion() -> None:
    model = read(ROOT / 'app/models/report.py')
    service = read(SERVICE)
    support = read(ROOT / 'app/reports/schedules/support.py')
    presentation = read(PRESENTATION)
    template = read(TEMPLATE)
    migration = read(ROOT / 'migrations/versions/20260816_schedule_run_evidence.py')

    assert 'schedule_snapshot: Mapped[dict[str, Any] | None]' in model
    assert 'run.schedule_snapshot = _build_schedule_evidence_snapshot(schedule)' in service
    assert 'def build_schedule_evidence_snapshot(schedule: ReportSchedule)' in support
    assert "'scope_asset_label': schedule.scope_asset_label_snapshot" in support
    assert "raw_snapshot = getattr(run, 'schedule_snapshot', None)" in presentation
    assert 'snapshot = raw_snapshot if isinstance(raw_snapshot, dict) else {}' in presentation
    assert "'schedule_evidence': schedule_evidence" in presentation
    assert 'Retained Schedule Contract' in template
    assert 'schedule-run contract snapshots remain available after deletion' in template
    assert "revision = '20260816_schedule_run_evidence'" in migration
    assert "down_revision = '20260816_report_lifecycle'" in migration
    assert 'json_build_object(' in migration


def test_schedule_create_modal_uses_cluster_bound_namespace_dropdown() -> None:
    template = read(TEMPLATE)
    service = read(SERVICE)
    support = read(ROOT / 'app/reports/schedules/support.py')
    scope = read(ROOT / 'app/reports/scope.py')
    script = read(ROOT / 'app/static/js/report_schedules.js')

    assert 'data-schedule-namespaces-by-cluster=' in template
    assert '<select name="namespace"' in template
    assert 'data-schedule-namespace' in template
    assert '<input type="text"\n                               name="namespace"' not in template
    assert 'All Namespaces' in template
    # Only the selected cluster may trigger Namespace inventory reads.
    assert "'namespace_options_by_cluster': _get_namespace_options_by_cluster(selected_cluster_id)" in service
    assert 'get_namespace_options_by_cluster as _get_namespace_options_by_cluster' in service
    assert 'def get_namespace_options_by_cluster(cluster_id: str | None = None)' in support
    assert 'return get_report_namespace_options_by_cluster(cluster_id) if cluster_id else {}' in support
    assert 'def get_report_namespace_options_by_cluster(cluster_id: str | None = None)' in scope
    assert 'query.filter(NamespaceInventory.cluster_id == cluster_id)' in scope
    assert 'NamespaceInventory.namespace' in scope
    assert 'filter_current_generation(' in scope
    assert 'scheduleNamespacesByCluster' in script
    assert 'syncNamespaceOptions' in script
    assert "clusterSelect?.addEventListener('change', syncNamespaceOptions)" in script


def test_schedule_create_modal_uses_kaori_contract_workspace_layout() -> None:
    template = read(TEMPLATE)

    assert 'data-schedule-form-layout="contract-v4"' in template
    for block in ('identity', 'report-contract', 'infrastructure-scope', 'timing-delivery'):
        assert f'data-schedule-form-block="{block}"' in template
    assert "'expanded') %}" in template or "'expanded') %}" in template
    assert 'Schedule Identity' in template
    assert 'Report Contract' in template
    assert 'Infrastructure Scope' in template
    assert 'Timing &amp; Delivery' in template
    assert 'Delivery & State</h3>' not in template
    assert 'Schedule Timing</h3>' not in template


def test_schedule_detail_modal_uses_four_read_only_contract_blocks() -> None:
    template = read(TEMPLATE)

    assert 'data-schedule-detail-layout="contract-v4"' in template
    for block in ('overview', 'scope-contract', 'timing-delivery', 'execution-state'):
        assert f'data-schedule-detail-block="{block}"' in template
    for label in (
        'Schedule Overview',
        'Scope &amp; Contract',
        'Timing &amp; Delivery',
        'Execution State',
    ):
        assert label in template
    assert 'The canonical report definition reused by every scheduled execution.' not in template


def test_schedule_form_submit_uses_shared_primary_button_without_changing_post() -> None:
    from jinja2 import Environment

    template = read(TEMPLATE)
    Environment().parse(template)
    assert '{% import "components/action_button.html" as action_button %}' in template
    schedule_form = template.split('{% macro schedule_form(', 1)[1].split('{%- endmacro %}', 1)[0]
    assert "action_button.classes('primary')" in schedule_form
    assert 'class="inline-flex min-h-9' not in schedule_form
    for token in (
        'method="POST"',
        'action="{{ form_action }}"',
        'csrf_token',
        'data-schedule-form',
        'data-operation-submit',
        'data-loading-label="{{ loading_label }}"',
        '{{ submit_label }}',
        'name="next"',
    ):
        assert token in schedule_form


def test_schedule_run_now_and_delete_confirmation_use_canonical_action_states() -> None:
    from jinja2 import Environment

    template = read(TEMPLATE)
    shared = read(ROOT / 'app/templates/components/action_button.html')
    Environment().parse(template)

    run_form = template.split('action="{{ url_for(\'reports.run_schedule\', schedule_id=schedule.id) }}"', 1)[1].split(
        '</form>', 1
    )[0]
    delete_form = template.split('action="{{ url_for(\'reports.delete_schedule\', schedule_id=schedule.id) }}"', 1)[
        1
    ].split('</form>', 1)[0]

    for endpoint in ('reports.run_schedule', 'reports.delete_schedule'):
        opener = template.split(f"{{{{ url_for('{endpoint}', schedule_id=schedule.id) }}}}", 1)[0]
        assert 'method="POST"' in opener.rsplit('<form', 1)[1]
    assert "action_button.classes('primary')" in run_form
    assert "action_button.classes('critical')" in delete_form
    for form in (run_form, delete_form):
        assert 'class="inline-flex min-h-9' not in form
        assert 'name="csrf_token"' in form
        assert 'name="next"' in form
        assert 'data-operation-submit' in form
        assert 'data-operation-submit-label' in form

    assert 'data-loading-label="Queueing Report..."' in run_form
    assert 'not payload.run_actions_enabled' in run_form
    assert 'disabled title="Artifact storage is unavailable."' in run_form
    assert 'data-loading-label="Deleting Schedule..."' in delete_form
    assert 'data-dialog-target="schedule-delete-{{ loop.index }}"' in template
    assert 'Confirm Schedule Deletion' in template

    # The existing macro owns focus, active and disabled behavior, not the page.
    for state in (
        'active:bg-kaori-primary-dark',
        'active:opacity-80',
        'focus-visible:ring-2',
        'disabled:cursor-not-allowed',
    ):
        assert state in shared


def test_schedule_posture_metrics_use_compact_source_owned_labels() -> None:
    template = read(TEMPLATE)
    service = read(SERVICE)

    assert "table_label.count_text(payload.summary_cards|length, 'Indicator')" in template
    assert "table_label.count_text(payload.scheduler_context|length, 'Check')" in template
    metrics = template.split('{% for card in payload.summary_cards %}', 1)[1].split('{% endfor %}', 1)[0]
    assert metrics.index('</div>') < metrics.index('{{ card.value }}') < metrics.index('{{ card.caption }}')
    for caption in ('Saved definitions', 'Enabled · Next run', 'Disabled definitions', 'Recent run sample'):
        assert f"'caption': '{caption}'" in service
    assert "'label': 'Successful Runs'" in service
    assert "successful_runs = sum(1 for item in recent_runs if item['status'] == 'success')" in service
    assert 'def _get_recent_runs(limit: int = 8)' in service


def test_schedule_operations_intro_and_registry_guides_keep_filtered_counts_local() -> None:
    from jinja2 import Environment

    template = read(TEMPLATE)
    Environment().parse(template)

    intro = template.index("section_intro.render('Reporting Automation'")
    workspace = template.index('id="schedule-operations-workspace"')
    assert intro < workspace
    assert 'components/section_intro.html' in template
    assert 'components/info_tip.html' in template
    assert 'Lifecycle Workspace' not in template
    navigation = template.split('framed_workspace_tabs.render_navigation(', 1)[1].split('}}', 1)[0]
    assert 'total_items' not in navigation
    assert "hx_target='#schedule-operations-workspace'" in navigation
    assert "hx_select='#schedule-operations-workspace'" in navigation
    for guide, count in (
        ('schedule-registry-guide', 'payload.pagination.total_items'),
        ('schedule-runs-registry-guide', 'payload.run_pagination.total_items'),
    ):
        marker = f"info_tip.render('{guide}'"
        assert template.count(marker) == 1
        assert template.index(f'table_label.result_count({count})') < template.index(marker)
    assert template.count("variant='guide'") == 2


def test_schedule_dependency_copy_preserves_full_readiness_evidence() -> None:
    template = read(TEMPLATE)
    delivery = read(ROOT / 'app/reports/schedules/delivery.py')

    for caption in (
        'Schedule contract and timing stored.',
        'Report artifact storage is writable.',
        'Managed in Integrations.',
    ):
        assert caption in delivery
    assert "if storage_context.get('ready') else ''" in delivery
    assert "'description': str(storage_context['description'])" in delivery
    assert "'description': str(worker_context['description'])" in delivery
    assert '{% if item.compact_description %}' in template
    assert 'title="{{ item.description }}">{{ item.compact_description }}</span>' in template
    assert '<span class="sr-only">{{ item.description }}</span>' in template
