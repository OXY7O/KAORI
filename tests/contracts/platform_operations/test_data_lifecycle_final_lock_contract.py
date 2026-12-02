from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_data_lifecycle_is_owned_by_platform_operations_end_to_end() -> None:
    assert (ROOT / 'app/platform_operations/data_lifecycle/routes.py').exists()
    assert (ROOT / 'app/platform_operations/data_lifecycle/service.py').exists()
    assert (ROOT / 'app/platform_operations/data_lifecycle/presentation.py').exists()
    assert (ROOT / 'app/templates/platform_operations/data_lifecycle/index.html').exists()
    assert not (ROOT / 'app/templates/settings/data_lifecycle').exists()
    assert not (ROOT / 'app/settings/data_lifecycle').exists()
    assert (ROOT / 'app/settings/data_lifecycle_compat.py').exists()

    platform_init = read('app/platform_operations/__init__.py')
    assert "bp.register_blueprint(data_lifecycle_bp, url_prefix='/data-lifecycle')" in platform_init

    routes = read('app/platform_operations/data_lifecycle/routes.py')
    assert "@permission_required('platform_operations.view_data_lifecycle')" in routes
    assert "@permission_required('platform_operations.manage_data_lifecycle')" in routes
    assert "@permission_required('platform_operations.export_data_lifecycle')" in routes
    assert 'settings.data_lifecycle' not in routes


def test_settings_data_lifecycle_is_redirect_only_compatibility() -> None:
    compatibility = read('app/settings/data_lifecycle_compat.py')
    assert 'code=302' in compatibility
    assert 'code=308' in compatibility
    assert 'platform_operations.data_lifecycle.index' in compatibility
    assert 'platform_operations.data_lifecycle.save_policy' in compatibility
    assert 'render_template' not in compatibility
    assert 'app.platform_operations.data_lifecycle.retention' not in compatibility
    assert 'enqueue_canonical_job' not in compatibility


def test_data_lifecycle_uses_shared_workspace_and_archive_history_contract() -> None:
    index = read('app/templates/platform_operations/data_lifecycle/index.html')
    history = read('app/templates/platform_operations/data_lifecycle/partials/_history.html')

    assert 'components/workspace_tabs.html' in index
    assert 'workspace_tabs.render_navigation(' in index
    assert 'role="tablist"' not in index
    assert 'Planned Domains' not in index
    assert 'bg-white' not in index
    assert 'Execution Boundary' in index
    assert "url_for('jobs.executions')" in index

    assert 'Archive History' in history
    assert 'Lifecycle Execution History' not in history
    assert "{{ 'Archive' if pager.total == 1 else 'Archives' }}" in history
    assert '>Rows</span>' in history
    assert 'aria-label="Rows Per Page"' in history


def test_data_lifecycle_navigation_and_breadcrumb_are_platform_owned() -> None:
    catalog = read('app/common/workspace_navigation_catalog.py')
    settings_menu = read('app/templates/components/navigation/settings_menu.html')
    breadcrumb = read('app/common/navigation.py')

    operations_start = catalog.index("key='operations_center'")
    integrations_start = catalog.index("key='integrations'")
    operations = catalog[operations_start:integrations_start]
    assert "'jobs', 'Jobs'" in operations
    assert "'data_lifecycle'" in operations
    assert "'kubernetes_admin'" in operations
    assert (
        operations.index("'jobs', 'Jobs'")
        < operations.index("'data_lifecycle'")
        < operations.index("'kubernetes_admin'")
    )
    assert "'platform_operations.data_lifecycle.index'" in operations
    assert "'platform_operations.view_data_lifecycle'" in operations
    assert 'Data Lifecycle' not in settings_menu
    assert "endpoint.startswith('platform_operations.data_lifecycle.')" in breadcrumb


