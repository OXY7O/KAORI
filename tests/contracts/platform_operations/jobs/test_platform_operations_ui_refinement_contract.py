from pathlib import Path

from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[4]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_secret_reveal_operational_states_use_shared_semantic_labels() -> None:
    posture = _read('app/templates/platform_operations/kubernetes/_secret_reveal_workspace.html')
    cluster = _read('app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html')
    table = _read('app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_table_content.html')

    assert "status_indicator_label('Global Gate Enabled' if global_reveal_enabled" in posture
    assert "else 'Global Gate Disabled'" in posture
    assert "status_indicator_label('Prerequisites Configured' if selected_cluster_ready" in cluster
    assert "else 'Review Required'" in cluster
    assert "status_indicator_label('Configured' if selected_cluster_readiness.credential_configured" in cluster
    assert "else 'Missing'" in cluster
    assert cluster.count("status_indicator_label('Verified'") == 2
    assert 'policy_icon' not in table
    assert 'table_label.status_label' in table


def test_namespace_policy_uses_title_case_and_inventory_pagination_contract() -> None:
    section = _read('app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_section.html')
    table = _read('app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_table_content.html')

    assert 'Search Namespace' in section
    assert 'Reveal Policy' in section
    header = section.split('{% set namespace_policy_title_extra %}', 1)[1].split('{% endset %}', 1)[0]
    assert "table_label.metadata_label(table_label.count_text(namespace_summary.total, 'Namespace')" in header
    assert header.count('table_label.metadata_label(') == 1
    assert 'namespace_summary.enabled' not in header
    assert "table_label.status_label(namespace_summary.missing ~ ' Missing', 'warning')" in header
    assert "table_label.status_label(namespace_summary.unknown ~ ' Unknown', 'unknown')" in header
    assert "info_tip.render('kubernetes-secret-reveal-namespace-policies-guide'" in header

    summary = _read('app/templates/platform_operations/kubernetes/_secret_reveal_workspace.html')
    cluster = _read('app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html')
    assert 'id="secret-reveal-enabled-namespace-count"' in summary
    assert '{{ total_enabled_namespaces }}' in summary
    assert 'id="secret-reveal-enabled-namespace-count" hx-swap-oob="innerHTML"' in cluster
    assert '{{ total_enabled_namespaces }}' in cluster
    assert 'pagination_ui.footer_classes()' in table
    assert "pagination_ui.resource_name('Namespaces'" in table
    assert 'No Namespace Matches the Current Filters' in table
    assert "'namespace' if namespace_pagination.total_items" not in table


def test_namespace_policy_filter_uses_archive_history_table_primitives() -> None:
    section = _read('app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_section.html')

    assert 'class="{{ table_ui.filter_bar_classes() }}"' in section
    assert section.count('class="{{ table_ui.filter_label_classes() }}"') >= 2
    assert 'class="{{ table_ui.filter_input_classes() }} pl-10"' in section
    assert 'class="{{ table_ui.filter_select_classes() }}"' in section
    assert 'h-11 w-full rounded-lg' not in section


def test_jobs_reuse_shared_metadata_status_and_pagination_components() -> None:
    activity = _read('app/templates/platform_operations/jobs/configuration/_execution_activity.html')
    registry = _read('app/templates/platform_operations/jobs/executions/partials/_registry.html')
    empty_state = _read('app/templates/platform_operations/jobs/configuration/_job_workspace.html')

    assert "table_label.metadata_label(definition.queue_name, icon='network')" in activity
    assert "status_indicator_label('Ready for Execution', 'normal')" in activity
    assert 'table_registry.footer' in registry
    assert "resource_label='Executions'" in registry
    assert 'Select a Registered Job' in empty_state


def test_changed_platform_operations_templates_parse() -> None:
    environment = Environment()
    for relative in (
        'app/templates/platform_operations/kubernetes/_secret_reveal_workspace.html',
        'app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html',
        'app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_section.html',
        'app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_table_content.html',
        'app/templates/platform_operations/jobs/configuration/_execution_activity.html',
        'app/templates/platform_operations/jobs/configuration/_job_workspace.html',
        'app/templates/platform_operations/jobs/executions/partials/_registry.html',
    ):
        environment.parse(_read(relative))
