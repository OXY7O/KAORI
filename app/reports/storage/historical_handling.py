"""Explicit, non-destructive disposition of the previous S3 report estate."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.artifact_storage import database_cutover as cutover
from app.artifact_storage.retained_readers import _MAX_ROWS, _key, _size
from app.artifact_storage.runtime_lock import development_report_storage, require_exclusive_runtime_lock
from app.artifact_storage.runtime_state import RuntimeSelection
from app.artifact_storage.transport_policy import https_origin
from app.extensions.db import db
from app.models.job import JobExecution
from app.models.report import Report
from app.platform_operations.notifications.service import stage_operational_activity

FORM_FIELDS = frozenset({'historical_handling', 'historical_scope', 'historical_ack'})
_PROFILE_FIELDS = ('endpoint_url', 'bucket', 'region', 'prefix', 'force_path_style')


def _profile(row: Any) -> dict[str, Any]:
    return {name: getattr(row, name) for name in _PROFILE_FIELDS}


def _scope(selection: RuntimeSelection, *, lock: bool = False) -> tuple[dict[str, Any], list[Report]]:
    """Only the original unbound S3 estate or exact active S3 revision is eligible."""
    if not development_report_storage():
        return {}, []
    if lock:
        require_exclusive_runtime_lock('report')
    if selection.source == 'legacy':
        revision = None
    elif selection.source == 'committed' and selection.backend == 's3' and selection.revision:
        revision = selection.revision
    else:
        return {}, []
    statement = select(Report).where(Report.file_path.like('s3:%')).order_by(Report.id)
    if revision is not None:
        statement = statement.where(Report.storage_binding['revision'].as_string() == revision)
    else:
        statement = statement.where(Report.storage_binding.is_(None))
    statement = statement.limit(_MAX_ROWS + 1).execution_options(populate_existing=True)
    if lock:
        statement = statement.with_for_update()
    rows = list(db.session.scalars(statement).all())
    if not rows:
        return {}, []
    if len(rows) > _MAX_ROWS:
        raise ValueError('Historical scope exceeds bounded qualification.')
    if revision is None:
        profile = cutover.legacy_report_destination()
    else:
        row = cutover.require_custodied_generation('report', revision)
        if row.approved_target_digest != selection.target_digest:
            raise ValueError('Historical scope differs from active authority.')
        profile = _profile(row)
    entries = []
    for row in rows:
        uri = row.file_path or ''
        key = _key(uri.removeprefix('s3:'), str(profile['prefix']))
        size = _size(row.file_size_bytes)
        if row.storage_disconnect is not None or row.status not in {'ready', 'archived', 'failed'}:
            raise ValueError('Historical scope contains an unqualified report.')
        if revision is not None:
            from app.artifact_storage.artifact_binding import build_artifact_binding

            expected = build_artifact_binding('report', 's3', revision=revision, object_keys=[key])
            if row.storage_binding != expected:
                raise ValueError('Historical scope contains an unqualified binding.')
        entries.append([row.id, uri, size, row.status, str(row.updated_at), row.job_execution_id, row.storage_binding])
    digest = hashlib.sha256(
        json.dumps(
            [selection.epoch, revision, profile, entries],
            sort_keys=True,
            separators=(',', ':'),
        ).encode()
    ).hexdigest()
    return {'count': len(rows), 'scope': digest, 'revision': revision, **profile}, rows


def historical_presentation(selection: RuntimeSelection | None) -> dict[str, Any]:
    if selection is None:
        return {}
    try:
        scope, _ = _scope(selection)
        return scope
    except (ValueError, OSError, RuntimeError):
        return {'unavailable': True}


def validate_historical_acknowledgement(values: Mapping[str, str]) -> str:
    """Validate the operator decision before saving or qualifying a target."""
    choice = values.get('historical_handling', 'retain')
    ack = values.get('historical_ack', '')
    if choice not in {'retain', 'disconnect'} or (choice == 'retain' and ack):
        raise ValueError('Choose a valid historical artifact handling option.')
    if choice == 'disconnect':
        if ack != 'true':
            raise ValueError('Acknowledge the loss of historical download access.')
        if values.get('legacy_access_key_id') or values.get('legacy_secret_access_key'):
            raise ValueError('Leave original reader credentials empty when disconnecting.')
    return choice


def parse_historical_choice(
    values: Mapping[str, str],
    selection: RuntimeSelection,
    *,
    target_backend: str,
    target_revision: str | None,
) -> dict[str, str]:
    """Reject stale acknowledgement before queueing. Never accept client-provided object identities."""
    choice = validate_historical_acknowledgement(values)
    if choice == 'retain':
        return {'mode': 'retain'}
    supplied = values.get('historical_scope', '')
    scope, _ = _scope(selection)
    if not scope or supplied != scope['scope']:
        raise ValueError('Historical report scope changed. Reopen the dialog and review.')
    _require_changed_destination(scope, target_backend, target_revision)
    return {'mode': 'disconnect', 'scope': supplied}


def _require_changed_destination(scope: Mapping[str, Any], backend: str, revision: str | None) -> None:
    if backend == 'local':
        if scope.get('revision') is None:
            raise ValueError('Local is already the active backend.')
        return
    if backend != 's3' or not revision:
        raise ValueError('New storage destination is unqualified.')
    target = cutover._row('report', revision)
    if (
        https_origin(target.endpoint_url, endpoint=True) == https_origin(scope['endpoint_url'], endpoint=True)
        and target.bucket == scope['bucket']
        and target.prefix == scope['prefix']
    ):
        raise ValueError('Disconnect requires a different storage destination, not credential rotation.')


def stage_historical_disconnect(
    selection: RuntimeSelection,
    decision: object,
    *,
    target_backend: str,
    target_revision: str | None,
    actor_id: int,
) -> int:
    """Detach only reviewed references under the transition transaction, never delete objects."""
    require_exclusive_runtime_lock('report')
    if not isinstance(decision, dict) or decision.get('mode') not in {'retain', 'disconnect'}:
        raise ValueError('Historical artifact handling is unqualified.')
    if decision == {'mode': 'retain'}:
        return 0
    if set(decision) != {'mode', 'scope'} or decision['mode'] != 'disconnect':
        raise ValueError('Historical artifact handling is unqualified.')
    scope, rows = _scope(selection, lock=True)
    if not scope or scope['scope'] != decision['scope']:
        raise ValueError('Historical report scope changed. Reopen the dialog and review.')
    _require_changed_destination(scope, target_backend, target_revision)
    groups = [f'report:{row.id}' for row in rows]
    if (
        db.session.scalar(
            select(JobExecution.id)
            .where(
                JobExecution.job_type == 'report_generation',
                JobExecution.resource_group.in_(groups),
                JobExecution.status.in_({'queued', 'running', 'retrying', 'cancel_requested'}),
            )
            .limit(1)
        )
        is not None
    ):
        raise ValueError('Historical reports have active generation jobs.')
    timestamp = datetime.now(UTC).isoformat()
    for row in rows:
        row.storage_disconnect = {
            'schema_version': 1,
            'mode': 'disconnect',
            'actor_id': actor_id,
            'decided_at': timestamp,
            'source_epoch': selection.epoch,
            'scope': scope['scope'],
            'original_destination': {name: scope[name] for name in _PROFILE_FIELDS},
            'original_uri': row.file_path,
            'original_binding': row.storage_binding,
            'original_size_bytes': row.file_size_bytes,
            'original_updated_at': str(row.updated_at),
        }
        # Remove the operational locator, not the object or the original evidence.
        row.file_path = None
        row.storage_binding = None
    stage_operational_activity(
        user_id=actor_id,
        event_type='report_storage_transition',
        status='info',
        title='Historical Report Access Disconnected',
        message='Operator accepted loss of download access. Original records and objects were preserved.',
        metadata={
            'scope': scope['scope'],
            'reference_count': len(rows),
            'source_epoch': selection.epoch,
            'target_backend': target_backend,
            'target_revision': target_revision,
        },
    )
    db.session.flush()
    return len(rows)
