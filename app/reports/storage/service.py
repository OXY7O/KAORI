from __future__ import annotations

import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
from typing import Any
from uuid import uuid4

from boto3.exceptions import RetriesExceededError, S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError
from flask import current_app, g
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from app.artifact_storage.artifact_binding import open_bound_reader
from app.artifact_storage.base import ArtifactStorageBackend, ArtifactStorageInvalidKey, StoredArtifact
from app.artifact_storage.runtime_lock import (
    StorageRuntimeBusy,
    development_report_storage,
    runtime_selection,
    runtime_status_selection,
    storage_operation,
    storage_runtime_lock,
)
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.extensions.db import db
from app.models.report import Report
from app.reports.storage import verification as storage_check
from app.reports.storage.errors import ReportStorageReferenceInvalid
from app.reports.storage.errors import ReportStorageUnavailable as ReportStorageUnavailable
from app.reports.storage.health import (
    build_local_storage_health,
    build_report_storage_configuration,
    build_s3_storage_health,
    build_storage_artifact_summary,
    build_storage_retention_policy,
)
from app.reports.storage.integrity import scan_integrity
from app.reports.storage.local import build_local_report_storage
from app.reports.storage.openbao_credentials import ReportOpenBaoCredentialError
from app.reports.storage.readiness_presentation import (
    _format_storage_backend_label,
    credential_source_unqualified_status,
    development_configuration_required_status,
    local_status,
    openbao_unqualified_status,
    s3_configuration_incomplete_status,
    s3_connected_status,
    s3_unreachable_status,
    s3_write_verification_required_status,
    unsupported_status,
)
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
from app.reports.storage.verification import get_report_configuration_job as get_report_configuration_job
from app.reports.storage.workspace_presentation import (
    STORAGE_WORKSPACES as STORAGE_WORKSPACES,
)
from app.reports.storage.workspace_presentation import (
    build_storage_integrity_presentation as build_storage_integrity_presentation,
)
from app.reports.storage.workspace_presentation import (
    build_storage_operations_posture as build_storage_operations_posture,
)
from app.reports.storage.workspace_presentation import (
    normalize_storage_workspace as normalize_storage_workspace,
)

SUPPORTED_REPORT_STORAGE_BACKENDS = {
    'local',
    's3',
}


_STORAGE_STATUS_CACHE_KEY = '_kaori_report_storage_status'
_PROCESS_STORAGE_STATUS_CACHE: dict[tuple[object, ...], tuple[float, dict[str, Any]]] = {}
_PROCESS_STORAGE_STATUS_CACHE_LOCK = Lock()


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


