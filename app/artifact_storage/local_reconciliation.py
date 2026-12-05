"""Paired legacy Local root reconciliation under both durable runtime fences.

Copy only registry-owned artifacts into independent deployment-managed roots.
Keep all original files and immutable manifests. No public dispatch or deployment
activation; callers must establish operator authorization and drained processes.
"""

from __future__ import annotations

import hashlib
import os
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from flask import current_app

from app.artifact_storage import retained_readers as retained
from app.artifact_storage.binding_migration import (
    _locked_authority,
    _read_local_digest,
    _registry_rows,
    stage_initial_artifact_bindings,
)
from app.artifact_storage.local_profile import (
    CommittedLocalStorage,
    _canonical_root,
    _roots_overlap,
    _verify_local,
    local_profile_digest,
)
from app.artifact_storage.runtime_lock import require_exclusive_runtime_lock, storage_runtime_pair_lock
from app.artifact_storage.service import resolve_app_path
from app.artifact_storage.transition_intent import require_transition_quiescence, stage_transition_intent
from app.artifact_storage.transition_readiness import (
    require_requested_target_readiness,
    stage_requested_target_readiness,
)
from app.extensions.db import db
from app.models.storage_runtime import StorageLocalProfile
from app.platform_operations.notifications.service import stage_operational_activity

_DOMAINS = ('archive', 'report')


def _managed_roots() -> dict[str, Path]:
    instance = _canonical_root(Path(current_app.instance_path).resolve(strict=True))
    parent = instance / 'artifact-storage'
    for path in (parent, *(parent / domain for domain in _DOMAINS)):
        if path.resolve() != path:
            raise ValueError('Managed relocation path is not canonical.')
        path.mkdir(mode=0o700, exist_ok=True)
        _canonical_root(path)
    roots = {domain: parent / domain for domain in _DOMAINS}
    if _roots_overlap(roots['report'], roots['archive']):
        raise ValueError('Managed relocation roots overlap.')
    return roots


def _copy_verified_object(
    source: CommittedLocalStorage,
    target: CommittedLocalStorage,
    key: str,
    size: int,
    expected_checksum: str | None,
) -> str:
    """Publish a complete private copy without replacing any existing object."""
    original = source.build_download_path(key)
    destination = target.build_download_path(key)
    digest = _read_local_digest(source, key, size)
    if expected_checksum is not None and digest != expected_checksum:
        raise ValueError('Legacy Local checksum differs.')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if target.build_download_path(key) != destination:
        raise ValueError('Relocation destination changed.')
    if not destination.exists():
        with TemporaryDirectory(prefix='.kaori-relocate-', dir=destination.parent) as directory:
            temporary = Path(directory) / 'payload'
            copied = hashlib.sha256()
            count = 0
            with original.open('rb') as reader, temporary.open('xb') as writer:
                for chunk in iter(lambda: reader.read(1024 * 1024), b''):
                    count += len(chunk)
                    if count > size:
                        raise ValueError('Legacy Local object changed during copy.')
                    copied.update(chunk)
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            if count != size or copied.hexdigest() != digest:
                raise ValueError('Legacy Local object changed during copy.')
            # Atomic no-replace publication on the same destination filesystem.
            try:
                os.link(temporary, destination)
            except FileExistsError:
                pass
    # Sync the directory chain so a committed database pointer never relies on
    # a directory entry that has not been flushed to the managed filesystem.
    for directory in (destination.parent, *destination.parent.parents):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if directory == target.root_dir.parent.parent:
            break
    if (
        destination.stat().st_nlink != 1
        or original.samefile(destination)
        or (_read_local_digest(target, key, size) != digest or _read_local_digest(source, key, size) != digest)
    ):
        raise ValueError('Relocated Local copy differs or aliases its source.')
    return digest


