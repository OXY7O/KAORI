from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from threading import Lock
from typing import Any, cast

from flask import current_app
from redis import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

READINESS_KEY_PREFIX = 'kaori:reports:storage-readiness:'
_REDIS_CLIENTS: dict[str, Redis] = {}
_REDIS_CLIENTS_LOCK = Lock()


def _redis_client() -> Redis | None:
    redis_url = str(current_app.config.get('REDIS_URL') or '').strip()
    if not redis_url:
        return None
    with _REDIS_CLIENTS_LOCK:
        client = _REDIS_CLIENTS.get(redis_url)
        if client is None:
            client = Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            _REDIS_CLIENTS[redis_url] = client
        return client


def _stale_after_seconds() -> int:
    try:
        value = int(current_app.config.get('REPORT_STORAGE_HEALTH_STALE_SECONDS', 120) or 120)
    except (TypeError, ValueError):
        value = 120
    return max(30, min(value, 3600))


def _state_ttl_seconds() -> int:
    try:
        value = int(current_app.config.get('REPORT_STORAGE_HEALTH_STATE_TTL_SECONDS', 600) or 600)
    except (TypeError, ValueError):
        value = 600
    return max(_stale_after_seconds() * 2, min(value, 86400))


def _database_profile_parts() -> tuple[str, ...]:
    """Separate database write/reader profiles without reading secret material."""
    config = current_app.config
    source_key = 'REPORT_S3_CREDENTIAL_SOURCE'
    revision_key = 'REPORT_S3_DATABASE_REVISION'
    if (
        'database' not in (config.get(source_key), os.getenv(source_key))
        and not config.get(revision_key)
        and not os.getenv(revision_key)
    ):
        return ()
    from app.artifact_storage.database_cutover import storage_trust_identity
    from app.config.storage_helpers import select_storage_credential_source

    source = select_storage_credential_source('report', config, os.environ)
    try:
        trust = storage_trust_identity('report')
    except (OSError, ValueError):
        trust = 'unqualified'
    return (
        'report-database-readiness-v1',
        source,
        str(config.get(revision_key) or ''),
        str(os.getenv(revision_key) or ''),
        *(
            str(config.get(key, ''))
            for key in (
                'REPORT_STORAGE_BACKEND',
                'REPORT_LOCAL_STORAGE_DIR',
                'REPORT_S3_ENDPOINT_URL',
                'REPORT_S3_BUCKET',
                'REPORT_S3_REGION',
                'REPORT_S3_PREFIX',
                'REPORT_S3_FORCE_PATH_STYLE',
                'REPORT_S3_CA_BUNDLE',
            )
        ),
        trust,
    )


def get_storage_config_fingerprint(backend_name: str) -> str:
    normalized = str(backend_name or '').strip().lower()
    from app.artifact_storage.runtime_lock import runtime_status_selection

    selection = runtime_status_selection('report')
    if selection is not None and selection.source != 'legacy':
        if selection.source == 'fenced':
            return hashlib.sha256(f'report:fenced:{selection.epoch}'.encode()).hexdigest()[:16]
        from app.artifact_storage.active_readiness import committed_fingerprint

        return committed_fingerprint('report', selection, normalized)
    if normalized == 'local':
        from app.reports.storage.local import development_local_profile

        profile = development_local_profile()
        if profile is not None:
            return hashlib.sha256(f'report:local:{profile.verified_digest}'.encode()).hexdigest()[:16]
    if normalized == 's3':
        parts = (
            normalized,
            str(current_app.config.get('REPORT_S3_BUCKET', '') or ''),
            str(current_app.config.get('REPORT_S3_ENDPOINT_URL', '') or ''),
            str(current_app.config.get('REPORT_S3_REGION', '') or ''),
            str(current_app.config.get('REPORT_S3_PREFIX', '') or ''),
            str(current_app.config.get('REPORT_S3_ACCESS_KEY_ID', '') or ''),
            str(current_app.config.get('REPORT_S3_SECRET_ACCESS_KEY', '') or ''),
            str(bool(current_app.config.get('REPORT_S3_FORCE_PATH_STYLE', False))),
        )
    else:
        parts = (
            normalized,
            str(current_app.config.get('REPORT_LOCAL_STORAGE_DIR', '') or ''),
        )
    if normalized == 's3' and current_app.config.get('REPORT_S3_CREDENTIAL_SOURCE', 'env') != 'env':
        parts = (
            *parts[:5],
            parts[-1],
            *(
                str(current_app.config.get(key) or '')
                for key in (
                    'REPORT_S3_CREDENTIAL_SOURCE',
                    'REPORT_OPENBAO_PROVIDER_ID',
                    'REPORT_OPENBAO_VERSION',
                    'REPORT_OPENBAO_ROLE_ID',
                    'REPORT_OPENBAO_SECRET_ID_FILE',
                    'REPORT_S3_CA_BUNDLE',
                )
            ),
        )
    database_parts = _database_profile_parts()
    if database_parts:
        # No ENV credential material or native selectors contribute to database identity.
        parts = (normalized, *database_parts)
    if not database_parts and normalized == 's3' and os.getenv('KAORI_REPORT_NATIVE_ACTIVE') == 'true':
        parts = (*parts, os.getenv('KAORI_REPORT_NATIVE_S3_CA', ''))
    digest = hashlib.sha256('\x1f'.join(parts).encode('utf-8')).hexdigest()
    return digest[:16]