def _get_current_cached_status(
    normalized_backend: str, fingerprint: str, cache: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    def matches_current(status: dict[str, Any] | None) -> bool:
        return bool(
            status is not None
            and status.get('config_fingerprint') == fingerprint
            and get_storage_config_fingerprint(normalized_backend) == fingerprint
        )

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
    return None


def get_report_storage_backend_status(
    backend_name: str | None = None,
    *,
    force: bool = False,
    source: str = 'direct',
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Return a sanitized, request-cached readiness state for one backend.

    Expected dependency failures use sanitized readiness states. Unexpected
    implementation defects are not published as provider outages. The result
    is reusable by overview, generate, schedules, storage, and generated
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
        return cache_status(normalized_backend, unsupported_status(normalized_backend), source=source)

    if normalized_backend == 's3' and development_report_storage():
        return cache_status(normalized_backend, development_configuration_required_status(), source=source)

    if normalized_backend == 's3':
        from app.artifact_storage.database_cutover import database_configuration_ready
        from app.artifact_storage.service import storage_credential_source

        selected_source = storage_credential_source('report')
        # Cached success cannot override mismatched source, revision or trust.
        if selected_source == 'unsupported' or (
            selected_source == 'database' and not database_configuration_ready('report')
        ):
            return cache_status(normalized_backend, credential_source_unqualified_status(), source=source)

    cache = _get_storage_status_cache()
    if not force:
        cached = _get_current_cached_status(normalized_backend, fingerprint, cache)
        if cached is not None:
            return cached

    previous_shared_status = storage_check.get_stale_shared_storage_status(normalized_backend)
    if normalized_backend == 'local':
        health = build_local_storage_health(include_artifact_inventory=False)
        readable = bool(health.get('root_exists', False))
        writable = bool(health.get('root_writable', False))
        available = readable and writable
        return cache_status(normalized_backend, local_status(readable, writable, available), source=source)

    health = build_s3_storage_health()
    configured = bool(health.get('configuration_complete', False))
    if not configured:
        return cache_status(normalized_backend, s3_configuration_incomplete_status(), source=source)

    if fallback := storage_check.request_readiness_fallback(normalized_backend, previous_shared_status, force=force):
        if get_storage_config_fingerprint(normalized_backend) != fingerprint:
            return cache_status(normalized_backend, fallback, source=source)
        return fallback
    from app.artifact_storage.database_cutover import DatabaseStorageCredentialUnavailable

    try:
        backend = build_report_storage_backend('s3')
        test_connection = getattr(backend, 'test_connection', None)
        if callable(test_connection):
            test_connection()
    except ReportOpenBaoCredentialError:
        return cache_status(normalized_backend, openbao_unqualified_status(), source=source)
    except DatabaseStorageCredentialUnavailable:
        return cache_status(normalized_backend, credential_source_unqualified_status(), source=source)
    except (StorageRuntimeBusy, StorageRuntimeFenced):
        return cache_status(normalized_backend, s3_unreachable_status(), source=source)
    except (BotoCoreError, ClientError, OSError):
        current_app.logger.warning('S3-compatible report storage is configured but unreachable.')
        return cache_status(normalized_backend, s3_unreachable_status(), source=source)

    if (
        source != 'manual_verification'
        and previous_shared_status is not None
        and bool(previous_shared_status.get('write_verification_required', False))
    ):
        return cache_status(normalized_backend, s3_write_verification_required_status(), source=source)

    return cache_status(normalized_backend, s3_connected_status(), source=source)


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


def _legacy_artifact_probe(backend: str, state: str) -> dict[str, Any]:
    label = {
        'none': 'Report storage',
        'invalid': 'Invalid storage reference',
    }.get(backend) or _format_storage_backend_label(backend)
    return {
        'exists': state == 'available',
        'reachable': state != 'unavailable',
        'backend': backend,
        'backend_label': label,
        'state': state,
    }


def probe_report_artifact(stored_path: str | None) -> dict[str, Any]:
    """Inspect a legacy reference without turning reader defects into outages."""
    if not stored_path:
        return _legacy_artifact_probe('none', 'not_generated')
    try:
        backend_name, object_key = parse_report_storage_uri(stored_path)
    except (TypeError, ValueError):
        return _legacy_artifact_probe('invalid', 'invalid')

    selection = runtime_status_selection('report')
    if selection is not None and selection.source != 'legacy':
        return _legacy_artifact_probe(backend_name, 'unavailable')
    backend_status = get_report_storage_backend_status(backend_name)
    if not bool(backend_status.get('reachable', False)):
        return _legacy_artifact_probe(backend_name, 'unavailable')

    try:
        backend = build_report_storage_backend(backend_name)
        exists = backend.exists(object_key)
    except ArtifactStorageInvalidKey:
        return _legacy_artifact_probe(backend_name, 'invalid')
    except (ReportStorageUnavailable, ReportOpenBaoCredentialError, BotoCoreError, ClientError, OSError) as exc:
        current_app.logger.warning(
            'Unable to verify report artifact in %s storage. Error type: %s',
            backend_name,
            type(exc).__name__,
        )
        mark_report_storage_backend_unavailable(backend_name)
        return _legacy_artifact_probe(backend_name, 'unavailable')
    return _legacy_artifact_probe(backend_name, 'available' if exists else 'missing')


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
        stored_path = report.file_path
        if not isinstance(stored_path, str):
            raise ValueError('Bound report URI is missing or invalid.')
        backend_name, key = parse_report_storage_uri(stored_path)
        if stored_path != f'{backend_name}:{key}':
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
    except (
        ValueError,
        ReportStorageUnavailable,
        StorageRuntimeBusy,
        StorageRuntimeFenced,
        SQLAlchemyError,
        BotoCoreError,
        ClientError,
        OSError,
    ):
        # A historical revision failure must not invalidate active readiness.
        return {
            'exists': False,
            'reachable': False,
            'backend': backend_name,
            'backend_label': _format_storage_backend_label(backend_name),
            'state': 'unavailable',
        }
    return {
        'exists': exists,
        'reachable': True,
        'backend': backend_name,
        'backend_label': _format_storage_backend_label(backend_name),
        'state': 'available' if exists else 'missing',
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
    except (OSError, ClientError, BotoCoreError, S3UploadFailedError):
        mark_report_storage_backend_unavailable(
            backend_name,
            source='artifact_write_failure',
        )
        raise


def build_report_download_path(stored_path: str) -> Path:
    backend_name, object_key = parse_report_storage_uri(stored_path)
    backend = build_report_storage_backend(backend_name)
    try:
        return backend.build_download_path(object_key)
    except (BotoCoreError, ClientError, RetriesExceededError, OSError):
        mark_report_storage_backend_unavailable(
            backend_name,
            source='artifact_read_failure',
        )
        raise


def report_file_exists(
    stored_path: str,
) -> bool:
    probe = probe_report_artifact(stored_path)
    if probe.get('state') == 'invalid':
        raise ReportStorageReferenceInvalid('The stored report artifact reference is invalid.')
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
        try:
            if stored_file is not None and not cleanup_confirmed:
                _retry_verification_delete(backend, stored_file.object_key)
        finally:
            temp_path.unlink(missing_ok=True)


def _retry_verification_delete(backend: ArtifactStorageBackend, object_key: str) -> None:
    """Keep the primary failure on expected cleanup errors; never log provider details."""
    try:
        backend.delete(object_key)
    except (BotoCoreError, ClientError, OSError):
        logging.getLogger(__name__).warning('Report verification temporary object cleanup retry failed.')


@storage_operation('report')
def scan_report_storage_integrity(
    max_items: int = 500,
) -> dict[str, Any]:
    return scan_integrity(
        max_items,
        parse_uri=parse_report_storage_uri,
        file_exists=report_file_exists,
        probe_record=probe_report_record,
    )


def load_report_storage_workspace(
    *,
    workspace: str,
) -> tuple[dict[str, Any], Any]:
    """Read workspace state and its committed domain policy."""
    from app.reports.domain_policy import get_report_domain_policy

    rollback_required = True
    try:
        payload = get_report_storage_payload(workspace=workspace)
        policy = get_report_domain_policy() if workspace == 'overview' else None
        rollback_required = False
        return payload, policy
    except HTTPException:
        # Preserve the framework's existing response/teardown path.
        rollback_required = False
        raise
    finally:
        if rollback_required:
            db.session.rollback()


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
    except (SQLAlchemyError, StorageRuntimeBusy, StorageRuntimeFenced):
        db.session.rollback()
        if recovery:
            logger.warning('Report S3 recovery candidate metadata could not be loaded.')
        else:
            logger.warning('Report S3 candidate metadata is unavailable.')

    return candidate


def load_report_local_apply_metadata() -> dict[str, Any]:
    """Project committed Local configuration and pending job metadata."""
    from app.artifact_storage.configuration import configuration_presentation

    try:
        return configuration_presentation('report')
    except (SQLAlchemyError, StorageRuntimeBusy, StorageRuntimeFenced):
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

    except (SQLAlchemyError, StorageRuntimeBusy, StorageRuntimeFenced):
        db.session.rollback()
        logging.getLogger(__name__).warning('Report storage recovery controls could not be loaded.')
        return None