def _copy_pair_estate(
    rows: dict[str, list[Any]], legacy_roots: dict[str, Path], roots: dict[str, Path]
) -> int:
    inventory: dict[str, list[dict[str, Any]]] = {}
    objects: list[tuple[str, str, int, str | None]] = []
    for domain in _DOMAINS:
        if any(row.storage_binding is not None for row in rows[domain]):
            raise ValueError('Existing historical bindings require separate recovery.')
        if domain == 'report':
            inventory[domain] = retained._report_inventory('', 'local', rows=rows[domain])
            objects.extend((domain, item['key'], item['size'], None) for item in inventory[domain])
        else:
            for row in rows[domain]:
                metadata = row.metadata_json or {}
                if not isinstance(metadata, dict) or any(
                    metadata.get(key) is not None
                    for key in ('retained_purge_v1', 'report_source_cleanup_pending', 'legacy_local_storage_locator')
                ):
                    raise ValueError('Pending Archive lifecycle evidence requires reconciliation first.')
            inventory[domain] = retained._archive_inventory(
                {'profile_name': domain, 'backend': 'local', 'local_root': str(legacy_roots[domain])},
                '',
                'local',
                rows=[row for row in rows[domain] if row.storage_backend == 'local'],
            )
            objects.extend(
                (domain, key, size, checksum) for item in inventory[domain] for key, size, checksum in item['objects']
            )
    if len(objects) > retained._MAX_OBJECTS:
        raise ValueError('Paired Local estate exceeds bounded qualification.')
    source_identities = set()
    for domain, key, size, checksum in objects:
        source = CommittedLocalStorage(_canonical_root(legacy_roots[domain]))
        path = source.build_download_path(key)
        if any(path == root or root in path.parents for root in roots.values()):
            raise ValueError('Legacy source overlaps the new managed namespace.')
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        if identity in source_identities:
            raise ValueError('Multiple Local references alias a single source object.')
        source_identities.add(identity)
        _copy_verified_object(source, CommittedLocalStorage(roots[domain]), key, size, checksum)
    return len(objects)


def _stage_pair(
    tokens: dict[str, str],
    epochs: dict[str, int],
    retained_revisions: dict[str, str | None],
    *,
    actor_id: int,
) -> dict[str, Any]:
    for domain in _DOMAINS:
        require_exclusive_runtime_lock(domain)
        state = _locked_authority(domain, tokens[domain], epochs[domain])
        if (
            state.active_source != 'legacy'
            or state.requested_backend != 'local'
            or state.active_receipt is not None
            or state.target_readiness is not None
            or db.session.get(StorageLocalProfile, domain, populate_existing=True) is not None
        ):
            raise ValueError('Paired Local reconciliation requires unprepared legacy drains.')
    legacy_roots = {
        domain: resolve_app_path(
            current_app.config.get(f'{domain.upper()}_LOCAL_STORAGE_DIR'),
            Path(current_app.instance_path),
        )
        for domain in _DOMAINS
    }
    if not _roots_overlap(legacy_roots['archive'], legacy_roots['report']):
        raise ValueError('Paired reconciliation requires overlapping legacy roots.')
    roots = _managed_roots()
    rows = {domain: _registry_rows(domain) for domain in _DOMAINS}
    object_count = _copy_pair_estate(rows, legacy_roots, roots)

    for domain in _DOMAINS:
        root = roots[domain]
        _verify_local(root)
        revision = uuid4().hex
        db.session.add(
            StorageLocalProfile(
                domain=domain,
                revision=revision,
                root_dir=str(root),
                verified_digest=local_profile_digest(domain, revision, root),
                verified_at=datetime.now(UTC),
            )
        )
    # Preserve the original locator as historical evidence; never rewrite the
    # stored manifest or its checksum. The registry points to the verified copy.
    for row in rows['archive']:
        if row.storage_backend == 'local':
            metadata = dict(row.metadata_json or {})
            old_locator = deepcopy(metadata['storage_locator'])
            metadata['legacy_local_storage_locator'] = old_locator
            metadata['storage_locator'] = {**old_locator, 'local_root': str(roots['archive'])}
            row.metadata_json = metadata
    db.session.flush()
    receipts = {}
    for domain in _DOMAINS:
        binding, _ = stage_initial_artifact_bindings(
            domain,
            transition_id=tokens[domain],
            expected_epoch=epochs[domain],
            retained_s3_revision=retained_revisions[domain],
            actor_id=actor_id,
            relocation_source=legacy_roots[domain],
        )
        db.session.flush()
        stage_requested_target_readiness(
            domain,
            transition_id=tokens[domain],
            expected_epoch=epochs[domain],
            actor_id=actor_id,
        )
        receipts[domain] = binding
    db.session.flush()
    for domain in _DOMAINS:
        require_requested_target_readiness(domain, transition_id=tokens[domain], expected_epoch=epochs[domain])
    stage_operational_activity(
        user_id=actor_id,
        event_type='storage_local_reconciliation',
        status='success',
        title='Independent Local Copies Qualified',
        message='Both managed roots and all retained references verified. Original files remain untouched.',
        metadata={'transition_ids': tokens, 'epochs': epochs, 'verified_objects': object_count},
    )
    return {'outcome': 'prepared_not_activated', 'transition_ids': tokens, 'epochs': epochs, 'bindings': receipts}


