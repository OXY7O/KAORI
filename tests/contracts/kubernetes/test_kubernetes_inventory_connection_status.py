from pathlib import Path

import pytest
from jinja2 import DictLoader, Environment, StrictUndefined

TEMPLATE = Path('app/templates/kubernetes/inventory/overview/partials/_cluster_detail_content.html')
DETAIL_MACROS = """
{% macro expanded_workspace_outer_classes() %}{% endmacro %}
{% macro expanded_workspace_shell_classes() %}{% endmacro %}
{% macro workspace_header(description, icon, context_items, compact) %}{{ caller() }}{% endmacro %}
{% macro header_identity_row() %}{{ caller() }}{% endmacro %}
{% macro inventory_title(name, compact) %}{{ name }}{% endmacro %}
{% macro inspector_summary_strip(items) %}{% endmacro %}
{% macro resource_sheet() %}{{ caller() }}{% endmacro %}
{% macro inventory_section(title, icon, label='', kind='', tone='', description='') %}
[section|{{ title }}|{{ label }}|{{ tone }}]{{ caller() }}
{% endmacro %}
{% macro inventory_row(label, value, nowrap=false, class_name='') %}{{ value }}{% endmacro %}
{% macro inventory_status_row(title, label, tone, class_name='') %}
[row|{{ title }}|{{ label }}|{{ tone }}]
{% endmacro %}
{% macro inventory_note(text, icon) %}{% endmacro %}
"""


@pytest.mark.parametrize(
    ('status', 'label', 'tone'),
    [
        ('connected', 'Connected', 'normal'),
        ('failed', 'Disconnected', 'critical'),
        (None, 'Not Observed', 'unknown'),
        ('pending', 'Not Observed', 'unknown'),
    ],
)
def test_cluster_detail_uses_projected_connection_status(status, label, tone):
    environment = Environment(
        loader=DictLoader(
            {
                'cluster_detail': TEMPLATE.read_text(encoding='utf-8'),
                'components/details/_detail_content.html': DETAIL_MACROS,
                'components/operational_callout.html': (
                    '{% macro render(title, text, icon, tone, extra_classes, variant="") %}{% endmacro %}'
                ),
                'components/table_label.html': (
                    '{% macro status_indicator_label(label, tone, size) %}[badge|{{ label }}|{{ tone }}]{% endmacro %}'
                ),
            }
        ),
        autoescape=True,
        undefined=StrictUndefined,
    )
    environment.filters['environment_name'] = lambda value, empty: value or empty
    environment.filters['user_datetime'] = str
    rendered = environment.get_template('cluster_detail').render(
        cluster={
            'name': 'Example',
            'environment': None,
            'kubernetes_version': '-',
            'status': status,
            'connection_label': label,
            'connection_tone': tone,
            'total_objects': 0,
            'populated_asset_types': 0,
            'dominant_asset': {'label': 'No Assets', 'count': 0},
            'sync_status_label': 'Not Collected',
            'sync_status_tone': 'unknown',
            'synced_at': None,
            'freshness_window_hours': 24,
            'snapshot_source': 'Committed Snapshot',
            'counts': dict.fromkeys(
                (
                    'nodes',
                    'namespaces',
                    'workloads',
                    'pods',
                    'services',
                    'ingresses',
                    'storage',
                    'configuration',
                ),
                0,
            ),
            'signals': [],
            'guidance': {
                'title': '',
                'description': '',
                'icon': 'server',
                'tone': 'info',
            },
        }
    )

    assert f'[badge|{label}|{tone}]' in rendered
    assert f'[section|Cluster Identity|{label}|{tone}]' in rendered
    assert f'[row|Connection State|{label}|{tone}]' in rendered
