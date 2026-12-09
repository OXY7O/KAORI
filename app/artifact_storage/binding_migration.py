"""Initial legacy estate binding under the durable storage transition fence.

All reference qualification precedes mutation of registry bindings. The caller
owns the exclusive runtime lock and transaction; no active selector is changed.
"""

from __future__ import annotations

import hashlib
from copy import deepcopy
from pathlib import Path
from typing import Any

from flask import current_app
from sqlalchemy import or_, select

from app.artifact_storage import retained_readers as retained
from app.artifact_storage.artifact_binding import build_artifact_binding
from app.artifact_storage.database_cutover import require_custodied_generation, require_verified_committed_generation
from app.artifact_storage.local_profile import CommittedLocalStorage, require_local_profile
from app.artifact_storage.report_operations import require_report_operations
from app.artifact_storage.runtime_lock import require_exclusive_runtime_lock
from app.artifact_storage.service import resolve_app_path
from app.extensions.db import db
from app.models.archive import ARCHIVE_STATUS_EXPIRED, ArchiveArtifact
from app.models.report import Report
from app.models.storage_runtime import StorageRuntimeAuthority
from app.platform_operations.notifications.service import stage_operational_activity


def _locked_authority(domain: str, transition_id: str, expected_epoch: int) -> StorageRuntimeAuthority:
    require_exclusive_runtime_lock(domain)
    row = db.session.scalars(
        select(StorageRuntimeAuthority)
        .where(
            StorageRuntimeAuthority.domain == domain,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if (
        row is None
        or row.active_source not in {'legacy', 'committed'}
        or row.phase != 'draining'
        or row.transition_id != transition_id
        or row.epoch != expected_epoch
    ):
        raise ValueError('Storage transition requires the exact draining authority.')
    return row


def _registry_rows(domain: str) -> list[Any]:
    if domain == 'report':
        statement = select(Report).where(Report.file_path.is_not(None), Report.file_path != '').order_by(Report.id)
    elif domain == 'archive':
        statement = (
            select(ArchiveArtifact)
            .where(
                or_(
                    ArchiveArtifact.storage_backend.is_not(None),
                    ArchiveArtifact.data_uri.is_not(None),
                    ArchiveArtifact.manifest_uri.is_not(None),
                    ArchiveArtifact.data_object_key.is_not(None),
                    ArchiveArtifact.manifest_object_key.is_not(None),
                )
            )
            .order_by(ArchiveArtifact.id)
        )
    else:
        raise ValueError('Unsupported storage domain.')
    rows = list(
        db.session.scalars(
            statement.limit(retained._MAX_ROWS + 1).with_for_update().execution_options(populate_existing=True),
        ).all()
    )
    if len(rows) > retained._MAX_ROWS:
        raise ValueError('Storage binding scope exceeds bounded qualification.')
    if domain == 'archive':
        rows = [row for row in rows if not (row.status == ARCHIVE_STATUS_EXPIRED and row.purged_at is not None)]
    return rows


def _inventory(domain: str, rows: list[Any], backend: str, target: Any) -> list[dict[str, Any]]:
    prefix = target.prefix if backend == 's3' else ''
    if domain == 'report':
        return retained._report_inventory(prefix, backend, rows=rows)
    selected = [row for row in rows if row.storage_backend == backend]
    expected = (
        retained._locator(target, domain)
        if backend == 's3'
        else {
            'profile_name': domain,
            'backend': 'local',
            'local_root': target.root_dir,
        }
    )
    return retained._archive_inventory(expected, prefix, backend, rows=selected)


def _read_local_digest(storage: CommittedLocalStorage, key: str, size: int) -> str:
    path = storage.build_download_path(key)
    if not path.is_file() or storage.stat(key).size_bytes != size:
        raise ValueError('Historical Local artifact is unavailable or differs in size.')
    digest = hashlib.sha256()
    total = 0
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            total += len(chunk)
            if total > size:
                raise ValueError('Historical Local artifact changed during readback.')
            digest.update(chunk)
    if total != size or storage.stat(key).size_bytes != size:
        raise ValueError('Historical Local artifact changed during readback.')
    return digest.hexdigest()


def _verify_local_inventory(
    domain: str,
    target: Any,
    inventory: list[dict[str, Any]],
    *,
    relocation_source: Path | None = None,
) -> int:
    legacy_root = resolve_app_path(
        current_app.config.get(f'{domain.upper()}_LOCAL_STORAGE_DIR'),
        Path(current_app.instance_path),
    )
    if relocation_source is None:
        from app.artifact_storage.runtime_lock import development_report_storage

        if domain == 'report' and development_report_storage():
            legacy_root = require_report_operations().local_root()
        if legacy_root != Path(target.root_dir):
            raise ValueError('Historical Local root differs from the qualified managed root.')
    else:
        require_exclusive_runtime_lock('report')
        require_exclusive_runtime_lock('archive')
        if relocation_source != legacy_root or relocation_source == Path(target.root_dir):
            raise ValueError('Historical Local relocation source differs.')
    storage = CommittedLocalStorage(Path(target.root_dir))
    source = CommittedLocalStorage(relocation_source) if relocation_source is not None else None
    count = 0
    for item in inventory:
        if domain == 'report':
            # Legacy Reports store size but not a content digest. The exact
            # unchanged managed root is read in full; do not claim old SHA proof.
            observed = _read_local_digest(storage, item['key'], item['size'])
            if source is not None and _read_local_digest(source, item['key'], item['size']) != observed:
                raise ValueError('Relocated Local Report content differs.')
            count += 1
        else:
            for key, size, checksum in item['objects']:
                if _read_local_digest(storage, key, size) != checksum or (
                    source is not None and _read_local_digest(source, key, size) != checksum
                ):
                    raise ValueError('Historical Local Archive checksum differs.')
                count += 1
    return count


def _snapshot(domain: str, rows: list[Any], targets: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result = {backend: _inventory(domain, rows, backend, target) for backend, target in targets.items()}
    ids = [item['id'] for inventory in result.values() for item in inventory]
    if len(ids) != len(set(ids)) or set(ids) != {row.id for row in rows}:
        raise ValueError('Historical registry contains unqualified or ambiguous references.')
    if (
        sum(len(item.get('objects', [item])) for inventory in result.values() for item in inventory)
        > retained._MAX_OBJECTS
    ):
        raise ValueError('Storage binding scope exceeds bounded object qualification.')
    return result


def _qualify_binding_targets(
    domain: str,
    authority: StorageRuntimeAuthority,
    rows: list[Any],
    retained_s3_revision: str | None,
    *,
    development_same_target: bool,
    development_retained_reader: bool,
) -> tuple[dict[str, Any], str]:
    requested = (authority.requested_backend, authority.requested_revision)
    backends = {(row.file_path or '').partition(':')[0] if domain == 'report' else row.storage_backend for row in rows}
    if not backends <= {'local', 's3'}:
        raise ValueError('Historical storage backend is unqualified.')
    targets: dict[str, Any] = {}
    if 'local' in backends or authority.requested_backend == 'local':
        targets['local'] = require_local_profile(domain)
    if requested[0] == 's3':
        if requested[1] is None:
            raise ValueError('Requested S3 generation is missing.')
        requested_digest = require_custodied_generation(domain, requested[1]).approved_target_digest
    elif requested == ('local', None):
        requested_digest = targets['local'].verified_digest
    else:
        raise ValueError('Requested backend is unqualified.')
    if development_retained_reader:
        from app.artifact_storage.runtime_lock import development_report_storage

        if (
            domain != 'report'
            or not development_report_storage()
            or development_same_target
            or not retained_s3_revision
        ):
            raise ValueError('Historical Report reader migration is unqualified.')
    if 's3' in backends:
        if retained_s3_revision is None:
            raise ValueError('An exact retained S3 generation is required.')
        if development_retained_reader:
            targets['s3'] = require_custodied_generation(domain, retained_s3_revision, retained_reader=True)
            if not getattr(targets['s3'], 'retained_read_only', False):
                raise ValueError('Historical Report reader role is unqualified.')
        else:
            targets['s3'] = require_verified_committed_generation(domain, retained_s3_revision)
            require_custodied_generation(domain, retained_s3_revision)
    if development_same_target and (
        domain != 'report'
        or retained_s3_revision is None
        or (requested[0] == 's3' and requested[1] != retained_s3_revision)
    ):
        raise ValueError('Same-target Report migration is unqualified.')
    return targets, requested_digest


def _recheck_binding_targets(
    domain: str,
    identities: dict[str, tuple[Any, Any]],
    requested: tuple[str | None, str | None],
    requested_digest: str,
    development_retained_reader: bool,
) -> None:
    for backend, (revision, digest) in identities.items():
        if backend == 'local':
            fresh = require_local_profile(domain)
            identity = (fresh.revision, fresh.verified_digest)
        else:
            if development_retained_reader:
                fresh = require_custodied_generation(domain, revision, retained_reader=True)
            else:
                fresh = require_verified_committed_generation(domain, revision)
                require_custodied_generation(domain, revision)
            identity = (fresh.revision, fresh.approved_target_digest)
        if identity != (revision, digest):
            raise ValueError('Qualified storage identity changed.')
    if requested[0] == 's3' and (
        requested[1] is None
        or require_custodied_generation(domain, requested[1]).approved_target_digest != requested_digest
    ):
        raise ValueError('Requested S3 generation changed.')


def stage_initial_artifact_bindings(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    retained_s3_revision: str | None,
    actor_id: int,
    relocation_source: Path | None = None,
    development_same_target: bool = False,
    development_retained_reader: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Stage exact bindings and audit, with no provider writes or implicit commit.

    Only an initial legacy transition is supported. Existing different bindings
    are never repinned. Caller must rollback on error and commit while holding
    the exclusive lock. Old processes and external writers must already be drained.
    """
    authority = _locked_authority(domain, transition_id, expected_epoch)
    if authority.active_source != 'legacy':
        raise ValueError('Initial artifact binding requires legacy authority.')
    requested = (authority.requested_backend, authority.requested_revision)
    rows = _registry_rows(domain)
    targets, requested_digest = _qualify_binding_targets(
        domain,
        authority,
        rows,
        retained_s3_revision,
        development_same_target=development_same_target,
        development_retained_reader=development_retained_reader,
    )
    before = deepcopy(_snapshot(domain, rows, targets))
    original_bindings = {row.id: deepcopy(row.storage_binding) for row in rows}
    identities = {
        backend: (target.revision, target.verified_digest if backend == 'local' else target.approved_target_digest)
        for backend, target in targets.items()
    }
    proposed: dict[Any, dict[str, Any]] = {}
    counts = {}
    fingerprints = {}
    for backend, inventory in before.items():
        target = targets[backend]
        revision, digest = identities[backend]
        if backend == 's3' and development_retained_reader:
            counts[backend] = require_report_operations().verify_retained_inventory(revision, inventory)
        else:
            counts[backend] = (
                _verify_local_inventory(domain, target, inventory, relocation_source=relocation_source)
                if backend == 'local'
                else retained._verify_s3_inventory(domain, revision, target, inventory)
                if not development_same_target
                else retained._verify_s3_inventory(domain, revision, target, inventory, development_same_target=True)
            )
        fingerprints[backend] = retained._fingerprint(domain, revision, digest, inventory)
        for item in inventory:
            keys = [item['key']] if domain == 'report' else [key for key, _, _ in item['objects']]
            binding = build_artifact_binding(domain, backend, revision=revision, object_keys=keys)
            if binding['target_digest'] != digest:
                raise ValueError('Qualified storage identity changed.')
            old = original_bindings[item['id']]
            if old is not None and old != binding:
                raise ValueError('Historical artifact already has a different binding.')
            proposed[item['id']] = binding
    refreshed = _registry_rows(domain)
    if (
        _snapshot(domain, refreshed, targets) != before
        or {row.id: row.storage_binding for row in refreshed} != original_bindings
    ):
        raise ValueError('Historical storage estate changed during qualification.')
    latest_authority = _locked_authority(domain, transition_id, expected_epoch)
    if (latest_authority.requested_backend, latest_authority.requested_revision) != requested:
        raise ValueError('Requested backend changed during qualification.')
    _recheck_binding_targets(domain, identities, requested, requested_digest, development_retained_reader)
    for row in refreshed:
        row.storage_binding = proposed[row.id]
    receipt = {
        'domain': domain,
        'transition_id': transition_id,
        'epoch': expected_epoch,
        'reference_count': len(refreshed),
        'verified_objects': counts,
        'estate_fingerprints': fingerprints,
        'requested_backend': requested[0],
        'requested_revision': requested[1],
        'requested_target_digest': requested_digest,
        'outcome': 'historical_bindings_staged',
        **({'historical_report_verification': 'same_target_key_size_readback'} if development_same_target else {}),
        **(
            {'historical_report_verification': 'legacy_read_only_key_size_readback'}
            if development_retained_reader
            else {}
        ),
    }
    feedback = stage_operational_activity(
        user_id=actor_id,
        event_type=f'{domain}_storage_transition',
        status='info',
        title='Historical Storage Bindings Staged',
        message='Qualified historical references staged for committed readers. Active backend unchanged.',
        metadata=receipt,
    )
    return receipt, feedback
