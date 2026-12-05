from __future__ import annotations

import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
from typing import Any
from uuid import uuid4

from flask import current_app, g
from sqlalchemy import func, select
from werkzeug.exceptions import HTTPException

from app.artifact_storage.artifact_binding import open_bound_reader
from app.artifact_storage.base import ArtifactStorageBackend, StoredArtifact
from app.artifact_storage.runtime_lock import (
    development_report_storage,
    runtime_selection,
    runtime_status_selection,
    storage_operation,
    storage_runtime_lock,
)
from app.extensions.db import db
from app.models.job import JobExecution
from app.models.report import Report
from app.reports.storage import verification as storage_check
from app.reports.storage.health import (
    build_local_storage_health,
    build_report_storage_configuration,
    build_s3_storage_health,
    build_storage_artifact_summary,
    build_storage_retention_policy,
)
from app.reports.storage.local import build_local_report_storage
from app.reports.storage.openbao_credentials import ReportOpenBaoCredentialError
from app.reports.storage.s3 import build_s3_report_storage
from app.reports.storage.state import (
    clear_shared_report_storage_status,
    format_storage_check_age,
    format_storage_check_source,
    get_shared_report_storage_status,
    get_storage_config_fingerprint,
    publish_shared_report_storage_status,
    require_published_report_storage_status,
)

SUPPORTED_REPORT_STORAGE_BACKENDS = {
    'local',
    's3',
}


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


_STORAGE_STATUS_CACHE_KEY = '_kaori_report_storage_status'
_PROCESS_STORAGE_STATUS_CACHE: dict[tuple[object, ...], tuple[float, dict[str, Any]]] = {}
_PROCESS_STORAGE_STATUS_CACHE_LOCK = Lock()


class ReportStorageUnavailable(RuntimeError):
    """Raised when a configured artifact backend cannot be reached safely."""


def _format_storage_backend_label(backend_name: str) -> str:
    normalized = str(backend_name or '').lower().strip()
    if normalized == 's3':
        return 'S3-compatible storage'
    if normalized == 'local':
        return 'Local filesystem'
    return 'Report storage'


def _get_storage_status_cache_ttl_seconds() -> int:
    try:
        value = int(current_app.config.get('REPORT_STORAGE_STATUS_CACHE_SECONDS', 15) or 15)
    except (TypeError, ValueError):
        value = 15
    return max(0, min(value, 300))


def _get_process_storage_status_cache_key(backend_name: str) -> tuple[object, ...]:
    # Use the same non-reversible config identity as Redis. Credentials, bucket,
    # addressing style and local root rotations all invalidate process readiness.
    return (
        id(current_app.config),
        backend_name,
        get_storage_config_fingerprint(backend_name),
    )


def _get_process_cached_storage_status(backend_name: str) -> dict[str, Any] | None:
    ttl_seconds = _get_storage_status_cache_ttl_seconds()
    if ttl_seconds <= 0:
        return None
    cache_key = _get_process_storage_status_cache_key(backend_name)
    with _PROCESS_STORAGE_STATUS_CACHE_LOCK:
        cached = _PROCESS_STORAGE_STATUS_CACHE.get(cache_key)
        if cached is None:
            return None
        expires_at, status = cached
        if expires_at <= monotonic():
            _PROCESS_STORAGE_STATUS_CACHE.pop(cache_key, None)
            return None
        if status.get('config_fingerprint') != cache_key[-1]:
            return None
        return dict(status)


def _set_process_cached_storage_status(backend_name: str, status: dict[str, Any]) -> None:
    ttl_seconds = _get_storage_status_cache_ttl_seconds()
    if ttl_seconds <= 0:
        return
    cache_key = _get_process_storage_status_cache_key(backend_name)
    if status.get('config_fingerprint') != cache_key[-1]:
        return
    with _PROCESS_STORAGE_STATUS_CACHE_LOCK:
        _PROCESS_STORAGE_STATUS_CACHE[cache_key] = (monotonic() + ttl_seconds, dict(status))


def _clear_process_storage_status_cache() -> None:
    app_id = id(current_app.config)
    with _PROCESS_STORAGE_STATUS_CACHE_LOCK:
        for cache_key in list(_PROCESS_STORAGE_STATUS_CACHE):
            if cache_key and cache_key[0] == app_id:
                _PROCESS_STORAGE_STATUS_CACHE.pop(cache_key, None)


def _get_storage_status_cache() -> dict[str, dict[str, Any]]:
    cache = getattr(g, _STORAGE_STATUS_CACHE_KEY, None)
    if cache is None:
        cache = {}
        setattr(g, _STORAGE_STATUS_CACHE_KEY, cache)
    return cache


