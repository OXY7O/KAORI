#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LOCK_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1.md'
LOCK_V1_1_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_1.md'
LOCK_V1_2_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_2.md'
LOCK_V1_3_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_3.md'
LOCK_V1_4_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_4.md'
LOCK_V1_5_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_5.md'
LOCK_V1_6_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_6.md'
LOCK_V1_7_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_7.md'
LOCK_V1_8_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_8.md'
LOCK_V1_9_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V1_9.md'
LOCK_V2_0_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V2_0.md'
LOCK_V2_1_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V2_1.md'
LOCK_V2_2_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_LOCK_V2_2.md'
OVERVIEW_LOCK_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_OVERVIEW_LOCK_V1.md'
OVERVIEW_LOCK_V1_1_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_OVERVIEW_LOCK_V1_1.md'
DATA_LIFECYCLE_LOCK_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1.md'
DATA_LIFECYCLE_LOCK_V1_1_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_1.md'
DATA_LIFECYCLE_LOCK_V1_2_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_2.md'
DATA_LIFECYCLE_LOCK_V1_3_DOC = ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_3.md'
AUDIT_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_AUDIT_2026_08_08.md'
AUDIT_V1_1_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_1_AUDIT_2026_08_08.md'
AUDIT_V1_2_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_2_AUDIT_2026_08_08.md'
AUDIT_V1_3_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_3_AUDIT_2026_08_08.md'
AUDIT_V1_4_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_4_AUDIT_2026_08_08.md'
AUDIT_V1_5_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_5_AUDIT_2026_08_08.md'
AUDIT_V1_6_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_6_AUDIT_2026_08_08.md'
AUDIT_V1_7_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_7_AUDIT_2026_08_08.md'
AUDIT_V1_8_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_8_AUDIT_2026_08_08.md'
AUDIT_V1_9_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V1_9_AUDIT_2026_08_08.md'
AUDIT_V2_0_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V2_0_AUDIT_2026_08_08.md'
AUDIT_V2_1_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V2_1_AUDIT_2026_08_08.md'
AUDIT_V2_2_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_FINAL_LOCK_V2_2_AUDIT_2026_08_08.md'
OVERVIEW_AUDIT_DOC = ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_OVERVIEW_FINAL_LOCK_AUDIT_2026_08_08.md'
OVERVIEW_AUDIT_V1_1_DOC = (
    ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_OVERVIEW_FINAL_LOCK_V1_1_AUDIT_2026_08_08.md'
)
DATA_LIFECYCLE_AUDIT_DOC = (
    ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_AUDIT_2026_08_08.md'
)
DATA_LIFECYCLE_AUDIT_V1_1_DOC = (
    ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_V1_1_AUDIT_2026_08_08.md'
)
DATA_LIFECYCLE_AUDIT_V1_2_DOC = (
    ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_V1_2_AUDIT_2026_08_08.md'
)
DATA_LIFECYCLE_AUDIT_V1_3_DOC = (
    ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_V1_3_AUDIT_2026_08_08.md'
)
QUALITY_GATE = ROOT / 'scripts/quality_gate.sh'
CORE_UI_LOCK = ROOT / 'scripts/verify_core_workspace_ui_lock.py'

TEMPLATE_ROOTS = (
    ROOT / 'app/templates/platform_operations',
    ROOT / 'app/templates/platform_operations/jobs',
)

RAW_PALETTE = re.compile(
    r'\b(?:bg|text|border|ring|shadow|fill|stroke)-'
    r'(?:red|green|blue|amber|yellow|gray|slate|zinc|neutral|stone|indigo|purple|violet|pink|rose|cyan|teal|emerald|lime|orange|sky)-'
    r'\d{2,3}(?:/\d{1,3})?\b'
)
RAW_HEX = re.compile(r'(?<![\w-])#[0-9a-fA-F]{3,8}\b')
ARBITRARY_TEXT = re.compile(r'\btext-\[[^\]]+\]')
INLINE_STYLE = re.compile(r'\bstyle\s*=', re.I)
INLINE_HANDLER = re.compile(r'\bon(?:click|change|input|submit|load|error|keyup|keydown)\s*=', re.I)
UPPERCASE_UTILITY = re.compile(r'\buppercase\b')
TABLIST = re.compile(r'role=["\']tablist["\']', re.I)

OBSOLETE = (
    'app/templates/platform_operations/kubernetes/_tabs.html',
    'app/templates/platform_operations/jobs/executions/partials/_hero_context_metrics.html',
    'app/templates/platform_operations/jobs/executions/partials/_hero_metadata.html',
)


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def has_jinja_assignment(source: str, variable: str, value: str) -> bool:
    pattern = rf'{{%\s*set\s+{re.escape(variable)}\s*=\s*(["\']){re.escape(value)}\1\s*%}}'
    return re.search(pattern, source) is not None


def template_files() -> list[Path]:
    result: list[Path] = []
    for root in TEMPLATE_ROOTS:
        if root.exists():
            result.extend(root.rglob('*.html'))
    return sorted(result)


