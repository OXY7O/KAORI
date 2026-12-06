from __future__ import annotations

from datetime import datetime

from app.reports.catalog import REPORT_TYPE_SPECS

REPORT_TYPE_LABELS = {spec.value: spec.label for spec in REPORT_TYPE_SPECS}


def _format_report_domain(
    report_domain: str | None,
) -> str:
    labels = {
        'kubernetes': 'KAORI Kubernetes Reports',
        'server': 'KAORI Server Reports',
        'hci': 'KAORI HCI Reports',
    }
    normalized = str(report_domain or 'kubernetes').strip().lower()
    return labels.get(normalized, normalized.replace('_', ' ').title())


def _format_source_badge(
    report_domain: str | None,
    source_kind: str | None,
) -> str:
    normalized_domain = str(report_domain or 'kubernetes').strip().lower()
    if normalized_domain == 'server':
        return 'Server'
    if normalized_domain == 'hci':
        return 'HCI'

    if (source_kind or 'kubernetes') == 'kubernetes':
        return 'Kubernetes'

    return _format_source_kind(source_kind)


def _format_source_kind(
    source_kind: str | None,
) -> str:
    labels = {
        'kubernetes': 'Kubernetes',
        'server': 'Server',
        'vm': 'VM',
        'hci': 'HCI',
    }

    return labels.get(
        source_kind or 'kubernetes',
        (source_kind or 'kubernetes')
        .replace(
            '_',
            ' ',
        )
        .title(),
    )


def _format_period(
    value: str,
) -> str:
    labels = {
        'snapshot': 'Current Inventory Snapshot',
        '24h': 'Last 24 Hours',
        '7d': 'Last 7 Days',
        '30d': 'Last 30 Days',
        '90d': 'Last 90 Days',
        'month': 'This Month',
    }

    return labels.get(
        value,
        value,
    )


def _format_datetime(
    value: datetime | None,
) -> str:
    if value is None:
        return '-'

    return value.strftime(
        '%d %b %Y %H:%M',
    )


def _safe_int(
    value: str,
    default: int,
) -> int:
    try:
        return int(
            value,
        )
    except ValueError:
        return default


def _format_sections(
    sections: list[str],
) -> list[dict[str, str]]:
    section_label_map = {option['value']: option['label'] for option in _get_known_section_options()}

    return [
        {
            'value': section,
            'label': section_label_map.get(
                section,
                section.replace(
                    '_',
                    ' ',
                ).title(),
            ),
        }
        for section in sections
    ]


def _get_known_section_options() -> list[dict[str, str]]:
    return [
        {
            'value': 'executive_summary',
            'label': 'Executive Summary',
        },
        {
            'value': 'analytics_summary',
            'label': 'Analytics Summary',
        },
        {
            'value': 'resource_snapshot',
            'label': 'Resource Snapshot',
        },
        {
            'value': 'cpu_utilization',
            'label': 'CPU Utilization',
        },
        {
            'value': 'memory_utilization',
            'label': 'Memory Utilization',
        },
        {
            'value': 'storage_utilization',
            'label': 'Storage Utilization',
        },
        {
            'value': 'pod_utilization',
            'label': 'Pod Utilization',
        },
        {
            'value': 'node_resource_detail',
            'label': 'Node Resource Detail',
        },
        {
            'value': 'worker_capacity_summary',
            'label': 'Worker Capacity Summary',
        },
        {
            'value': 'resource_allocation_headroom',
            'label': 'Resource Allocation & Headroom',
        },
        {
            'value': 'capacity_pressure_risk',
            'label': 'Capacity & Pressure Risk',
        },
        {
            'value': 'storage_capacity',
            'label': 'Storage Capacity',
        },
        {
            'value': 'filesystem_summary',
            'label': 'Filesystem Summary',
        },
        {
            'value': 'persistent_volume_summary',
            'label': 'Persistent Volume Summary',
        },
        {
            'value': 'persistent_volume_claims',
            'label': 'Persistent Volume Claims',
        },
        {
            'value': 'tenant_quota',
            'label': 'Tenant Quota',
        },
        {
            'value': 'tenant_quota_summary',
            'label': 'Tenant Quota Summary',
        },
        {
            'value': 'workload_resource_mapping',
            'label': 'Workload Resource Mapping',
        },
        {
            'value': 'request_limit_coverage',
            'label': 'Request & Limit Coverage',
        },
        {
            'value': 'namespace_breakdown',
            'label': 'Namespace Breakdown',
        },
        {
            'value': 'forecast_summary',
            'label': 'Forecast Summary',
        },
        {
            'value': 'cpu_forecast',
            'label': 'CPU Forecast',
        },
        {
            'value': 'memory_forecast',
            'label': 'Memory Forecast',
        },
        {
            'value': 'storage_forecast',
            'label': 'Storage Forecast',
        },
        {
            'value': 'pod_forecast',
            'label': 'Pod Forecast',
        },
        {
            'value': 'capacity_projection',
            'label': 'Capacity Projection',
        },
        {
            'value': 'top_namespace_consumers',
            'label': 'Top Namespace Consumers',
        },
        {
            'value': 'top_workload_consumers',
            'label': 'Top Workload Consumers',
        },
        {
            'value': 'top_pod_consumers',
            'label': 'Top Pod Consumers',
        },
        {
            'value': 'resource_hotspots',
            'label': 'Resource Hotspots',
        },
        {
            'value': 'active_alerts',
            'label': 'Active Alerts',
        },
        {
            'value': 'alert_severity_summary',
            'label': 'Alert Severity Summary',
        },
        {
            'value': 'anomaly_context',
            'label': 'Anomaly Context',
        },
        {
            'value': 'affected_resources',
            'label': 'Affected Resources',
        },
        {
            'value': 'storage_risk',
            'label': 'Storage Risk',
        },
        {
            'value': 'risk_overview',
            'label': 'Risk Overview',
        },
        {
            'value': 'operational_recommendations',
            'label': 'Operational Recommendations',
        },
    ]