def test_data_lifecycle_rbac_cutover_preserves_permission_rows_in_place() -> None:
    defaults = read('app/definitions/catalogs/access/rbac/access.yaml')
    migration = read('migrations/versions/20260808_data_lifecycle_platform_operations.py')

    for key in (
        'platform_operations.view_data_lifecycle',
        'platform_operations.manage_data_lifecycle',
        'platform_operations.export_data_lifecycle',
    ):
        assert key in defaults

    for old, new in (
        ('settings.view_data_lifecycle', 'platform_operations.view_data_lifecycle'),
        ('settings.manage_data_lifecycle', 'platform_operations.manage_data_lifecycle'),
        ('settings.export_data_lifecycle', 'platform_operations.export_data_lifecycle'),
    ):
        assert old in migration
        assert new in migration
        assert old not in defaults

    assert "module='operations'" in migration


def test_data_lifecycle_keeps_retention_engine_and_jobs_boundaries() -> None:
    service = read('app/platform_operations/data_lifecycle/service.py')
    retention_readme = read('app/platform_operations/data_lifecycle/retention/README.md')

    assert 'enqueue_canonical_job(' in service
    assert "job_type='data_lifecycle'" in service
    assert '.delay(' not in service
    assert '.apply_async(' not in service
    assert "action_url=url_for('jobs.executions')" in service
    assert 'Platform Operations → Data Lifecycle' in retention_readme
    assert 'archive-first' in retention_readme.lower()


def test_data_lifecycle_final_lock_is_release_gated() -> None:
    assert (ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1.md').exists()
    assert (ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_1.md').exists()
    assert (ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_2.md').exists()
    assert (ROOT / 'docs/design/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_LOCK_V1_3.md').exists()
    assert (
        ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_AUDIT_2026_08_08.md'
    ).exists()
    assert (
        ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_V1_1_AUDIT_2026_08_08.md'
    ).exists()
    assert (
        ROOT / 'docs/design/audits/KAORI_PLATFORM_OPERATIONS_DATA_LIFECYCLE_FINAL_LOCK_V1_2_AUDIT_2026_08_08.md'
    ).exists()
    assert 'verify_data_lifecycle_final_lock.py' in read('scripts/quality_gate.sh')



def test_lifecycle_minimal_focus_and_archive_title_guides_use_existing_authority() -> None:
    from jinja2 import Environment

    index = (ROOT / 'app/templates/platform_operations/data_lifecycle/index.html').read_text(encoding='utf-8')
    history = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_history.html').read_text(
        encoding='utf-8'
    )
    storage = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage.html').read_text(
        encoding='utf-8'
    )
    for template in (index, history, storage):
        Environment().parse(template)
    tabs = index.split('{% set lifecycle_tabs =', 1)[1].split('%}', 1)[0]
    assert 'header=true' in index
    assert 'workspace_tabs.header_band_classes()' in index
    assert index.index('workspace_tabs.render_navigation(') < index.index('page_hero.shell_classes()')
    assert "hx_target='#data-lifecycle-page'" in index
    assert "hx_select='#data-lifecycle-page'" in index
    assert "lifecycle.enabled_domain_count ~ ' Enabled'" not in tabs
    assert "lifecycle.failed_archive_total ~ ' Attention' if lifecycle.failed_archive_total else none" not in tabs
    assert "tab='storage'))" in tabs
    assert 'lifecycle.storage' not in tabs
    assert 'history_pagination' not in tabs
    assert "table_label.metadata_label(table_label.count_text(pager.total, 'Archive'), icon='list-filter')" in history
    assert "table_label.metadata_label('Storage Contract', icon='hard-drive')" in storage
    for name, template in (('history', history), ('storage', storage)):
        assert template.count(f"info_tip.render('data-lifecycle-archive-{name}-guide'") == 1
        assert "variant='guide'" in template
        assert "placement='right'" in template
    assert "table_label.status_label(lifecycle.storage.status_label, storage_tone, 'database')" in storage
    assert 'info_tip.render(' not in index