def main() -> int:
    errors: list[str] = []

    for doc in (
        LOCK_DOC,
        LOCK_V1_1_DOC,
        LOCK_V1_2_DOC,
        LOCK_V1_3_DOC,
        LOCK_V1_4_DOC,
        LOCK_V1_5_DOC,
        LOCK_V1_6_DOC,
        LOCK_V1_7_DOC,
        LOCK_V1_8_DOC,
        LOCK_V1_9_DOC,
        LOCK_V2_0_DOC,
        LOCK_V2_1_DOC,
        LOCK_V2_2_DOC,
        OVERVIEW_LOCK_DOC,
        OVERVIEW_LOCK_V1_1_DOC,
        DATA_LIFECYCLE_LOCK_DOC,
        DATA_LIFECYCLE_LOCK_V1_1_DOC,
        DATA_LIFECYCLE_LOCK_V1_2_DOC,
        DATA_LIFECYCLE_LOCK_V1_3_DOC,
        AUDIT_DOC,
        AUDIT_V1_1_DOC,
        AUDIT_V1_2_DOC,
        AUDIT_V1_3_DOC,
        AUDIT_V1_4_DOC,
        AUDIT_V1_5_DOC,
        AUDIT_V1_6_DOC,
        AUDIT_V1_7_DOC,
        AUDIT_V1_8_DOC,
        AUDIT_V1_9_DOC,
        AUDIT_V2_0_DOC,
        AUDIT_V2_1_DOC,
        AUDIT_V2_2_DOC,
        OVERVIEW_AUDIT_DOC,
        OVERVIEW_AUDIT_V1_1_DOC,
        DATA_LIFECYCLE_AUDIT_DOC,
        DATA_LIFECYCLE_AUDIT_V1_1_DOC,
        DATA_LIFECYCLE_AUDIT_V1_2_DOC,
        DATA_LIFECYCLE_AUDIT_V1_3_DOC,
    ):
        if not doc.exists():
            errors.append(f'missing lock artifact: {doc.relative_to(ROOT).as_posix()}')

    templates = template_files()
    for path in templates:
        relative = path.relative_to(ROOT).as_posix()
        source = path.read_text(encoding='utf-8')
        if RAW_HEX.search(source):
            errors.append(f'{relative}: raw hex color is forbidden')
        if RAW_PALETTE.search(source):
            errors.append(f'{relative}: raw Tailwind palette utility is forbidden')
        if ARBITRARY_TEXT.search(source):
            errors.append(f'{relative}: arbitrary text size is forbidden')
        if INLINE_STYLE.search(source):
            errors.append(f'{relative}: inline style is forbidden')
        if INLINE_HANDLER.search(source):
            errors.append(f'{relative}: inline DOM event handler is forbidden')
        if UPPERCASE_UTILITY.search(source):
            errors.append(f'{relative}: visible Platform Operations labels must use Title Case')
        if TABLIST.search(source):
            errors.append(f'{relative}: page-local tablist is forbidden; use shared KAORI tabs')

    overview_index = read('app/templates/platform_operations/overview/index.html')
    overview_routes = read('app/platform_operations/overview/routes.py')
    overview_presentation = read('app/platform_operations/overview/presentation.py')
    platform_menu = read('app/templates/components/navigation/platform_operations_menu.html')
    platform_init = read('app/platform_operations/__init__.py')
    for required in (
        'components/page_hero.html',
        'components/table_label.html',
        'components/operational_section_card.html',
        'Operations Center',
        '>Overview</h1>',
        'Platform Posture',
        'Workspace Posture',
        'Operating Boundaries',
        'Read-only overview; changes stay in each workspace.',
    ):
        if required not in overview_index:
            errors.append(f'Platform Operations Overview lock missing: {required}')
    for forbidden in ('hx-post=', '<form', 'type="submit"', 'role="tablist"'):
        if forbidden in overview_index:
            errors.append(f'Platform Operations Overview must remain read-only and tab-free: {forbidden}')
    for required in (
        '@any_permission_required(',
        "'jobs.view'",
        "'platform_operations.view_data_lifecycle'",
        "'kubernetes_secrets.manage_reveal'",
        'build_platform_operations_overview_context(',
    ):
        if required not in overview_routes:
            errors.append(f'Platform Operations Overview permission/route contract missing: {required}')
    for required in (
        'build_job_execution_status_context()',
        'build_data_lifecycle_overview_summary()',
        'build_kubernetes_administration_summary()',
    ):
        if required not in overview_presentation:
            errors.append(f'Platform Operations Overview domain projection missing: {required}')
    for required in (
        'review_workspace_count = attention_workspace_count + unknown_workspace_count',
        'def _overall_workspace_status(',
        'if critical_count:',
        "return 'Critical Review', 'critical'",
        'if warning_count:',
        "return 'Review Required', 'warning'",
        'if unknown_count:',
        "return 'Configuration Review', 'unknown'",
        'if active_count:',
        "return 'Active', 'info'",
        "return 'Ready', 'normal'",
        'overall_status_label, overall_status_tone = _overall_workspace_status(',
        'critical_workspace_count, warning_workspace_count, unknown_workspace_count, active_workspace_count',
        "status_label = str(kubernetes['administration_status_label'])",
        "status_tone = str(kubernetes['administration_status_tone'])",
    ):
        if required not in overview_presentation:
            errors.append(f'Platform Operations Overview semantic posture contract missing: {required}')
    if "overall_status_label, overall_status_tone = 'Configuration Review', 'unknown'" in overview_presentation:
        errors.append('Platform Operations Overview must not hard-code Configuration Review as its overall status.')

    for forbidden in (
        'inspect_celery_topology',
        'get_queue_readiness',
        'build_storage_profile',
        'preview_retention',
        'list_namespace',
        'read_namespace',
    ):
        if forbidden in overview_presentation:
            errors.append(f'Platform Operations Overview must not perform external/heavy probes: {forbidden}')
    if 'bp.register_blueprint(overview_bp)' not in platform_init:
        errors.append('Platform Operations Overview blueprint must own the /platform-operations/ landing route')
    if "url_for('platform_operations.overview.index')" not in platform_menu:
        errors.append('Platform Operations navigation must expose the Overview landing page')
    if not (
        platform_menu.index('Overview')
        < platform_menu.index('Jobs')
        < platform_menu.index('Data Lifecycle')
        < platform_menu.index('Kubernetes Admin')
    ):
        errors.append(
            'Platform Operations navigation order must be Overview → Jobs → Data Lifecycle → Kubernetes Admin'
        )

    k8s_index = read('app/templates/platform_operations/kubernetes/index.html')
    kubernetes_presentation = read('app/platform_operations/kubernetes/presentation.py')
    for required in (
        'def _administration_posture(',
        "'Setup Required'",
        "'Global Gate Disabled'",
        "'Readiness Review'",
        "'Policy Required'",
        "'Policy Scope Review'",
        "'Verification Required'",
        'Live Namespace presence, Kubernetes RBAC, and Secret identity are verified only at execution.',
        "'administration_status_label': status_label",
    ):
        if required not in kubernetes_presentation:
            errors.append(f'Kubernetes Administration factual posture contract missing: {required}')
    if 'Control Status: Protected Secret Reveal Available' in k8s_index or 'Available Controls' in k8s_index:
        errors.append('Kubernetes Administration must not hard-code protected administration capability as available')
    if 'components/workspace_tabs.html' not in k8s_index or 'workspace_tabs.render(' not in k8s_index:
        errors.append('Kubernetes Administration must use shared Integrated Workspace Tabs')
    if 'components/framed_workspace_tabs.html' in k8s_index or 'framed_workspace_tabs.render(' in k8s_index:
        errors.append('Kubernetes Administration must not add a framed parent card around peer views')
    for key in ('overview', 'secret-reveal'):
        if key not in k8s_index:
            errors.append(f'Kubernetes Administration tab missing: {key}')
    for keyboard in (
        '@keydown.arrow-right.prevent',
        '@keydown.arrow-left.prevent',
        '@keydown.home.prevent',
        '@keydown.end.prevent',
    ):
        shared = read('app/templates/components/workspace_tabs.html')
        if keyboard not in shared:
            errors.append(f'Integrated Workspace Tabs lost keyboard contract: {keyboard}')

    jobs_index = read('app/templates/platform_operations/jobs/index.html')
    if (
        'components/framed_workspace_tabs.html' not in jobs_index
        or 'framed_workspace_tabs.render_navigation(' not in jobs_index
    ):
        errors.append('Jobs & Executions parent workspace must use shared Framed Workspace Tabs')

    data_lifecycle_index = read('app/templates/platform_operations/data_lifecycle/index.html')
    if (
        'components/workspace_tabs.html' not in data_lifecycle_index
        or 'workspace_tabs.header_band_classes()' not in data_lifecycle_index
        or data_lifecycle_index.count('workspace_tabs.render_navigation(') != 1
        or not (
            0
            <= data_lifecycle_index.find('workspace_tabs.render_navigation(')
            < data_lifecycle_index.find('page_hero.shell_classes()')
        )
        or 'data-kaori-page-navigation-header' not in data_lifecycle_index
        or 'lifecycle.active_tab' not in data_lifecycle_index
        or "hx_target='#data-lifecycle-page'" not in data_lifecycle_index
        or "hx_select='#data-lifecycle-page'" not in data_lifecycle_index
        or 'header=true' not in data_lifecycle_index
        or 'framed_workspace_tabs' in data_lifecycle_index
    ):
        errors.append('Data Lifecycle must use shared above-Hero Minimal Focus navigation (#5818)')
    if 'Planned Domains' in data_lifecycle_index:
        errors.append('Data Lifecycle must expose only registered archive adapters, not Planned Domains placeholders')
    if "url_for('jobs.executions')" not in data_lifecycle_index:
        errors.append('Data Lifecycle must preserve Jobs & Executions as the canonical runtime evidence boundary')

    data_lifecycle_workspace = read('app/templates/platform_operations/data_lifecycle/partials/_domain_workspace.html')
    if 'Lifecycle Coverage' not in data_lifecycle_workspace:
        errors.append('Data Lifecycle v1.2 must expose lifecycle coverage evidence')
    retention_presentation = read('app/platform_operations/data_lifecycle/retention/presentation.py')
    retention_coverage = read('app/platform_operations/data_lifecycle/retention/domain_coverage.py')
    if (
        'from app.platform_operations.data_lifecycle.retention.domain_coverage import _domain_coverage'
        not in retention_presentation
        or "'coverage': _domain_coverage(name)" not in retention_presentation
        or "'coverage': _domain_coverage(domain.name)" not in retention_presentation
    ):
        errors.append('Platform Operations Data Lifecycle must consume the canonical coverage catalog')
    for required in (
        "'label': 'Activity Audit Table'",
        "'label': 'Notification Center'",
        "'label': 'Kubernetes'",
        "'label': 'Metrics Source'",
        "'label': 'Alertmanager'",
    ):
        if required not in retention_coverage:
            errors.append(f'Platform Operations Data Lifecycle coverage lock missing: {required}')

    analytics_domain = read('app/platform_operations/data_lifecycle/retention/domains/analytics_snapshot.py')
    analytics_registry = read('app/platform_operations/data_lifecycle/retention/domains/__init__.py')
    for required in (
        "'analytics_snapshot': AnalyticsSnapshotArchiveDomain",
        "AnalyticsSnapshot.status != 'pending'",
        'stale_deadline < cutoff_at',
        'safe_ids = [row.id for row in rows if _eligible_for_boundary(row, cutoff_at=cutoff_at)]',
    ):
        source = analytics_registry if 'AnalyticsSnapshotArchiveDomain' in required else analytics_domain
        if required not in source:
            errors.append(f'Platform Operations Analytics Snapshot lifecycle lock missing: {required}')
    if (
        "'analytics_snapshot': 'Analytics Snapshots'" not in retention_presentation
        or 'Serve Window Protection' not in data_lifecycle_workspace
    ):
        errors.append('Platform Operations Data Lifecycle must expose Analytics Snapshots and Serve Window Protection')

    execution_workspace = read('app/templates/platform_operations/jobs/executions/_workspace.html')
    shared_tabs = read('app/templates/components/content_tabs.html')
    if (
        'components/content_tabs.html' not in execution_workspace
        or 'content_tabs.render_links(' not in execution_workspace
        or 'embedded=true' not in execution_workspace
    ):
        errors.append('Execution Workspace must use shared Capacity Analysis Content Tabs')
    if 'id="{{ tabset_id }}-{{ tab_id }}-nav-badge"' not in shared_tabs:
        errors.append('Content Tabs must retain the server-owned live count badge hook')
    if 'integrations/components/' in execution_workspace:
        errors.append('Jobs must not depend on Integration-specific presentation components')

    status_refresh = read('app/templates/platform_operations/jobs/executions/partials/_status_refresh.html')
    status_oob = read('app/templates/platform_operations/jobs/executions/partials/_status_oob.html')
    if '_status_oob.html' not in status_refresh:
        errors.append('Execution status refresh must compose the shared OOB counter fragment')
    for key in ('active', 'registry', 'queues'):
        if f'id="execution-{key}-nav-badge"' not in status_oob:
            errors.append(f'Execution live OOB count missing: {key}')

    active_jobs = read('app/templates/platform_operations/jobs/executions/partials/_active_jobs.html')
    if 'hx-trigger="every 15s"' not in active_jobs or '{% if active_job_rows %}hx-get=' in active_jobs:
        errors.append('Active Work polling must remain live even when no active execution is rendered')
    if "('Active Attention', job_stats.active_attention)" not in active_jobs:
        errors.append('Active Work must distinguish active intervention from recent terminal attention')
    if '_status_oob.html' not in active_jobs or 'document.hidden' not in active_jobs:
        errors.append('Active Work must share OOB summary refresh and pause polling while the browser is hidden')
    if '{% if include_status_oob|default(false) %}' not in active_jobs:
        errors.append('Active Work OOB summary fragments must be response-only and never leak into the initial page')
    if 'components/states/_empty_state.html' not in active_jobs or not has_jinja_assignment(
        active_jobs, 'empty_state_label', 'Queue Clear'
    ):
        errors.append('Active Work healthy zero state must use the canonical KAORI empty-state component')
    status_poller = read('app/templates/platform_operations/jobs/executions/partials/_status_poller.html')
    if "if selected_job_tab != 'active'" not in execution_workspace or 'document.hidden' not in status_poller:
        errors.append(
            'Execution summary polling must not overlap Active Work and must pause while the browser is hidden'
        )

    job_presentation = read('app/platform_operations/jobs/presentation.py')
    for required in (
        "_ACTIVE_ATTENTION_STATUSES = ('retrying', 'cancel_requested')",
        "_RECENT_ATTENTION_STATUSES = ('failed', 'partially_succeeded', 'expired')",
        'JobExecution.completed_at >= cutoff',
        'def _execution_summary(',
        "func.count(func.distinct(JobExecution.queue_name)).label('queues')",
        'queue_names.update(definition.queue_name for definition in list_job_definitions())',
        'topology = inspect_celery_topology() if queue_names else None',
        'get_queue_readiness(queue_name, topology=topology)',
        '.group_by(JobExecution.queue_name)',
    ):
        if required not in job_presentation:
            errors.append(f'Jobs v1.1 operational semantics missing: {required}')

    registry = read('app/templates/platform_operations/jobs/executions/partials/_registry.html')
    for required in (
        'components/loading_bar.html',
        'components/pagination.html',
        'components/table.html',
        'components/table_label.html',
        'components/table_registry.html',
        'table_registry.filter_form',
        'table_registry.clear_filters_link',
        'table_registry.footer',
        'job_pagination.allowed_per_page',
        'components/resource_detail_modal.html',
        'resource_detail_modal.detail_button(',
        'resource_detail_modal.host(',
        "url_for('jobs.execution_details'",
    ):
        if required not in registry:
            errors.append(f'Execution Registry final contract missing: {required}')
    if "('Total Records', job_stats.total)" in registry:
        errors.append('Execution Registry must not reintroduce unfiltered global metric strips')
    if 'hx-trigger="every 15s"' not in registry or 'document.hidden' not in registry:
        errors.append('Execution Registry must refresh in the background and pause while hidden')
    if 'lg:flex-nowrap' not in registry:
        errors.append('Execution Registry filters must remain one-row on desktop')

    execution_detail = read('app/templates/platform_operations/jobs/executions/partials/_execution_details.html')
    for required in (
        'data-kaori-detail-variant="job-execution"',
        'data-resource-detail-header',
        'data-resource-detail-summary',
        'Execution Snapshot',
        'Execution Outcome',
        'Execution Context',
        'Lifecycle Timeline',
        'Committed Result Evidence',
        'Additional Execution Evidence',
        'Technical References',
        'detail.resource_sheet()',
        'detail.inventory_fact_grid(execution.result_summary, columns=2)',
        'view_more.render(',
        "closed_label='View More'",
        'progress_bar.job_progress',
        'Recorded Error Evidence',
        'No Result Summary Recorded',
        'execution.public_id',
        'execution.task_id',
    ):
        if required not in execution_detail:
            errors.append(f'Execution detail evidence contract missing: {required}')
    if "execution.error_code != '-'" not in execution_detail or (
        "execution.error_message != 'No execution error was recorded.'" not in execution_detail
    ):
        errors.append('Execution detail must condition recorded errors on committed evidence')
    if any(raw in execution_detail for raw in ('payload_json', 'deduplication_key', 'parameter_fingerprint')):
        errors.append('Execution detail must not render raw execution payloads or fingerprints')

    queue_activity = read('app/templates/platform_operations/jobs/executions/partials/_queue_activity.html')
    for required in (
        'Worker Readiness',
        "fragment='queues'",
        'worker_readiness.description',
        'hx-trigger="every 15s"',
        'document.hidden',
    ):
        if required not in queue_activity:
            errors.append(f'Queue Activity worker-readiness contract missing: {required}')

    if (
        'Operational Attention' not in jobs_index
        or 'job_stats.attention + configuration_stats.attention' not in jobs_index
    ):
        errors.append('Jobs hero must present combined Operational Attention')

    job_catalog = read('app/definitions/catalogs/platform_operations/jobs/registered_jobs.yaml')
    configuration_templates = re.findall(r'^\s*configuration_template:\s*([^#\s]+)', job_catalog, flags=re.MULTILINE)
    if not configuration_templates:
        errors.append('Registered Jobs catalog must declare configuration templates')
    for template_name in configuration_templates:
        if not template_name.startswith('platform_operations/jobs/configuration/definitions/'):
            errors.append(f'Registered Jobs template path is outside the canonical namespace: {template_name}')
            continue
        if not (ROOT / 'app/templates' / template_name).is_file():
            errors.append(f'Registered Jobs template path does not exist: {template_name}')

    job_routes = read('app/platform_operations/jobs/routes.py')
    for required in (
        "if active_section == 'configuration':",
        'build_job_configuration_summary_context',
        "tab_override=fragment if fragment in {'active', 'registry', 'queues'} else None",
    ):
        if required not in job_routes:
            errors.append(f'Jobs demand-loading contract missing: {required}')
    if 'include_queue_activity' in job_routes:
        errors.append('Jobs must not rebuild inactive Queue Activity data')
    job_workspace = read('app/templates/platform_operations/jobs/configuration/_job_workspace.html')
    if 'sync_progress' in job_workspace or '_quick_sync_status.html' in job_workspace or 'sync_progress' in job_routes:
        errors.append('Job Configuration must not reintroduce Inventory Sync progress toasts')
    configuration_workspace = read('app/templates/platform_operations/jobs/configuration/_workspace.html')
    if 'Planned Job Definitions' in configuration_workspace:
        errors.append('Job Configuration must list registered jobs only; Planned Job Definitions is retired')
    if 'Centralized orchestration with domain-owned execution.' not in configuration_workspace:
        errors.append('Job Configuration compact orchestration helper copy is missing')
    materialization_job = read(
        'app/templates/platform_operations/jobs/configuration/definitions/_materialization_job.html'
    )
    if 'Keep the last successful snapshot available.' not in materialization_job:
        errors.append('Materialization stale-fallback helper copy must remain compact')
    for relative in (
        'app/templates/platform_operations/jobs/configuration/definitions/inventory_sync.html',
        'app/templates/platform_operations/jobs/configuration/definitions/tls_certificate_sync.html',
        'app/templates/platform_operations/jobs/configuration/definitions/_materialization_job.html',
    ):
        source = read(relative)
        if (
            'Policy Timeline' not in source
            or 'overflow-hidden rounded-xl border border-outline-subtle bg-surface-card' not in source
        ):
            errors.append(f'Job Configuration clear Policy Timeline surface missing: {relative}')
    report_schedule = read('app/templates/platform_operations/jobs/configuration/definitions/report_schedule.html')
    if (
        'overflow-hidden rounded-xl border border-outline-subtle bg-surface-card' not in report_schedule
        or 'max-h-64 divide-y divide-outline-subtle overflow-y-auto' not in report_schedule
        or 'flex min-w-0 items-center justify-between gap-3 px-4 py-2.5' not in report_schedule
        or 'No delivery channels configured.' not in report_schedule
        or "table_label.status_label(channel.status, channel.tone, none, 'detail')" not in report_schedule
    ):
        errors.append('Report delivery channels must use approved bounded status rows')

    namespace_table = read(
        'app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_table_content.html'
    )
    if (
        "table_ui.table_classes('w-full table-fixed')" not in namespace_table
        or 'w-full overflow-x-auto' not in namespace_table
        or 'min-w-[980px]' in namespace_table
    ):
        errors.append('Namespace Policies must preserve canonical responsive table scroll geometry')
    for width in ('w-[38%]', 'w-[16%]', 'w-[20%]', 'w-[26%]'):
        if width not in namespace_table:
            errors.append(f'Namespace Policies proportional column contract missing: {width}')
    if 'data-kaori-auto-submit' not in namespace_table:
        errors.append('Namespace Policies page-size control must retain shared auto-submit ownership')
    if not has_jinja_assignment(namespace_table, 'empty_state_label', 'No Results'):
        errors.append('Namespace Policies filtered zero state must use canonical No Results semantics')
    if (
        not has_jinja_assignment(namespace_table, 'blocked_state_variant', 'table')
        or 'components/states/_blocked_state.html' not in namespace_table
    ):
        errors.append('Namespace Policies unavailable live source must use the canonical table blocker')

    secret_workspace = read('app/templates/platform_operations/kubernetes/_secret_reveal_workspace.html')
    admin_overview_guides = read('app/templates/platform_operations/kubernetes/_overview_workspace.html')
    admin_summary_oob = read('app/templates/platform_operations/kubernetes/_summary_oob.html')
    admin_readiness_guides = read('app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html')
    admin_namespace_guides = read(
        'app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_section.html'
    )
    if (
        "info_tip.render('kubernetes-administration-controls-guide'" not in admin_overview_guides
        or "info_tip.render('kubernetes-secret-reveal-readiness-guide'" not in admin_readiness_guides
        or "info_tip.render('kubernetes-secret-reveal-namespace-policies-guide'" not in admin_namespace_guides
        or "table_label.metadata_label('Committed State'" in admin_overview_guides
        or "table_label.metadata_label('Committed State'" in secret_workspace
        or 'info_tip.render(' in secret_workspace
        or "table_label.metadata_label('Kubernetes API', icon='server')" not in admin_namespace_guides
        or "table_label.metadata_label(namespace_summary.enabled ~ ' Enabled'" in admin_namespace_guides
        or "table_label.metadata_label(table_label.count_text(namespace_summary.total, 'Namespace')"
        not in admin_namespace_guides
        or 'kubernetes-admin-control-count' in admin_overview_guides + admin_summary_oob
        or 'id="kubernetes-admin-overview-metric-1"' not in admin_summary_oob
        or 'id="kubernetes-admin-controls-list" hx-swap-oob="innerHTML"' not in admin_summary_oob
    ):
        errors.append('Kubernetes Administration must preserve nonredundant labels and scoped operational Guides')
    if (
        'Global Reveal Remains Disabled' not in secret_workspace
        or 'KUBERNETES_SECRET_REVEAL_ENABLED=true' not in secret_workspace
    ):
        errors.append('Secret Reveal global guardrail guidance must remain visible when disabled')

    reveal_policy = read('app/kubernetes/operations/secrets/reveal_policy.py')
    for required in (
        'class NamespaceSourceSnapshot:',
        'def cluster_reveal_readiness_evidence(',
        'except (RuntimeError, ValueError):',
        'credential_configured = False',
        "'credential_configured': credential_configured",
        "state='unavailable'",
        "live_state = 'unknown'",
        'get_namespace_source_snapshot(cluster, refresh=refresh_source)',
        'verify_live_namespace(cluster, normalized_namespace)',
    ):
        if required not in reveal_policy:
            errors.append(f'Secret Reveal v1.3 readiness/source contract missing: {required}')

    secret_service = read('app/platform_operations/kubernetes/secret_reveal/service.py')
    for required in (
        'refresh_namespace_source: bool = False',
        "row['live_state'] == 'missing'",
        "row['live_state'] == 'unknown'",
        "'namespace_source': namespace_source_context",
        "'selected_cluster_readiness': selected_cluster_readiness",
    ):
        if required not in secret_service:
            errors.append(f'Secret Reveal v1.3 presentation contract missing: {required}')

    kubernetes_routes = read('app/platform_operations/kubernetes/routes.py')
    if "refresh_namespace='1'" not in kubernetes_routes:
        errors.append('Secret Reveal initial lazy load must explicitly refresh the namespace source')

    namespace_section = read(
        'app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_section.html'
    )
    for required in (
        'Live Namespace Source Unavailable',
        'Refreshed {{ namespace_source.last_successful_at }}',
        'Last successful {{ namespace_source.last_successful_at }}',
        'refresh_namespace=1',
        'data-lucide="refresh-cw"',
    ):
        if required not in namespace_section:
            errors.append(f'Secret Reveal live-source evidence missing: {required}')
    if 'refresh_namespace' in namespace_section.split('hx-trigger=', 1)[1].split('class=', 1)[0]:
        errors.append('Secret Reveal search/filter trigger must not request a live namespace refresh')

    for required in (
        '>Live Namespace<',
        '>Actions<',
        'data-kaori-namespace-policy-editor',
        'Save Policy',
        "live_label = 'Available'",
        "else 'Unknown'",
        'x-data="{ initial:',
        ':disabled="current === initial"',
        "value != 'disabled' and (not selected_cluster_ready or row.live_state != 'available')",
    ):
        if required not in namespace_table:
            errors.append(f'Secret Reveal namespace-row contract missing: {required}')

    cluster_workspace = read('app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html')
    for required in (
        'Cluster Credential',
        'selected_cluster_readiness.credential_configured',
        'Read-only prerequisite',
        'Operator attestation',
        'section_intro.render(',
        'operational_section.shell_classes()',
        'secret-reveal-cluster-readiness-heading',
        'content_tabs.render_controlled_links(',
        'embedded=true',
        'secret-reveal-management-panel-prerequisites',
        'secret-reveal-management-panel-policies',
        'secret-reveal-readiness-section',
        'Cluster Access Configuration',
        ':value="activeTab"',
        'sm:grid-cols-2 lg:grid-cols-3',
        'aria-labelledby="secret-reveal-kubernetes-boundary-heading"',
        "action_button.classes('primary')",
        'Policies activate only when cluster readiness is satisfied.',
        'secret-reveal-selected-cluster-posture',
        'hx-swap-oob="outerHTML"',
    ):
        if required not in cluster_workspace:
            errors.append(f'Secret Reveal cluster-readiness contract missing: {required}')
    for retired in ('xl:col-span-7', 'xl:col-span-5'):
        if retired in cluster_workspace:
            errors.append(f'Secret Reveal Cluster Readiness uses retired cramped layout: {retired}')
    if '<aside class="overflow-hidden rounded-2xl border border-kaori-primary bg-kaori-primary' in cluster_workspace:
        errors.append('Secret Reveal Kubernetes Boundary must not return to a solid Violet surface')
    if (
        not has_jinja_assignment(cluster_workspace, 'empty_state_label', 'Setup Required')
        or 'components/states/_empty_state.html' not in cluster_workspace
    ):
        errors.append('Secret Reveal no-cluster state must use the canonical KAORI setup empty state')

    # Administration presents committed configuration evidence, not a duplicate
    # reveal-request flow. The actual policy and approval gates are verified below.
    for required in (
        'Global Reveal Gate',
        'Protected Clusters',
        'Enabled Namespaces',
        'Selected Cluster Readiness',
        'Configured prerequisites and policies do not prove live access.',
        'Reveal execution rechecks Namespace policy, user authorization, session verification and Kubernetes RBAC.',
        'secret-reveal-protected-cluster-count',
        'secret-reveal-enabled-namespace-count',
        'secret-reveal-selected-cluster-posture',
    ):
        if required not in secret_workspace:
            errors.append(f'Secret Reveal configuration/boundary evidence missing: {required}')

    cluster_workspace = read('app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html')
    for required in (
        'Kubernetes Boundary',
        'Least-privilege Kubernetes RBAC remains the final authorization boundary.',
        'Configured readiness does not establish live Secret access.',
    ):
        if required not in cluster_workspace:
            errors.append(f'Secret Reveal Kubernetes boundary evidence missing: {required}')

    protected_reveal_service = read('app/kubernetes/operations/secrets/reveal_service.py')
    protected_reveal_read_model = read('app/kubernetes/operations/secrets/reveal_read_model.py')
    for required in (
        'cluster_reveal_readiness,',
        'def _cluster_ready(cluster: Cluster) -> bool:',
        'return cluster_reveal_readiness(cluster)',
        'def get_reveal_clusters() -> list[Cluster]:',
        'if _cluster_ready(cluster) and get_configured_enabled_namespace_names(cluster.id)',
    ):
        if required not in protected_reveal_read_model:
            errors.append(f'Secret Reveal v1.5 read-model authority missing: {required}')
    for required in (
        '_cluster_ready as _cluster_ready,',
        'get_reveal_clusters as get_reveal_clusters,',
        'get_reveal_page_context as get_reveal_page_context,',
        'get_configured_enabled_namespace_names,',
        'get_enabled_namespace_names,',
        'get_namespace_policy,',
        'configured_names = get_configured_enabled_namespace_names(normalized_cluster_id)',
        'namespaces = get_enabled_namespace_names(normalized_cluster_id)',
        'namespace_policy = get_namespace_policy(cluster.id, target.namespace)',
        'current_policy = get_namespace_policy(record.cluster_id, record.namespace)',
        'current_policy != record.policy',
    ):
        if required not in protected_reveal_service:
            errors.append(f'Secret Reveal v1.5 cross-workspace authority missing: {required}')

    protected_live_service = read('app/kubernetes/operations/secrets/live_service.py')
    verified_namespace_block = (
        protected_live_service.split('def list_verified_namespaces(', 1)[1].split('def list_live_secrets(', 1)[0]
        if 'def list_verified_namespaces(' in protected_live_service
        else ''
    )
    for required in (
        'api.read_namespace(name=namespace, _request_timeout=10)',
        'if status == 404:',
        'without broad Secret list/watch access',
    ):
        if required not in verified_namespace_block:
            errors.append(f'Secret Reveal configured-only namespace verification missing: {required}')
    if '.list_namespace()' in verified_namespace_block:
        errors.append('Protected Reveal configured namespace verification must not require broad Namespace LIST')

    secret_settings_routes = read('app/platform_operations/kubernetes/secret_reveal/routes.py')
    for required in (
        "if request.headers.get('HX-Request') != 'true':",
        "'kaori:notifications-changed'",
        'queue_operational_feedback(operation_feedback)',
        "'components/operational_toast.html'",
        'toast_oob=True',
        'workspace_html + summary_html + feedback_html',
    ):
        if required not in secret_settings_routes:
            errors.append(f'Secret Reveal immediate HTMX feedback contract missing: {required}')

    if '<span class="font-semibold text-content-secondary">Rows</span>' not in namespace_table:
        errors.append('Secret Reveal Namespace Policies pagination must include the visible Rows label')

    request_status = read('app/templates/kubernetes/operations/secrets/_reveal_request_status.html')
    table_registry = read('app/templates/components/table_registry.html')
    if (
        "table_registry.footer('kubernetes_operations.reveal_secret'" not in request_status
        or "resource_label='Requests'" not in request_status
        or 'pagination_ui.resource_name(resource_label, pagination.total_items)' not in table_registry
    ):
        errors.append('Protected Reveal pagination must use Title Case Request/Requests')
    if (
        "rows_aria_label='Reveal requests per page'" not in request_status
        or 'aria-label="{{ rows_aria_label }}"' not in table_registry
    ):
        errors.append('Protected Reveal pagination must use descriptive Rows Per Page accessibility copy')
    if 'uppercase tracking-wide' in request_status or 'hover:bg-kaori-soft' in request_status:
        errors.append('Protected Reveal request registry must remain Title Case and neutral-first in dark mode')

    request_form = read('app/templates/kubernetes/operations/secrets/_reveal_request_form.html')
    if 'rounded-xl bg-kaori-primary text-white' in request_form:
        errors.append('Protected Reveal informational request icon must not use a solid Bright Violet surface')
    if (
        'class="text-xs leading-5 text-content-secondary">KAORI records request details, not Secret values.'
        not in request_form
        or 'Verify and reveal once in My Requests after approval.' not in request_form
    ):
        errors.append('Protected Reveal request guidance must stay neutral and payload-free')

    protected_reveal_page = read('app/templates/kubernetes/operations/secrets/reveal.html')
    reveal_policy = read('app/kubernetes/operations/secrets/reveal_policy.py')
    for required in ("'step_up': 'Step-up authentication'", "'approval_required': 'Approval required'"):
        if required not in reveal_policy:
            errors.append(f'Protected Reveal policy engine boundary missing: {required}')
    for required in (
        "'Step-Up Required'",
        "'Approval by Policy'",
        "'Resolve Policy'",
        "'Verify Identity'",
        "'Reveal Once'",
    ):
        if required not in protected_reveal_page:
            errors.append(f'Protected Reveal request flow boundary missing: {required}')

    protected_reveal_service = read('app/kubernetes/operations/secrets/reveal_service.py')
    context_rail = read('app/templates/components/context_rail.html')
    form_context = read('app/templates/components/form_with_context_rail.html')
    for required in (
        'KUBERNETES_SECRET_REVEAL_ENABLED=true',
        'Protected Reveal globally disabled',
        'configured_reveal_namespace_count',
        'Activation Tip',
        'selection is locked by the global kill switch',
        'components/form_with_context_rail.html',
        'form_context.layout_classes()',
        'form_context.main_classes()',
        'form_context.rail_classes()',
    ):
        if required not in protected_reveal_page:
            errors.append(f'Secret Reveal v1.7 global-gate/natural-height contract missing: {required}')
    for forbidden in (
        "context_rail.layout_classes('wide')",
        'context_rail.rail_classes()',
        "context_rail.layout_classes('wide', 'stretch')",
        'context_rail.rail_classes(true)',
        "extra_classes='h-full'",
    ):
        if forbidden in protected_reveal_page:
            errors.append(f'Secret Reveal v1.7 must keep Protected Reveal panels content-driven: {forbidden}')
    for required in (
        'grid gap-6 xl:grid-cols-12 xl:items-start',
        'min-w-0 xl:col-span-8',
        'min-w-0 space-y-4 xl:col-span-4 xl:sticky xl:top-5',
    ):
        if required not in form_context:
            errors.append(f'Secret Reveal Form + Right Context contract missing: {required}')
    for required in (
        'SecretRevealNamespacePolicy',
        "SecretRevealNamespacePolicy.policy.in_(('step_up', 'approval_required'))",
        "'configured_reveal_namespace_count': configured_reveal_namespace_count",
    ):
        if required not in protected_reveal_read_model:
            errors.append(f'Secret Reveal v1.6 configured-policy evidence missing: {required}')
    for required in (
        "layout_classes(width='default')",
        'xl:items-start',
        'rail_classes()',
    ):
        if required not in context_rail:
            errors.append(f'Secret Reveal v1.7 shared context-rail contract missing: {required}')
    for forbidden in ('items-stretch', 'rail_classes(fill=false)', "align='start'"):
        if forbidden in context_rail:
            errors.append(f'Secret Reveal v1.7 shared context rail must return to natural-height geometry: {forbidden}')
    for required in (
        'mt-4 grid min-w-0 overflow-hidden rounded-xl border border-outline-subtle bg-surface-card sm:grid-cols-2 lg:grid-cols-3',
        'Readiness Controls',
        'Activation Boundary',
        'mt-4 grid min-w-0 gap-3 border-t border-outline-subtle pt-4 sm:grid-cols-2 xl:grid-cols-4',
    ):
        if required not in cluster_workspace:
            errors.append(f'Secret Reveal administration responsive readiness/boundary contract missing: {required}')
    for forbidden in (
        'grid items-stretch gap-4',
        'flex h-full flex-col overflow-hidden rounded-2xl',
        'grid flex-1 gap-3',
    ):
        if forbidden in cluster_workspace:
            errors.append(f'Secret Reveal v1.7 administration panels must remain content-driven: {forbidden}')

    if 'bg-white/70' in secret_workspace:
        errors.append('Secret Reveal administration must not use hardcoded light-only callout surfaces')
    if (
        'hover:bg-kaori-soft/40' in namespace_section
        or 'bg-kaori-soft/70' in namespace_table
        or 'hover:bg-kaori-soft/40' in namespace_table
    ):
        errors.append('Secret Reveal administration tables and refresh controls must remain neutral-first in dark mode')

    for relative in OBSOLETE:
        if (ROOT / relative).exists():
            errors.append(f'obsolete Platform Operations path reintroduced: {relative}')

    quality_gate = QUALITY_GATE.read_text(encoding='utf-8')
    if 'python scripts/verify_platform_operations_final_lock.py' not in quality_gate:
        errors.append('Platform Operations final-lock verifier is not release-gated')

    core_ui_lock = CORE_UI_LOCK.read_text(encoding='utf-8')
    for prefix in ("'app/templates/platform_operations/'", "'app/templates/platform_operations/jobs/'"):
        if prefix not in core_ui_lock:
            errors.append(f'generic locked-template verifier missing Platform Operations prefix: {prefix}')

    style_baseline = json.loads(read('docs/architecture/ui-style-debt-baseline.json')).get('files', {})
    platform_debt = [
        path
        for path in style_baseline
        if path.startswith('app/templates/platform_operations/')
        or path.startswith('app/templates/platform_operations/jobs/')
    ]
    if platform_debt:
        errors.append(
            'Platform Operations must not carry accepted UI-style debt baseline entries: '
            + ', '.join(sorted(platform_debt))
        )

    if errors:
        for error in errors:
            print(f'ERROR: {error}')
        return 1

    print(f'PASS — KAORI Platform Operations Final Lock v2.2 · {len(templates)} templates')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