def _require_pair_arguments(epochs: dict[str, int], retained_revisions: dict[str, str | None]) -> None:
    if set(epochs) != set(_DOMAINS) or set(retained_revisions) != set(_DOMAINS):
        raise ValueError('Exact Report and Archive transition identities are required.')
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Paired Local reconciliation requires an isolated transaction.')


def prepare_reconciled_local_pair(
    *,
    expected_epochs: dict[str, int],
    retained_revisions: dict[str, str | None],
    actor_id: int,
) -> dict[str, Any]:
    """Explicitly request Local for both domains; no implicit S3 fallback."""
    _require_pair_arguments(expected_epochs, retained_revisions)
    with storage_runtime_pair_lock():
        try:
            require_transition_quiescence()
            tokens = {
                domain: stage_transition_intent(
                    domain,
                    backend='local',
                    revision=None,
                    expected_epoch=expected_epochs[domain],
                    actor_id=actor_id,
                )[0]
                for domain in _DOMAINS
            }
            db.session.commit()
            epochs = {domain: expected_epochs[domain] + 1 for domain in _DOMAINS}
            result = _stage_pair(tokens, epochs, retained_revisions, actor_id=actor_id)
            db.session.commit()
            return result
        except Exception:
            # Both acknowledged drains survive. Sources remain intact and a
            # matching copy may be reused during explicit resume.
            db.session.rollback()
            raise


def resume_reconciled_local_pair(
    *,
    tokens: dict[str, str],
    epochs: dict[str, int],
    retained_revisions: dict[str, str | None],
    actor_id: int,
) -> dict[str, Any]:
    """Resume an unprepared interrupted pair using the exact durable tokens."""
    _require_pair_arguments(epochs, retained_revisions)
    if set(tokens) != set(_DOMAINS):
        raise ValueError('Exact paired transition tokens are required.')
    with storage_runtime_pair_lock():
        try:
            require_transition_quiescence()
            result = _stage_pair(tokens, epochs, retained_revisions, actor_id=actor_id)
            db.session.commit()
            return result
        except Exception:
            db.session.rollback()
            raise


def commit_reconciled_local_pair(
    *,
    tokens: dict[str, str],
    epochs: dict[str, int],
    actor_id: int,
) -> dict[str, Any]:
    """Commit both prepared Local selections together after external admission."""
    from app.artifact_storage.local_profile import require_local_profile
    from app.artifact_storage.transition_coordinator import _stage_prepared_selection

    _require_pair_arguments(epochs, {domain: None for domain in _DOMAINS})
    if set(tokens) != set(_DOMAINS):
        raise ValueError('Exact paired transition tokens are required.')
    with storage_runtime_pair_lock():
        try:
            require_transition_quiescence()
            roots = {}
            for domain in _DOMAINS:
                state = _locked_authority(domain, tokens[domain], epochs[domain])
                if state.active_source != 'legacy' or state.requested_backend != 'local':
                    raise ValueError('Paired Local selection requires prepared legacy drains.')
                roots[domain] = Path(require_local_profile(domain).root_dir)
            if _roots_overlap(roots['report'], roots['archive']):
                raise ValueError('Paired Local targets overlap.')
            receipts = {
                domain: _stage_prepared_selection(
                    domain,
                    transition_id=tokens[domain],
                    expected_epoch=epochs[domain],
                    actor_id=actor_id,
                )
                for domain in _DOMAINS
            }
            require_transition_quiescence()
            db.session.commit()
            return receipts
        except Exception:
            db.session.rollback()
            raise