def clear_report_storage_status_cache(*, include_shared: bool = False) -> None:
    """Clear local readiness caches before an explicit retry.

    Shared Redis state is preserved by default so one web process cannot erase
    the canonical multi-process snapshot. Pass ``include_shared=True`` only
    when configuration changed and the shared snapshot must be invalidated.
    """

    setattr(g, _STORAGE_STATUS_CACHE_KEY, {})
    _clear_process_storage_status_cache()
    if include_shared:
        clear_shared_report_storage_status(get_configured_storage_backend_name())


def _cache_storage_status(
    backend_name: str,
    status: dict[str, Any],
    *,
    source: str = 'direct',
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    if expected_fingerprint is None:
        published = publish_shared_report_storage_status(status, source=source)
    else:
        published = publish_shared_report_storage_status(
            status,
            source=source,
            expected_fingerprint=expected_fingerprint,
        )
        if published.get('config_fingerprint') != expected_fingerprint:
            return published
    _get_storage_status_cache()[backend_name] = published
    _set_process_cached_storage_status(backend_name, published)
    return published


def get_report_storage_backend_status(
    backend_name: str | None = None,
    *,
    force: bool = False,
    source: str = 'direct',
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Return a sanitized, request-cached readiness state for one backend.

    External connection errors are logged but never exposed to templates. The
    result is reusable by overview, generate, schedules, storage, and generated
    report pages so they all degrade in the same way.
    """

    selection = runtime_status_selection('report')
    normalized_backend = str(backend_name or get_configured_storage_backend_name()).lower().strip()
    if selection is not None and selection.source != 'legacy':
        from app.artifact_storage.active_readiness import committed_report_status

        return committed_report_status(selection, normalized_backend, expected_fingerprint=expected_fingerprint)
    fingerprint = get_storage_config_fingerprint(normalized_backend)
    if expected_fingerprint is not None and fingerprint != expected_fingerprint:
        raise RuntimeError('Storage readiness profile changed.')

    def cache_status(backend: str, status: dict[str, Any], *, source: str) -> dict[str, Any]:
        return _cache_storage_status(backend, status, source=source, expected_fingerprint=fingerprint)

    if normalized_backend not in SUPPORTED_REPORT_STORAGE_BACKENDS:
        return cache_status(
            normalized_backend,
            {
                'backend': normalized_backend or 'unknown',
                'label': _format_storage_backend_label(normalized_backend),
                'configured': False,
                'reachable': False,
                'available': False,
                'read_available': False,
                'write_available': False,
                'state': 'unsupported',
                'status': 'Needs Review',
                'tone': 'amber',
                'icon': 'circle-alert',
                'title': 'Storage Configuration Needs Review',
                'description': 'The configured report storage backend is not supported.',
                'action_label': 'Review Storage',
            },
            source=source,
        )

    if normalized_backend == 's3' and development_report_storage():
        return cache_status(
            normalized_backend,
            {
                'backend': 's3',
                'label': 'S3-compatible storage',
                'configured': False,
                'reachable': False,
                'available': False,
                'read_available': False,
                'write_available': False,
                'state': 'misconfigured',
                'status': 'Configuration Required',
                'tone': 'amber',
                'icon': 'database',
                'title': 'Configure Report S3 Storage',
                'description': 'Save, verify and apply an encrypted S3 configuration in Reports Storage. Legacy credentials are not used in development.',
                'action_label': 'Configure Storage',
            },
            source=source,
        )

    if normalized_backend == 's3':
        from app.artifact_storage.database_cutover import database_configuration_ready
        from app.artifact_storage.service import storage_credential_source

        selected_source = storage_credential_source('report')
        # Cached success cannot override mismatched source, revision or trust.
        if selected_source == 'unsupported' or (
            selected_source == 'database' and not database_configuration_ready('report')
        ):
            return cache_status(
                normalized_backend,
                {
                    'backend': 's3',
                    'label': 'S3-compatible storage',
                    'configured': False,
                    'reachable': False,
                    'available': False,
                    'read_available': False,
                    'write_available': False,
                    'state': 'misconfigured',
                    'status': 'Needs Review',
                    'tone': 'amber',
                    'icon': 'cloud-off',
                    'title': 'Storage Credential Source Is Unqualified',
                    'description': 'Review the selected revision and approved storage destination.',
                    'action_label': 'Review Storage',
                },
                source=source,
            )

    cache = _get_storage_status_cache()

    def matches_current(status: dict[str, Any] | None) -> bool:
        return bool(
            status is not None
            and status.get('config_fingerprint') == fingerprint
            and get_storage_config_fingerprint(normalized_backend) == fingerprint
        )

    if not force:
        cached = cache.get(normalized_backend)
        if cached is not None and matches_current(cached):
            return cached
        shared_status = get_shared_report_storage_status(normalized_backend)
        if shared_status is not None and matches_current(shared_status):
            cache[normalized_backend] = shared_status
            _set_process_cached_storage_status(normalized_backend, shared_status)
            return shared_status
        process_cached = _get_process_cached_storage_status(normalized_backend)
        if process_cached is not None and matches_current(process_cached):
            cache[normalized_backend] = process_cached
            return process_cached

    previous_shared_status = storage_check.get_stale_shared_storage_status(normalized_backend)
    if normalized_backend == 'local':
        health = build_local_storage_health(include_artifact_inventory=False)
        readable = bool(health.get('root_exists', False))
        writable = bool(health.get('root_writable', False))
        available = readable and writable
        return cache_status(
            normalized_backend,
            {
                'backend': 'local',
                'label': 'Local filesystem',
                'configured': True,
                'reachable': readable,
                'available': available,
                'read_available': readable,
                'write_available': writable,
                'state': 'ready' if available else 'unavailable',
                'status': 'Connected' if available else 'Needs Review',
                'tone': 'green' if available else 'amber',
                'icon': 'hard-drive' if available else 'circle-alert',
                'title': 'Local Report Storage Is Ready' if available else 'Local Report Storage Needs Review',
                'description': (
                    'The local report storage path is writable.'
                    if available
                    else 'KAORI cannot write to the configured local report storage path. Existing report records remain available.'
                ),
                'action_label': 'Review Storage',
            },
            source=source,
        )

    health = build_s3_storage_health()
    configured = bool(health.get('configuration_complete', False))
    if not configured:
        return cache_status(
            normalized_backend,
            {
                'backend': 's3',
                'label': 'S3-compatible storage',
                'configured': False,
                'reachable': False,
                'available': False,
                'read_available': False,
                'write_available': False,
                'state': 'misconfigured',
                'status': 'Needs Review',
                'tone': 'amber',
                'icon': 'cloud-off',
                'title': 'S3 Storage Configuration Is Incomplete',
                'description': (
                    'KAORI will keep report pages available, but generation and download actions remain paused until the bucket and S3 dependency are configured.'
                ),
                'action_label': 'Review Storage',
            },
            source=source,
        )

    if fallback := storage_check.request_readiness_fallback(normalized_backend, previous_shared_status, force=force):
        if get_storage_config_fingerprint(normalized_backend) != fingerprint:
            return cache_status(normalized_backend, fallback, source=source)
        return fallback
    try:
        backend = build_report_storage_backend('s3')
        test_connection = getattr(backend, 'test_connection', None)
        if callable(test_connection):
            test_connection()
    except ReportOpenBaoCredentialError:
        return cache_status(
            normalized_backend,
            {
                'backend': 's3',
                'label': 'S3-compatible storage',
                'configured': True,
                'reachable': False,
                'available': False,
                'read_available': False,
                'write_available': False,
                'write_verification_required': True,
                'state': 'misconfigured',
                'status': 'Needs Review',
                'tone': 'amber',
                'icon': 'shield-alert',
                'title': 'Report Storage Credential Source Needs Review',
                'description': (
                    'The legacy OpenBao credential source could not be qualified before S3 access. '
                    'Review the worker credential authority, then verify storage. '
                    'Existing report records remain available.'
                ),
                'action_label': 'Verify Storage',
            },
            source=source,
        )
    except Exception:
        current_app.logger.warning(
            'S3-compatible report storage is configured but unreachable.',
            exc_info=True,
        )
        return cache_status(
            normalized_backend,
            {
                'backend': 's3',
                'label': 'S3-compatible storage',
                'configured': True,
                'reachable': False,
                'available': False,
                'read_available': False,
                'write_available': False,
                'state': 'unavailable',
                'status': 'Disconnected',
                'tone': 'amber',
                'icon': 'cloud-off',
                'title': 'S3 Report Storage Is Temporarily Unavailable',
                'description': (
                    'KAORI could not reach the configured S3 or MinIO endpoint. Report pages and database records remain available; S3-dependent generation, verification, and downloads are paused until connectivity returns. Artifacts on other reachable backends remain usable.'
                ),
                'action_label': 'Retry Connection',
            },
            source=source,
        )

    if (
        source != 'manual_verification'
        and previous_shared_status is not None
        and bool(previous_shared_status.get('write_verification_required', False))
    ):
        return cache_status(
            normalized_backend,
            {
                'backend': 's3',
                'label': 'S3-compatible storage',
                'configured': True,
                'reachable': True,
                'available': False,
                'read_available': True,
                'write_available': False,
                'write_verification_required': True,
                'state': 'degraded',
                'status': 'Verification Required',
                'tone': 'amber',
                'icon': 'shield-alert',
                'title': 'S3 Storage Is Reachable but Write Verification Is Required',
                'description': (
                    'KAORI can reach the configured S3 or MinIO bucket, but a previous write or strong verification failure remains unresolved. '
                    'New report generation stays paused until Test Storage succeeds.'
                ),
                'action_label': 'Verify Storage',
            },
            source=source,
        )

    return cache_status(
        normalized_backend,
        {
            'backend': 's3',
            'label': 'S3-compatible storage',
            'configured': True,
            'reachable': True,
            'available': True,
            'read_available': True,
            'write_available': True,
            'write_verification_required': False,
            'state': 'ready',
            'status': 'Connected',
            'tone': 'green',
            'icon': 'cloud-check',
            'title': 'S3 Report Storage Is Connected',
            'description': 'KAORI can reach the configured S3 or MinIO bucket for report artifacts.',
            'action_label': 'Test Storage',
        },
        source=source,
    )


def refresh_report_storage_readiness(
    backend_name: str | None = None,
    *,
    source: str = 'periodic',
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Run a fresh lightweight probe and publish one shared readiness snapshot."""

    normalized_backend = str(backend_name or get_configured_storage_backend_name()).lower().strip()
    clear_report_storage_status_cache()
    return get_report_storage_backend_status(
        normalized_backend,
        force=True,
        source=source,
        **({'expected_fingerprint': expected_fingerprint} if expected_fingerprint is not None else {}),
    )


def mark_report_storage_backend_unavailable(
    backend_name: str,
    *,
    source: str = 'operation_failure',
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Publish a sanitized unavailable state after an artifact operation fails."""

    normalized_backend = str(backend_name or 'unknown').lower().strip()
    write_verification_required = source in {
        'artifact_write_failure',
        'manual_verification_failure',
    }
    return _cache_storage_status(
        normalized_backend,
        {
            'backend': normalized_backend,
            'label': _format_storage_backend_label(normalized_backend),
            'configured': True,
            'reachable': False,
            'available': False,
            'read_available': False,
            'write_available': False,
            'write_verification_required': write_verification_required,
            'state': 'unavailable',
            'status': 'Disconnected',
            'tone': 'amber',
            'icon': 'cloud-off' if normalized_backend == 's3' else 'circle-alert',
            'title': 'Report Storage Is Temporarily Unavailable',
            'description': (
                'KAORI could not reach the artifact storage backend. Report pages and database records remain available while storage-dependent actions are paused.'
            ),
            'action_label': 'Retry Connection',
        },
        source=source,
        expected_fingerprint=expected_fingerprint,
    )


def probe_report_artifact(stored_path: str | None) -> dict[str, Any]:
    """Probe one artifact without allowing storage failures to break a page."""

    if not stored_path:
        return {
            'exists': False,
            'reachable': True,
            'backend': 'none',
            'backend_label': 'Report storage',
            'state': 'not_generated',
        }

    try:
        backend_name, object_key = parse_report_storage_uri(stored_path)
    except (TypeError, ValueError):
        return {
            'exists': False,
            'reachable': True,
            'backend': 'invalid',
            'backend_label': 'Invalid storage reference',
            'state': 'invalid',
        }

    selection = runtime_status_selection('report')
    if selection is not None and selection.source != 'legacy':
        return {
            'exists': False,
            'reachable': False,
            'backend': backend_name,
            'backend_label': _format_storage_backend_label(backend_name),
            'state': 'unavailable',
        }
    backend_status = get_report_storage_backend_status(backend_name)
    if not bool(backend_status.get('reachable', False)):
        return {
            'exists': False,
            'reachable': False,
            'backend': backend_name,
            'backend_label': _format_storage_backend_label(backend_name),
            'state': 'unavailable',
        }

    try:
        backend = build_report_storage_backend(backend_name)
        exists = backend.exists(object_key)
    except Exception:
        current_app.logger.warning(
            'Unable to verify report artifact in %s storage.',
            backend_name,
            exc_info=True,
        )
        mark_report_storage_backend_unavailable(backend_name)
        return {
            'exists': False,
            'reachable': False,
            'backend': backend_name,
            'backend_label': _format_storage_backend_label(backend_name),
            'state': 'unavailable',
        }

    return {
        'exists': bool(exists),
        'reachable': True,
        'backend': backend_name,
        'backend_label': _format_storage_backend_label(backend_name),
        'state': 'available' if exists else 'missing',
    }


def probe_report_record(report: Report) -> dict[str, Any]:
    """A bound record must never be probed against the legacy active target."""
    if getattr(report, 'storage_disconnect', None) is not None:
        return {
            'exists': False,
            'reachable': None,
            'backend': 's3',
            'backend_label': 'S3-compatible Storage',
            'state': 'disconnected',
            'verified': False,
        }
    if report.storage_binding is None:
        return probe_report_artifact(report.file_path)
    backend_name = 'invalid'
    try:
        backend_name, key = parse_report_storage_uri(report.file_path or '')
        if report.file_path != f'{backend_name}:{key}':
            raise ValueError('Bound report URI is not canonical.')
        with (
            storage_runtime_lock('report'),
            open_bound_reader(
                'report',
                backend_name,
                report.storage_binding,
                object_keys=[key],
                cache_root=Path(current_app.instance_path) / 'committed-artifact-cache',
            ) as reader,
        ):
            exists = reader.exists(key)
        return {
            'exists': exists,
            'reachable': True,
            'backend': backend_name,
            'backend_label': _format_storage_backend_label(backend_name),
            'state': 'available' if exists else 'missing',
        }
    except Exception:
        # A historical revision failure must not invalidate active readiness.
        return {
            'exists': False,
            'reachable': False,
            'backend': backend_name,
            'backend_label': _format_storage_backend_label(backend_name),
            'state': 'unavailable',
        }


def build_report_record_download_path(report: Report) -> Path:
    """Resolve a bound report by record identity, not merely its storage URI."""
    with storage_runtime_lock('report'):
        if getattr(report, 'storage_disconnect', None) is not None:
            raise ReportStorageUnavailable('Historical storage was disconnected by operator choice.')
        if report.storage_binding is None:
            return build_report_download_path(report.file_path or '')
        backend_name, key = parse_report_storage_uri(report.file_path or '')
        if report.file_path != f'{backend_name}:{key}':
            raise ValueError('Bound report URI is not canonical.')
        with open_bound_reader(
            'report',
            backend_name,
            report.storage_binding,
            object_keys=[key],
            cache_root=Path(current_app.instance_path) / 'committed-artifact-cache',
        ) as reader:
            if report.file_size_bytes is None or reader.stat(key).size_bytes != report.file_size_bytes:
                raise ReportStorageUnavailable('Historical report size differs from registry evidence.')
            path = reader.build_download_path(key)
            if not path.is_file() or path.stat().st_size != report.file_size_bytes:
                raise ReportStorageUnavailable('Historical report download differs from registry evidence.')
            return path


def get_configured_storage_backend_name() -> str:
    selection = runtime_status_selection('report')
    if selection is not None and selection.source != 'legacy':
        return selection.backend or 'fenced'
    if development_report_storage():
        return 'local'
    backend_name = (
        str(
            current_app.config.get(
                'REPORT_STORAGE_BACKEND',
                'local',
            )
            or 'local'
        )
        .lower()
        .strip()
    )

    if backend_name not in SUPPORTED_REPORT_STORAGE_BACKENDS:
        current_app.logger.warning(
            'Unsupported REPORT_STORAGE_BACKEND=%s. Artifact writes disabled.',
            backend_name,
        )
        # Do not silently route S3-intended writes onto local filesystem.
        return backend_name

    return backend_name


def get_active_report_storage_backend() -> ArtifactStorageBackend:
    return build_report_storage_backend(
        get_configured_storage_backend_name(),
    )


def get_report_storage_backend_for_uri(
    stored_path: str,
) -> ArtifactStorageBackend:
    backend_name, _object_key = parse_report_storage_uri(
        stored_path,
    )

    return build_report_storage_backend(
        backend_name,
    )


def build_report_storage_backend(
    backend_name: str,
) -> ArtifactStorageBackend:
    from app.artifact_storage.runtime_lock import require_legacy_adapter_allowed

    require_legacy_adapter_allowed('report')
    normalized_backend = backend_name.lower().strip()

    if normalized_backend == 'local':
        return build_local_report_storage()

    if normalized_backend == 's3':
        return build_s3_report_storage()

    raise RuntimeError(
        f'Unsupported report storage backend: {backend_name}. Supported backends: local, s3.',
    )


@storage_operation('report')
def save_report_file(
    source_path: Path,
    object_key: str,
    *,
    content_type: str = 'application/pdf',
) -> StoredArtifact:
    if runtime_selection('report').source != 'legacy':
        raise ReportStorageUnavailable('Committed report writes require the registry binding writer.')
    backend_name = get_configured_storage_backend_name()
    backend = get_active_report_storage_backend()
    try:
        return backend.save_file(
            source_path=source_path,
            object_key=object_key,
            content_type=content_type,
        )
    except Exception:
        mark_report_storage_backend_unavailable(
            backend_name,
            source='artifact_write_failure',
        )
        raise


def build_report_download_path(
    stored_path: str,
) -> Path:
    backend_name, object_key = parse_report_storage_uri(stored_path)
    backend = build_report_storage_backend(backend_name)
    try:
        return backend.build_download_path(object_key)
    except Exception:
        mark_report_storage_backend_unavailable(
            backend_name,
            source='artifact_read_failure',
        )
        raise


def report_file_exists(
    stored_path: str,
) -> bool:
    probe = probe_report_artifact(stored_path)
    if not bool(probe.get('reachable', True)):
        raise ReportStorageUnavailable(f'{probe.get("backend_label", "Report storage")} is temporarily unavailable.')
    return bool(probe.get('exists', False))


def parse_report_storage_uri(
    stored_path: str,
) -> tuple[str, str]:
    if not stored_path:
        raise ValueError(
            'Report file path is empty.',
        )

    if ':' not in stored_path:
        raise ValueError(
            'Report storage URI must use the local:<object_key> or s3:<object_key> format.',
        )

    backend_name, object_key = stored_path.split(
        ':',
        1,
    )
    backend_name = backend_name.lower().strip()
    object_key = object_key.strip().lstrip('/')

    if backend_name not in SUPPORTED_REPORT_STORAGE_BACKENDS:
        raise ValueError(
            f'Unsupported report storage backend: {backend_name}. Supported backends: local, s3.',
        )

    if not object_key:
        raise ValueError(
            'Report storage object key is empty.',
        )

    return backend_name, object_key


def get_report_storage_payload(*, workspace: str | None = None) -> dict[str, Any]:
    backend_name = get_configured_storage_backend_name()
    backend_status = get_report_storage_backend_status(backend_name)
    artifact_summary = build_storage_artifact_summary()
    retention_policy = build_storage_retention_policy()
    configuration = build_report_storage_configuration(backend_name)
    readiness_monitor = {
        'enabled': bool(current_app.config.get('REPORT_STORAGE_HEALTH_MONITOR_ENABLED', True)),
        'interval_minutes': int(current_app.config.get('REPORT_STORAGE_HEALTH_INTERVAL_MINUTES', 1) or 1),
        'stale_seconds': int(current_app.config.get('REPORT_STORAGE_HEALTH_STALE_SECONDS', 120) or 120),
        'checked_label': format_storage_check_age(backend_status),
        'source': str(backend_status.get('source') or 'direct'),
        'source_label': format_storage_check_source(backend_status),
        'shared_state': bool(current_app.config.get('REDIS_URL')),
    }
    storage_posture = build_storage_operations_posture(
        backend_name=backend_name,
        backend_status=backend_status,
        artifact_summary=artifact_summary,
        readiness_monitor=readiness_monitor,
    )

    integrity_execution = storage_check.get_report_storage_integrity_scan_presentation(backend_name)
    integrity_result = (
        build_storage_integrity_presentation(integrity_execution['last_result'])
        if integrity_execution['last_result'] is not None
        else None
    )
    return {
        'integrity_result': integrity_result,
        'integrity_execution': integrity_execution,
        'page_title': 'Reports Storage',
        'page_subtitle': ('Review report storage readiness, integrity, and artifact lifecycle.'),
        'active_backend': backend_name,
        'workspace': normalize_storage_workspace(workspace),
        'backend_status': backend_status,
        'integrity_actions_enabled': bool(backend_status.get('read_available', False)),
        'readiness_monitor': readiness_monitor,
        'storage_posture': storage_posture,
        **configuration,
        'artifact_summary': artifact_summary,
        'retention_policy': retention_policy,
        'is_mutable_from_ui': False,
        'object_key_format': (
            'reports/<domain>/<source_kind>/YYYY/MM/<asset_slug>/<report_type_slug>/'
            'report-<reference>-<asset>-<scope>-<period>-<timestamp>-<uuid>.<ext>'
        ),
        'verification_execution': storage_check.get_report_storage_verification_presentation(backend_name),
        'verification': {
            'description': 'Queue worker-owned write → confirm → delete verification; web requests never perform provider I/O.',
        },
        'integrity_check': {
            'mode': 'Manual integrity scan',
            'description': (
                'Validate the newest retained report references against their recorded backend prefix. '
                'Read-only; nothing is deleted.'
            ),
            'max_items': 500,
        },
    }


@storage_operation('report')
def verify_active_report_storage(*, publish_readiness: bool = True) -> dict[str, Any]:
    """Worker-owned write, confirm and delete probe with a unique object key."""
    from app.artifact_storage.service import storage_credential_source

    if runtime_selection('report').source == 'committed':
        from app.artifact_storage.active_readiness import verify_committed_report_readiness

        return verify_committed_report_readiness(publish_readiness=publish_readiness)
    if publish_readiness and not development_report_storage() and storage_credential_source('report') == 'database':
        return verify_database_active_readiness()
    backend = get_active_report_storage_backend()
    backend_name = get_configured_storage_backend_name()
    return verify_report_storage_backend(backend, backend_name, publish_readiness=publish_readiness)


@storage_operation('report')
def verify_database_active_readiness() -> dict[str, Any]:
    """Strong active-write verification, including actual shared readiness readback."""
    from app.artifact_storage.database_cutover import database_configuration_ready
    from app.artifact_storage.service import storage_credential_source

    backend_name = get_configured_storage_backend_name()
    fingerprint = get_storage_config_fingerprint(backend_name)

    def require_current() -> None:
        if (
            storage_credential_source('report') != 'database'
            or get_configured_storage_backend_name() != backend_name
            or get_storage_config_fingerprint(backend_name) != fingerprint
            or not database_configuration_ready('report')
        ):
            raise RuntimeError('Database storage verification profile changed or is unqualified.')

    require_current()
    try:
        result = verify_report_storage_backend(
            get_active_report_storage_backend(),
            backend_name,
            require_readback=True,
        )
        if not result.get('verified') or result.get('readback_verified') is not True:
            raise RuntimeError('Database storage readback is unqualified.')
        require_current()
        readiness = refresh_report_storage_readiness(
            backend_name,
            source='manual_verification',
            expected_fingerprint=fingerprint,
        )
        require_current()
        require_published_report_storage_status(readiness, expected_fingerprint=fingerprint)
        return {**result, 'readiness': readiness}
    except Exception:
        # Do not publish a failure under a different profile.
        if get_storage_config_fingerprint(backend_name) == fingerprint:
            mark_report_storage_backend_unavailable(
                backend_name,
                source='manual_verification_failure',
                expected_fingerprint=fingerprint,
            )
        raise


def verify_report_storage_backend(
    backend: ArtifactStorageBackend,
    backend_name: str,
    *,
    publish_readiness: bool = False,
    require_readback: bool = False,
) -> dict[str, Any]:
    """Reuse strong verification for isolated candidates without publishing active readiness."""
    if require_readback and (backend_name not in {'local', 's3'} or publish_readiness):
        raise ValueError('Readback qualification requires isolated verification.')
    nonce = uuid4().hex
    test_key = f'reports/storage-verification/{nonce}.txt'

    with NamedTemporaryFile(mode='w', encoding='utf-8', suffix='.txt', delete=False) as temp_file:
        temp_file.write(
            f'kaori report storage verification {nonce}\n'
            if require_readback
            else 'kaori report storage verification\n'
        )
        temp_path = Path(temp_file.name)

    stored_file: StoredArtifact | None = None
    cleanup_confirmed = False
    readback_verified = False
    try:
        if backend_name == 's3' and hasattr(backend, 'test_connection'):
            backend.test_connection()  # type: ignore[attr-defined]

        stored_file = backend.save_file(source_path=temp_path, object_key=test_key)
        try:
            exists = bool(backend.exists(stored_file.object_key))
            if exists and require_readback:
                downloaded_path = backend.build_download_path(stored_file.object_key)
                try:
                    expected = temp_path.read_bytes()
                    with downloaded_path.open('rb') as downloaded:
                        readback_verified = downloaded.read(len(expected) + 1) == expected
                finally:
                    # Local download resolves the original artifact; only S3 has a download cache.
                    if backend_name == 's3':
                        downloaded_path.unlink(missing_ok=True)
        finally:
            # Cleanup must run even when the existence probe fails.
            backend.delete(stored_file.object_key)
            cleanup_confirmed = not bool(backend.exists(stored_file.object_key))

        verified = exists and cleanup_confirmed and (not require_readback or readback_verified)
        readiness = None
        if publish_readiness:
            readiness = (
                refresh_report_storage_readiness(backend_name, source='manual_verification')
                if verified
                else mark_report_storage_backend_unavailable(backend_name, source='manual_verification_failure')
            )
        return {
            'backend': backend_name,
            'uri': stored_file.uri,
            'object_key': stored_file.object_key,
            'size_bytes': stored_file.size_bytes,
            'exists_after_upload': exists,
            'cleanup_confirmed': cleanup_confirmed,
            'verified': verified,
            **({'readback_verified': readback_verified} if require_readback else {}),
            'readiness': readiness,
        }
    except Exception:
        if publish_readiness:
            mark_report_storage_backend_unavailable(backend_name, source='manual_verification_failure')
        raise
    finally:
        if stored_file is not None and not cleanup_confirmed:
            try:
                backend.delete(stored_file.object_key)
            except Exception:
                current_app.logger.warning(
                    'Report verification temporary object cleanup retry failed.', exc_info=publish_readiness
                )
        temp_path.unlink(missing_ok=True)


@storage_operation('report')
def scan_report_storage_integrity(
    max_items: int = 500,
) -> dict[str, Any]:
    max_items = max(1, min(int(max_items), 500))
    reference_filter = (Report.file_path.is_not(None), Report.file_path != '')
    total_reference_count = int(db.session.scalar(select(func.count(Report.id)).where(*reference_filter)) or 0)
    checked_reports = (
        db.session.execute(
            select(
                Report,
            )
            .where(*reference_filter)
            .order_by(
                Report.updated_at.desc(),
                Report.id.desc(),
            )
            .limit(
                max_items,
            )
        )
        .scalars()
        .all()
    )

    available_count = 0
    missing_count = 0
    error_count = 0
    backend_counts: dict[str, int] = {
        'local': 0,
        's3': 0,
        'unknown': 0,
    }
    missing_samples: list[dict[str, str]] = []
    error_samples: list[dict[str, str]] = []

    for report in checked_reports:
        stored_path = report.file_path or ''

        try:
            backend_name, _object_key = parse_report_storage_uri(
                stored_path,
            )
        except ValueError:
            backend_name = 'unknown'

        backend_counts[backend_name] = (
            backend_counts.get(
                backend_name,
                0,
            )
            + 1
        )

        try:
            if report.storage_binding is None:
                exists = report_file_exists(stored_path)
            else:
                probe = probe_report_record(report)
                if not probe['reachable']:
                    raise ReportStorageUnavailable('Historical report storage is unavailable.')
                exists = bool(probe['exists'])
        except Exception:
            error_count += 1

            if (
                len(
                    error_samples,
                )
                < 10
            ):
                error_samples.append(
                    {
                        'report_id': str(
                            report.id,
                        ),
                        'name': report.name,
                        'file_path': stored_path,
                        'backend': backend_name,
                        'error': 'Storage backend was unavailable during this integrity check.',
                    }
                )

            continue

        if exists:
            available_count += 1
            continue

        missing_count += 1

        if (
            len(
                missing_samples,
            )
            < 10
        ):
            missing_samples.append(
                {
                    'report_id': str(
                        report.id,
                    ),
                    'name': report.name,
                    'file_path': stored_path,
                    'backend': backend_name,
                }
            )

    checked_count = len(
        checked_reports,
    )

    return {
        'checked_count': checked_count,
        'available_count': available_count,
        'missing_count': missing_count,
        'error_count': error_count,
        'backend_counts': backend_counts,
        'missing_samples': missing_samples,
        'error_samples': error_samples,
        'max_items': max_items,
        'total_reference_count': total_reference_count,
        'is_limited': checked_count < total_reference_count,
        'is_healthy': checked_count > 0
        and checked_count == total_reference_count
        and missing_count == 0
        and error_count == 0,
    }


def load_report_storage_workspace(
    *,
    workspace: str,
) -> tuple[dict[str, Any], Any]:
    """Read workspace state and its committed domain policy."""
    from app.reports.domain_policy import get_report_domain_policy

    try:
        payload = get_report_storage_payload(workspace=workspace)
        policy = get_report_domain_policy() if workspace == 'overview' else None
        return payload, policy
    except HTTPException:
        raise
    except Exception:
        db.session.rollback()
        raise


def load_report_candidate_metadata(
    *,
    payload: dict[str, Any] | None = None,
    recovery: bool = False,
) -> dict[str, object] | None:
    """Read candidate metadata without loading deferred credentials."""
    from app.reports.storage.database_candidate import (
        candidate_presentation,
        initial_activation_posture,
    )

    logger = logging.getLogger(__name__)
    candidate = None

    try:
        candidate = candidate_presentation()
        if payload is not None:
            candidate['initial_activation'] = initial_activation_posture(
                payload.get('active_backend'),
                payload.get('artifact_summary'),
            )
    except Exception:
        db.session.rollback()
        if recovery:
            logger.exception('Report S3 recovery candidate metadata could not be loaded.')
        else:
            logger.warning('Report S3 candidate metadata is unavailable.')

    return candidate


def load_report_local_apply_metadata() -> dict[str, Any]:
    """Project committed Local configuration and pending job metadata."""
    from app.artifact_storage.configuration import configuration_presentation

    try:
        return configuration_presentation('report')
    except Exception:
        db.session.rollback()
        logging.getLogger(__name__).warning('Report Local apply metadata is unavailable.')
        return {}


def load_report_recovery_metadata() -> tuple[str, dict[str, Any], dict[str, object] | None] | None:
    """Expose configuration metadata independently of active storage health."""
    from app.artifact_storage.configuration import configuration_presentation

    try:
        selection = runtime_status_selection('report')
        if selection is None or selection.source not in {'legacy', 'committed'}:
            return None

        active_backend = 'local' if selection.source == 'legacy' else selection.backend

        if active_backend not in {'local', 's3'}:
            return None

        local_apply = configuration_presentation('report')
        candidate = load_report_candidate_metadata(recovery=True)

        return active_backend, local_apply, candidate

    except Exception:
        db.session.rollback()
        logging.getLogger(__name__).exception('Report storage recovery controls could not be loaded.')
        return None


def get_report_configuration_job(
    job_id: int | None,
    *,
    actor_id: int,
) -> JobExecution | None:
    """Read only the actor-owned non-historical configuration job."""
    if job_id is None:
        return None

    job = db.session.get(JobExecution, job_id)

    if (
        job is None
        or job.requested_by_user_id != actor_id
        or job.job_type != 'report_storage'
        or job.operation != 'recover_same_target'
        or job.scope_key != 's3-recovery'
        or 'reconnect_report_id' in (job.payload_json or {})
    ):
        return None

    return job
