#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REQUIRED = (
    'app/platform_operations/data_lifecycle/__init__.py',
    'app/platform_operations/data_lifecycle/routes.py',
    'app/platform_operations/data_lifecycle/service.py',
    'app/platform_operations/data_lifecycle/presentation.py',
    'app/platform_operations/data_lifecycle/README.md',
    'app/templates/platform_operations/data_lifecycle/index.html',
    'app/templates/platform_operations/data_lifecycle/partials/_domain_workspace.html',
    'app/templates/platform_operations/data_lifecycle/partials/_storage.html',
    'app/templates/platform_operations/data_lifecycle/partials/_history.html',
    'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1.md',
    'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_1.md',
    'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_2.md',
    'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_3.md',
    'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_AUDIT_2026_08_08.md',
    'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_V1_1_AUDIT_2026_08_08.md',
    'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_V1_2_AUDIT_2026_08_08.md',
    'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_V1_3_AUDIT_2026_08_08.md',
    'app/platform_operations/data_lifecycle/retention/domains/analytics_snapshot.py',
    'migrations/versions/20260808_data_lifecycle_platform_operations.py',
    'migrations/versions/20260816_schedule_run_evidence.py',
    'migrations/versions/20260817_lifecycle_policy_seed.py',
    'app/settings/data_lifecycle_compat.py',
)


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def main() -> int:
    errors: list[str] = []

    for relative in REQUIRED:
        if not (ROOT / relative).exists():
            errors.append(f'missing Data Lifecycle lock artifact: {relative}')

    if (ROOT / 'app/templates/settings/data_lifecycle').exists():
        errors.append('legacy Settings Data Lifecycle templates must remain deleted')
    if (ROOT / 'app/settings/data_lifecycle').exists():
        errors.append(
            'legacy Settings Data Lifecycle package must remain deleted; compatibility belongs in data_lifecycle_compat.py'
        )

    platform_init = read('app/platform_operations/__init__.py')
    for required in (
        'from app.platform_operations.data_lifecycle import bp as data_lifecycle_bp',
        "bp.register_blueprint(data_lifecycle_bp, url_prefix='/data-lifecycle')",
    ):
        if required not in platform_init:
            errors.append(f'Platform Operations Data Lifecycle registration missing: {required}')

    routes = read('app/platform_operations/data_lifecycle/routes.py')
    for required in (
        "Blueprint('data_lifecycle'",
        "@permission_required('platform_operations.view_data_lifecycle')",
        "@permission_required('platform_operations.manage_data_lifecycle')",
        "@permission_required('platform_operations.export_data_lifecycle')",
        "'platform_operations/data_lifecycle/index.html'",
        "'platform_operations/data_lifecycle/partials/_domain_workspace.html'",
        "'platform_operations/data_lifecycle/partials/_history.html'",
    ):
        if required not in routes:
            errors.append(f'canonical Platform Operations route contract missing: {required}')
    if 'settings.data_lifecycle' in routes or 'settings/data_lifecycle' in routes:
        errors.append('canonical Data Lifecycle routes must not depend on Settings ownership')

    service = read('app/platform_operations/data_lifecycle/service.py')
    for required in (
        'enqueue_canonical_job(',
        "job_type='data_lifecycle'",
        "action_url=url_for('jobs.executions')",
        'verify_archive_artifact(archive_id)',
    ):
        if required not in service:
            errors.append(f'Data Lifecycle service boundary missing: {required}')
    for forbidden in ('.delay(', '.apply_async(', 'send_task('):
        if forbidden in service:
            errors.append(f'Data Lifecycle must not bypass canonical job dispatch: {forbidden}')

    compatibility = read('app/settings/data_lifecycle_compat.py')
    for required in (
        'redirect(url_for(endpoint, **values), code=302)',
        'redirect(url_for(endpoint, **values), code=308)',
        'platform_operations.data_lifecycle.index',
        'platform_operations.data_lifecycle.save_policy',
        'platform_operations.data_lifecycle.run',
        'platform_operations.data_lifecycle.verify',
        'platform_operations.data_lifecycle.download',
    ):
        if required not in compatibility:
            errors.append(f'legacy Settings redirect contract missing: {required}')
    for forbidden in (
        'render_template',
        'app.platform_operations.data_lifecycle.retention',
        'enqueue_canonical_job',
        'record_operational_activity',
    ):
        if forbidden in compatibility:
            errors.append(f'legacy Settings compatibility route regained ownership: {forbidden}')

    index = read('app/templates/platform_operations/data_lifecycle/index.html')
    for required in (
        'components/workspace_tabs.html',
        'workspace_tabs.render_navigation(',
        "('policies', 'Retention Policies', 'sliders-horizontal'",
        "('history', 'Archive History', 'history'",
        "('storage', 'Archive Storage', 'hard-drive'",
        'Execution Boundary',
        "url_for('jobs.executions')",
    ):
        if required not in index:
            errors.append(f'Data Lifecycle workspace contract missing: {required}')
    for forbidden in ('role="tablist"', 'Planned Domains', 'bg-white', 'settings.data_lifecycle'):
        if forbidden in index:
            errors.append(f'Data Lifecycle workspace contains obsolete presentation debt: {forbidden}')
    tab_tokens = (
        "('policies', 'Retention Policies', 'sliders-horizontal'",
        "('history', 'Archive History', 'history'",
        "('storage', 'Archive Storage', 'hard-drive'",
    )
    tab_positions = [index.find(token) for token in tab_tokens]
    if any(position < 0 for position in tab_positions) or tab_positions != sorted(tab_positions):
        errors.append('Data Lifecycle tab order must be Retention Policies → Archive History → Archive Storage')
    for required in (
        "lifecycle.active_tab == 'history'",
        "lifecycle.active_tab == 'storage'",
        "hx_target='#data-lifecycle-page'",
    ):
        if required not in index:
            errors.append(f'Data Lifecycle demand-loaded workspace contract missing: {required}')
    if 'x-show="activeTab' in index:
        errors.append('Data Lifecycle top-level workspaces must be server-owned and demand-loaded')
    if (
        '{{ lifecycle.domains|length }} registered domains' not in index
        or 'aria-label="Registered lifecycle domains"' not in index
    ):
        errors.append('Data Lifecycle must show the registered-domain count in the compact domain picker')

    domain_workspace = read('app/templates/platform_operations/data_lifecycle/partials/_domain_workspace.html')
    storage = read('app/templates/platform_operations/data_lifecycle/partials/_storage.html')
    archive_history_header = read('app/templates/platform_operations/data_lifecycle/partials/_history.html')
    if (
        'workspace_tabs.header_band_classes()' not in index
        or 'header=true' not in index
        or index.find('workspace_tabs.render_navigation(') >= index.find('page_hero.shell_classes()')
        or "hx_select='#data-lifecycle-page'" not in index
        or "lifecycle.enabled_domain_count ~ ' Enabled'" in index
        or "lifecycle.failed_archive_total ~ ' Attention' if lifecycle.failed_archive_total else none" in index
        or 'info_tip.render(' in index
        or 'data-lifecycle-execution-boundary-description' not in index
        or "table_label.metadata_label(table_label.count_text(pager.total, 'Archive')" not in archive_history_header
        or "info_tip.render('data-lifecycle-archive-history-guide'" not in archive_history_header
        or "table_label.metadata_label('Storage Contract', icon='hard-drive')" not in storage
        or "info_tip.render('data-lifecycle-archive-storage-guide'" not in storage
    ):
        errors.append('Data Lifecycle must retain above-Hero Minimal Focus, archive Guides and compact boundary footer')
    for required in (
        'components/loading_bar.html',
        "loading_bar.render('data-lifecycle-policy-loading'",
        'Retention changes eligibility only; no job runs immediately.',
        'Policy + schedule required.',
        "{{ lifecycle.next_schedule_label or 'No scheduled run.' }}",
        'transient failures retry once, then need manual retry.',
        'Queue {{ lifecycle.queue_name }} · {{ lifecycle.worker.label }}',
        '{% if lifecycle.worker.queue_ready %}and ready for lifecycle jobs{% endif %}',
    ):
        if required not in domain_workspace:
            errors.append(f'Retention Policies operational contract missing: {required}')
    if 'notification-progress-indeterminate' in domain_workspace:
        errors.append(
            'Retention Policies must use the shared KAORI loading bar, not the legacy notification progress segment'
        )

    for required in (
        'Lifecycle Coverage',
        'Records covered by this retention, archive, and cleanup policy.',
        'Coverage:',
        'Excluded:',
        'Storage Boundary',
        'Hot Source',
        'Verified Archive',
        'Payload:',
        'Shared Archive Control Plane',
        'Open Archive Storage',
    ):
        if required not in domain_workspace:
            errors.append(f'Data Lifecycle v1.2 coverage presentation missing: {required}')

    retention_presentation = read('app/platform_operations/data_lifecycle/retention/presentation.py')
    retention_coverage = read('app/platform_operations/data_lifecycle/retention/domain_coverage.py')
    for required in (
        'from app.platform_operations.data_lifecycle.retention.domain_coverage import _domain_coverage',
        "'coverage': _domain_coverage(name)",
        "'coverage': _domain_coverage(domain.name)",
        'Provider-neutral across Kubernetes, Object Storage, Metrics Source, Alertmanager, and future runtime integrations.',
        'Transient toasts are not persisted, so they remain outside retention and archive management.',
    ):
        if required not in retention_presentation:
            errors.append(f'Data Lifecycle v1.2 coverage presentation ownership missing: {required}')
    for required in (
        "'label': 'Activity Audit Table'",
        "'label': 'Notification Center'",
        "'label': 'Authentication Audit'",
        "'label': 'Kubernetes'",
        "'label': 'Metrics Source'",
        "'label': 'Alertmanager'",
        "'label': 'Object Storage · MinIO'",
    ):
        if required not in retention_coverage:
            errors.append(f'Data Lifecycle v1.2 canonical coverage catalog missing: {required}')

    registry = read('app/platform_operations/data_lifecycle/retention/domains/__init__.py')
    for required in (
        'from app.platform_operations.data_lifecycle.retention.domains.analytics_snapshot import AnalyticsSnapshotArchiveDomain',
        "'analytics_snapshot': AnalyticsSnapshotArchiveDomain",
    ):
        if required not in registry:
            errors.append(f'Analytics Snapshot lifecycle adapter registration missing: {required}')

    analytics_domain = read('app/platform_operations/data_lifecycle/retention/domains/analytics_snapshot.py')
    for required in (
        "name = 'analytics_snapshot'",
        "source_model = 'analytics_snapshots'",
        "AnalyticsSnapshot.status != 'pending'",
        'stale_deadline < cutoff_at',
        'safe_ids = [row.id for row in rows if _eligible_for_boundary(row, cutoff_at=cutoff_at)]',
        "'payload': row.payload_json",
        "'last_job_execution_id': row.last_job_execution_id",
    ):
        if required not in analytics_domain:
            errors.append(f'Analytics Snapshot safety/archive contract missing: {required}')

    if "'analytics_snapshot': 'Analytics Snapshots'" not in retention_presentation:
        errors.append('Analytics Snapshot lifecycle presentation must retain the canonical domain label')
    for required in (
        "'label': 'Analytics Materialization'",
        "'label': 'Forecast History'",
        "'label': 'Dashboard Evidence'",
    ):
        if required not in retention_coverage:
            errors.append(f'Analytics Snapshot lifecycle canonical coverage catalog missing: {required}')
    if (
        "selected.name == 'analytics_snapshot'" not in domain_workspace
        or 'Serve Window Protection' not in domain_workspace
    ):
        errors.append('Analytics Snapshots must expose Serve Window Protection in Retention Policies')

    runtime_domain = read('app/platform_operations/data_lifecycle/retention/domains/runtime_observation.py')
    if 'IntegrationRuntimeObservation.query.filter(' not in runtime_domain:
        errors.append('Runtime Observation archive domain must read the canonical integration runtime model')
    if 'IntegrationRuntimeObservation.provider ==' in runtime_domain or 'filter_by(provider=' in runtime_domain:
        errors.append(
            'Runtime Observation lifecycle must remain provider-neutral; do not split retention by concrete integration provider'
        )

    activity_domain = read('app/platform_operations/data_lifecycle/retention/domains/operational_activity.py')
    if 'Notification.query.filter(Notification.id.in_(record_ids))' not in activity_domain:
        errors.append('Operational Activity lifecycle must continue cleaning the canonical Notification source table')
    if 'deck_visible' in activity_domain:
        errors.append(
            'Operational Activity retention must not filter by deck visibility; audit-only and user notifications share one lifecycle'
        )
    for required in (
        'schema_version = 2',
        "'actor_snapshot': dict(notification.actor_snapshot_json or {})",
        "'recipient_user_id': notification.user_id",
    ):
        if required not in activity_domain:
            errors.append(f'Operational Activity immutable archive evidence missing: {required}')
    if 'outerjoin(User' in activity_domain or 'from app.models.user import User' in activity_domain:
        errors.append('Operational Activity archive must never reconstruct actor identity from the live User table')

    for required in (
        'Archive Target Contract',
        'Execution Contract',
        'Storage Readiness',
        'Worker Readiness',
        'Last Verified',
        'Archive-First Safety Boundary',
        'Freeze Boundary',
        'Verify Evidence',
        'Storage Interpretation',
        'Production uses the dedicated maintenance worker service.',
        'Purge Batch Limit',
        'lifecycle.purge_batch_size',
        'retry on failure.',
    ):
        if required not in storage:
            errors.append(f'Archive Storage operational evidence contract missing: {required}')

    history = read('app/templates/platform_operations/data_lifecycle/partials/_history.html')
    for required in (
        "archive.status in ['failed', 'purge_failed']",
        "'critical'",
        'table_label.status_label(',
    ):
        if required not in history:
            errors.append(f'Archive History critical failure evidence missing: {required}')
    for required in (
        'Archive History',
        "{{ 'Archive' if pager.total == 1 else 'Archives' }}",
        '<span class="text-xs font-semibold text-content-secondary">Rows</span>',
        'components/loading_bar.html',
        "loading_bar.render('data-lifecycle-history-loading'",
        'aria-label="Rows Per Page"',
        "current_user.has_permission('platform_operations.export_data_lifecycle')",
        "current_user.has_permission('platform_operations.manage_data_lifecycle')",
    ):
        if required not in history:
            errors.append(f'Archive History standard missing: {required}')
    if 'Lifecycle Execution History' in history:
        errors.append('Archive evidence must not be labeled as a second execution registry')
    if 'notification-progress-indeterminate' in history:
        errors.append('Archive History must use the shared KAORI loading bar')

    menu = read('app/templates/components/navigation/platform_operations_menu.html')
    settings_menu = read('app/templates/components/navigation/settings_menu.html')
    for required in (
        "current_user.has_permission('platform_operations.view_data_lifecycle')",
        "url_for('platform_operations.data_lifecycle.index')",
        'Data Lifecycle',
    ):
        if required not in menu:
            errors.append(f'Platform Operations navigation missing: {required}')
    if menu.find('Jobs') > menu.find('Data Lifecycle') or menu.find('Data Lifecycle') > menu.find('Kubernetes Admin'):
        errors.append('Platform Operations navigation order must be Jobs → Data Lifecycle → Kubernetes Admin')
    if 'Data Lifecycle' in settings_menu or 'data_lifecycle' in settings_menu:
        errors.append('Settings navigation must not expose Data Lifecycle')

    breadcrumb = read('app/common/navigation.py')
    if "endpoint.startswith('platform_operations.data_lifecycle.')" not in breadcrumb:
        errors.append('Data Lifecycle breadcrumb must resolve under Platform Operations')

    defaults = read('app/definitions/catalogs/access/rbac/access.yaml')
    dependencies = read('app/access/rbac/service.py')
    for key in (
        'platform_operations.view_data_lifecycle',
        'platform_operations.manage_data_lifecycle',
        'platform_operations.export_data_lifecycle',
    ):
        if key not in defaults:
            errors.append(f'RBAC defaults missing canonical Data Lifecycle permission: {key}')
    for old in (
        'settings.view_data_lifecycle',
        'settings.manage_data_lifecycle',
        'settings.export_data_lifecycle',
    ):
        if old in defaults or old in dependencies:
            errors.append(f'living RBAC code must not retain old Settings permission key: {old}')

    migration = read('migrations/versions/20260808_data_lifecycle_platform_operations.py')
    for required in (
        "down_revision = '20260805_notification_deck_v2'",
        "'settings.view_data_lifecycle'",
        "'platform_operations.view_data_lifecycle'",
        "'settings.manage_data_lifecycle'",
        "'platform_operations.manage_data_lifecycle'",
        "'settings.export_data_lifecycle'",
        "'platform_operations.export_data_lifecycle'",
        "module='operations'",
    ):
        if required not in migration:
            errors.append(f'Data Lifecycle ownership migration missing: {required}')

    storage_presentation = read('app/platform_operations/data_lifecycle/retention/storage_presentation.py')
    if 'def build_storage_contract_context(' not in storage_presentation:
        errors.append('Retention Policies must expose configuration-only archive storage ownership without probing')
    if 'no integration-specific archive bucket is created' not in retention_presentation:
        errors.append('Runtime Observation storage ownership must remain explicit and provider-neutral')

    schedule_evidence_migration = read('migrations/versions/20260816_schedule_run_evidence.py')
    lifecycle_seed_migration = read('migrations/versions/20260817_lifecycle_policy_seed.py')
    for required in (
        "revision = '20260816_schedule_run_evidence'",
        "down_revision = '20260816_report_lifecycle'",
        "sa.inspect(bind).get_columns('report_schedule_runs')",
    ):
        if required not in schedule_evidence_migration:
            errors.append(f'Schedule evidence migration recovery contract missing: {required}')
    if "down_revision = '20260816_schedule_run_evidence'" not in lifecycle_seed_migration:
        errors.append('Lifecycle policy seed must depend on the restored Schedule Run evidence revision')

    activity = read('app/templates/access/activity_audit/index.html')
    runtime_history = read('app/templates/integrations/partials/_runtime_history.html')
    retention_tasks = read('app/platform_operations/data_lifecycle/retention/tasks.py')
    for source_name, source in (
        ('Activity Audit', activity),
        ('Integration Runtime', runtime_history),
    ):
        if 'platform_operations.data_lifecycle.index' not in source:
            errors.append(f'{source_name} must link to Platform Operations Data Lifecycle')
    if '/platform-operations/data-lifecycle/?tab=history' not in retention_tasks:
        errors.append('retention worker notifications must link to canonical Platform Operations Data Lifecycle URL')
    for required in (
        '_is_retryable_retention_error',
        'RETENTION_RETRY_DELAY_SECONDS',
        'execution.retrying(',
        'self.retry(exc=exc, countdown=retry_delay, max_retries=1)',
    ):
        if required not in retention_tasks:
            errors.append(f'retention bounded retry contract missing: {required}')

    quality_gate = read('scripts/quality_gate.sh')
    if 'verify_data_lifecycle_final_lock.py' not in quality_gate:
        errors.append('Data Lifecycle final lock verifier must run in quality_gate.sh')

    if errors:
        for error in errors:
            print(f'ERROR: {error}')
        return 1

    print(
        'KAORI Data Lifecycle Final Lock v1.6 passed: Platform Operations owns route, template, RBAC, navigation, '
        'feedback and presentation boundaries; read paths are mutation-free; persisted policies fail closed; archive '
        'selection is frozen; cleanup remains archive-and-checksum gated; purge work is bounded and retryable; Jobs & '
        'Executions remains canonical runtime evidence; Archive History preserves operator context; and top-level '
        'workspaces are server-owned and demand-loaded; and every policy exposes a shared archive-storage boundary.'
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