def _state_key(backend_name: str, fingerprint: str | None = None) -> str:
    normalized = str(backend_name or 'unknown').strip().lower() or 'unknown'
    if fingerprint is None:
        fingerprint = get_storage_config_fingerprint(normalized)
    return f'{READINESS_KEY_PREFIX}{normalized}:{fingerprint}'


def _parse_checked_at(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def decorate_storage_readiness(
    status: dict[str, Any],
    *,
    source: str,
    checked_at: datetime | None = None,
) -> dict[str, Any]:
    now = checked_at or datetime.now(UTC)
    decorated = dict(status)
    decorated['checked_at'] = now.isoformat()
    decorated['source'] = str(source or 'direct')
    decorated['config_fingerprint'] = get_storage_config_fingerprint(str(status.get('backend') or 'unknown'))
    decorated['stale_after_seconds'] = _stale_after_seconds()
    decorated['age_seconds'] = 0
    decorated['stale'] = False
    return decorated


def publish_shared_report_storage_status(
    status: dict[str, Any],
    *,
    source: str,
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    decorated = decorate_storage_readiness(status, source=source)
    fingerprint = decorated['config_fingerprint']
    if expected_fingerprint is not None and fingerprint != expected_fingerprint:
        # A probe for an older configuration is not evidence for the new one.
        return {
            **decorated,
            'configured': False,
            'reachable': False,
            'available': False,
            'read_available': False,
            'write_available': False,
            'write_verification_required': True,
            'state': 'misconfigured',
            'status': 'Needs Review',
            'tone': 'amber',
            'icon': 'circle-alert',
            'title': 'Storage Configuration Changed',
            'description': 'Run storage verification for the current configuration.',
            'action_label': 'Verify Storage',
        }
    client = _redis_client()
    if client is None:
        return decorated
    try:
        client.set(
            _state_key(str(decorated.get('backend') or 'unknown'), fingerprint),
            json.dumps(decorated, separators=(',', ':'), default=str),
            ex=_state_ttl_seconds(),
        )
    except RedisError:
        logger.warning('Could not publish shared report-storage readiness state.', exc_info=True)
    return decorated


def get_shared_report_storage_status(
    backend_name: str,
    *,
    allow_stale: bool = False,
) -> dict[str, Any] | None:
    client = _redis_client()
    if client is None:
        return None
    fingerprint = get_storage_config_fingerprint(backend_name)
    try:
        raw = client.get(_state_key(backend_name, fingerprint))
    except RedisError:
        logger.debug('Shared report-storage readiness state is unavailable.', exc_info=True)
        return None
    if not raw:
        return None
    try:
        payload = json.loads(cast(str | bytes | bytearray, raw))
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get('config_fingerprint') != fingerprint or fingerprint != get_storage_config_fingerprint(backend_name):
        return None

    checked_at = _parse_checked_at(payload.get('checked_at'))
    if checked_at is None:
        return None
    age_seconds = max(int((datetime.now(UTC) - checked_at).total_seconds()), 0)
    stale = age_seconds > _stale_after_seconds()
    payload['age_seconds'] = age_seconds
    payload['stale'] = stale
    payload['stale_after_seconds'] = _stale_after_seconds()
    if stale and not allow_stale:
        return None
    return payload


def clear_shared_report_storage_status(backend_name: str) -> None:
    client = _redis_client()
    if client is None:
        return
    try:
        client.delete(_state_key(backend_name))
    except RedisError:
        logger.debug('Could not clear shared report-storage readiness state.', exc_info=True)


def invalidate_database_profile_readiness() -> None:
    """Delete only the two current-profile readiness keys; caller fences writers."""
    from app.config.storage_helpers import select_storage_credential_source

    if select_storage_credential_source('report', current_app.config, os.environ) != 'database':
        raise ValueError('Database readiness profile is unqualified.')
    client = _redis_client()
    if client is None:
        raise RuntimeError('Shared storage readiness is unavailable.')
    identities = {name: get_storage_config_fingerprint(name) for name in ('local', 's3')}
    keys = [_state_key(name, fingerprint) for name, fingerprint in identities.items()]
    try:
        client.delete(*keys)
        if client.exists(*keys):
            raise RuntimeError('Shared storage readiness invalidation incomplete.')
    except RedisError:
        raise RuntimeError('Shared storage readiness invalidation failed.') from None
    if any(get_storage_config_fingerprint(name) != fingerprint for name, fingerprint in identities.items()):
        raise RuntimeError('Storage readiness profile changed.')


def require_published_report_storage_status(
    status: dict[str, Any],
    *,
    expected_fingerprint: str,
    expected_source: str = 'manual_verification',
) -> None:
    """Require the exact fresh, healthy worker snapshot to exist in shared Redis."""
    backend = str(status.get('backend') or '')
    if (
        backend not in {'local', 's3'}
        or status.get('config_fingerprint') != expected_fingerprint
        or expected_source not in {'manual_verification', 'periodic'}
        or status.get('source') != expected_source
        or status.get('state') != 'ready'
        or status.get('available') is not True
        or status.get('read_available') is not True
        or status.get('write_available') is not True
        or not isinstance(status.get('checked_at'), str)
        or get_storage_config_fingerprint(backend) != expected_fingerprint
    ):
        raise RuntimeError('Fresh storage readiness is unqualified.')
    observed = get_shared_report_storage_status(backend)
    # Age/staleness fields are recomputed by the existing shared reader.
    if (
        observed is None
        or any(
            observed.get(key) != value
            for key, value in status.items()
            if key not in {'age_seconds', 'stale', 'stale_after_seconds'}
        )
        or get_storage_config_fingerprint(backend) != expected_fingerprint
    ):
        raise RuntimeError('Shared storage readiness publication is unqualified.')


def format_storage_check_age(status: dict[str, Any]) -> str:
    try:
        age = max(int(status.get('age_seconds') or 0), 0)
    except (TypeError, ValueError):
        age = 0
    if age < 10:
        return 'Checked just now'
    if age < 60:
        return f'Checked {age}s ago'
    minutes = age // 60
    if minutes < 60:
        return f'Checked {minutes}m ago'
    hours = minutes // 60
    return f'Checked {hours}h ago'


def format_storage_check_source(status: dict[str, Any]) -> str:
    source = str(status.get('source') or 'direct').strip().lower()
    labels = {
        'periodic': 'Periodic Monitor',
        'periodic_stale': 'Periodic Monitor (Stale)',
        'worker_pending': 'Worker Check Pending',
        'manual_verification': 'Manual Verification',
        'manual_verification_failure': 'Manual Verification Failure',
        'artifact_write_failure': 'Artifact Write Failure',
        'artifact_read_failure': 'Artifact Read Failure',
        'operation_failure': 'Artifact Operation',
        'direct': 'Direct Probe',
    }
    return labels.get(source, source.replace('_', ' ').title() or 'Direct Probe')