def _get_report_visual_icon(value: str) -> str:
    """Return a stable Lucide icon for Generated Reports presentation."""

    normalized = (value or '').strip().lower()

    if 'inventory' in normalized:
        return 'boxes'
    if 'alert' in normalized or 'anomal' in normalized:
        return 'siren'
    if 'forecast' in normalized:
        return 'trending-up'
    if 'capacity' in normalized:
        return 'gauge'
    if 'storage' in normalized:
        return 'hard-drive'
    if 'workload' in normalized:
        return 'layers-3'
    if 'consumer' in normalized:
        return 'bar-chart-3'
    if 'utilization' in normalized:
        return 'activity'
    if 'tls' in normalized or 'certificate' in normalized or 'governance' in normalized:
        return 'shield-check'
    if 'analytics' in normalized or 'overview' in normalized:
        return 'chart-no-axes-combined'

    return 'file-text'


def format_report_type(
    value: str,
) -> str:
    return REPORT_TYPE_LABELS.get(
        value,
        value.replace(
            '_',
            ' ',
        ).title(),
    )


def _format_file_size(
    value: int | None,
) -> str:
    if value is None:
        return 'Not Available'

    if value < 1024:
        return f'{value} B'

    if value < 1024 * 1024:
        return f'{value / 1024:.2f} KB'

    return f'{value / (1024 * 1024):.2f} MB'


def _parse_storage_location(
    file_path: str | None,
) -> dict[str, str]:
    if not file_path:
        return {
            'backend': 'none',
            'backend_label': 'Not generated',
            'object_key': '',
            'display': 'Not generated yet',
        }

    value = str(
        file_path,
    ).strip()

    if ':' not in value:
        return {
            'backend': 'invalid',
            'backend_label': 'Invalid Storage URI',
            'object_key': value,
            'display': value,
        }

    backend, object_key = value.split(
        ':',
        1,
    )
    backend = backend.lower().strip()
    object_key = object_key.strip().lstrip('/')

    backend_labels = {
        'local': 'Local Filesystem',
        's3': 'S3-compatible Storage',
    }

    return {
        'backend': backend or 'invalid',
        'backend_label': backend_labels.get(
            backend,
            backend.replace(
                '-',
                ' ',
            ).title()
            if backend
            else 'Invalid Storage URI',
        ),
        'object_key': object_key or value,
        'display': value,
    }


def _format_storage_backend_label(
    backend_name: str,
) -> str:
    normalized_backend = str(backend_name or '').lower().strip()

    if normalized_backend == 's3':
        return 'S3-Compatible Storage'

    if normalized_backend == 'local':
        return 'Local Storage'

    return 'Report Storage'
