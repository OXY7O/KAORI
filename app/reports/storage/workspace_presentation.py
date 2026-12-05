"""Pure Report Storage workspace presentation."""

from __future__ import annotations

from typing import Any


STORAGE_WORKSPACES = {
    'overview',
    'integrity',
    'retention',
}


def normalize_storage_workspace(value: str | None) -> str:
    normalized = str(value or 'overview').strip().lower()
    return normalized if normalized in STORAGE_WORKSPACES else 'overview'


def build_storage_operations_posture(
    *,
    backend_name: str,
    backend_status: dict[str, Any],
    artifact_summary: dict[str, Any],
    readiness_monitor: dict[str, Any],
) -> dict[str, Any]:
    read_available = bool(backend_status.get('read_available', False))
    write_available = bool(backend_status.get('write_available', False))
    reachable = bool(backend_status.get('reachable', False))
    verification_required = bool(backend_status.get('write_verification_required', False))

    if write_available:
        status_label = 'Storage Ready'
        status_tone = 'normal'
        title = 'Artifact Storage Ready'
        description = (
            'The active backend is ready for report generation, downloads, scheduled execution, '
            'and retained artifact verification.'
        )
        tip_title = 'Use Strong Verification for Recovery Events'
        tip_text = (
            'Automatic readiness is intentionally lightweight. Run Verify Storage after a write failure, '
            'endpoint or credential change, or recovery from a storage outage.'
        )
    elif read_available and verification_required:
        status_label = 'Verification Required'
        status_tone = 'warning'
        title = 'Write Verification Required'
        description = (
            'Existing artifacts remain readable, but new artifact writes stay paused until '
            'strong storage verification succeeds.'
        )
        tip_title = 'Complete Strong Verification Before Resuming Writes'
        tip_text = (
            'Connectivity has recovered, but write readiness is still guarded. Use Verify Storage to '
            'confirm the write, existence, and cleanup path before retrying generation.'
        )
    elif backend_status.get('state') == 'misconfigured':
        status_label = 'Needs Review'
        status_tone = 'warning'
        title = 'Artifact Storage Configuration Needs Review'
        description = str(backend_status.get('description') or 'Storage access is not qualified.')
        tip_title = 'Review Storage Authority'
        tip_text = 'Restore qualified configuration and complete Verify Storage before resuming writes.'
    elif backend_status.get('state') == 'unsupported':
        status_label = 'Needs Review'
        status_tone = 'warning'
        title = 'Unsupported Artifact Storage Backend'
        description = 'The configured artifact backend is unsupported. All new artifact writes remain paused.'
        tip_title = 'Correct Storage Configuration'
        tip_text = 'Use the supported local or s3 backend and verify readiness before generating artifacts.'
    elif reachable:
        status_label = 'Needs Review'
        status_tone = 'warning'
        title = 'Artifact Writes Paused'
        description = 'The active backend is reachable, but the report artifact write path is not ready.'
        tip_title = 'Review the Write Path'
        tip_text = (
            'Check bucket or directory permissions, object prefix, and backend configuration. After the '
            'write path is corrected, run Verify Storage before resuming report generation.'
        )
    else:
        status_label = 'Disconnected'
        status_tone = 'warning'
        title = 'Artifact Execution Paused'
        description = (
            'Storage-dependent generation, downloads, verification, and scheduled artifact execution '
            'remain paused until backend connectivity is restored.'
        )
        tip_title = 'Restore Connectivity First'
        tip_text = (
            'Check the endpoint or filesystem path, credentials, bucket access, and network reachability. '
            'After recovery, run Verify Storage before allowing new artifact writes.'
        )

    return {
        'status_label': status_label,
        'status_tone': status_tone,
        'title': title,
        'description': description,
        'backend_label': str(backend_status.get('label') or backend_name.upper()),
        'read_label': 'Available' if read_available else 'Paused',
        'read_tone': 'normal' if read_available else 'warning',
        'write_label': 'Ready' if write_available else 'Paused',
        'write_tone': 'normal' if write_available else 'warning',
        'verification_label': 'Required' if verification_required else 'Not Required',
        'verification_tone': 'warning' if verification_required else 'normal',
        'monitor_label': 'Automatic' if readiness_monitor.get('enabled') else 'Manual',
        'monitor_tone': 'normal' if readiness_monitor.get('enabled') else 'unknown',
        'ready_reports': int(artifact_summary.get('ready_reports', 0) or 0),
        'checked_label': str(readiness_monitor.get('checked_label') or 'Not Checked'),
        'source_label': str(readiness_monitor.get('source_label') or 'Unknown'),
        'tip_title': tip_title,
        'tip_text': tip_text,
    }


def build_storage_integrity_presentation(result: dict[str, Any]) -> dict[str, Any]:
    presented = dict(result or {})
    samples: list[dict[str, Any]] = []
    for item in list(presented.get('missing_samples') or []):
        samples.append(
            {
                'report_id': item.get('report_id'),
                'name': item.get('name') or 'Generated Report',
                'backend': item.get('backend') or 'Unknown',
                'reference': item.get('file_path') or 'Not Available',
                'issue': 'Artifact reference is missing from the configured backend.',
                'tone': 'critical',
                'status': 'Missing',
            }
        )
    for item in list(presented.get('error_samples') or []):
        samples.append(
            {
                'report_id': item.get('report_id'),
                'name': item.get('name') or 'Generated Report',
                'backend': item.get('backend') or 'Unknown',
                'reference': item.get('file_path') or 'Not Available',
                'issue': item.get('error') or 'Storage verification returned an error.',
                'tone': 'warning',
                'status': 'Error',
            }
        )
    presented['review_samples'] = samples
    checked = int(presented.get('checked_count') or 0)
    available = int(presented.get('available_count') or 0)
    missing = int(presented.get('missing_count') or 0)
    errors = int(presented.get('error_count') or 0)
    total = int(presented.get('total_reference_count') or 0)
    limited = total > checked
    if errors:
        status, tone = 'Errors Detected', 'critical'
    elif missing:
        status, tone = 'Missing Artifacts', 'critical'
    elif limited:
        status, tone = 'Partial Coverage', 'warning'
    elif checked == 0:
        status, tone = 'No References', 'unknown'
    else:
        status, tone = 'Verified Sample', 'normal'
    presented.update(
        {
            'checked': checked,
            'available': available,
            'missing': missing,
            'errors': errors,
            'status': status,
            'tone': tone,
            'total_reference_count': total,
            'is_limited': limited,
            'coverage_label': f'{checked} of {total} retained references checked',
        }
    )
    return presented
