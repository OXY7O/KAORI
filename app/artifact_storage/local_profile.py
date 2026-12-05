"""Qualification of an existing managed Local root without changing its location.

The stored profile is independent of ENV after qualification. This internal
primitive is not an activation endpoint and does not move historical files.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from flask import current_app
from sqlalchemy import select

from app.artifact_storage.committed_adapter import require_scoped_key
from app.artifact_storage.local import LocalArtifactStorage
from app.artifact_storage.runtime_lock import require_exclusive_runtime_lock
from app.artifact_storage.service import resolve_app_path
from app.extensions.db import db
from app.models.storage_runtime import StorageLocalProfile, StorageRuntimeAuthority
from app.platform_operations.notifications.service import stage_operational_activity


def _canonical_root(value: str | Path) -> Path:
    path = Path(value)
    if not path.is_absolute() or path == Path('/') or path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError('Managed Local root is unqualified.')
    if len(str(path)) > 1024:
        raise ValueError('Managed Local root is unqualified.')
    return path


def validate_managed_local_directory(value: str, *, domain: str) -> Path:
    """Validate the shared managed filesystem boundary without creating a directory."""
    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    peer_names = {'archive', 'archives'} if domain == 'report' else {'report', 'reports'}
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ValueError('Invalid storage directory.')
    root = Path(value)
    instance = _canonical_root(Path(current_app.instance_path).resolve(strict=True))
    managed = instance / 'artifact-storage'
    if (
        not root.is_absolute()
        or root.resolve() != root
        or managed.resolve() != managed
        or managed not in root.parents
        or root.relative_to(managed).parts[0] in peer_names
    ):
        raise ValueError('Storage directory is outside the managed storage boundary.')
    # Reject existing nested filesystem mounts and non-directory parents
    # before mkdir. The instance volume itself is the deployment boundary.
    for parent in (root, *root.parents):
        if parent == instance:
            break
        if parent.exists() and (
            not parent.is_dir() or parent.is_mount() or parent.stat().st_dev != instance.stat().st_dev
        ):
            raise ValueError('Storage directory is not on the managed filesystem.')
    return root


def _roots_overlap(first: Path, second: Path) -> bool:
    """Reject equal/nested paths, including existing filesystem aliases."""
    first, second = first.resolve(), second.resolve()
    if first == second or first in second.parents or second in first.parents:
        return True
    # Path equality alone cannot identify bind mounts of the same directory.
    # Compare each root against the other's ancestors; shared parents alone
    # are legitimate. Missing legacy paths still undergo lexical comparison.
    for root, other in ((first, second), (second, first)):
        for candidate in (other, *other.parents):
            try:
                if root.samefile(candidate):
                    return True
            except FileNotFoundError:
                continue
    return False


def local_profile_digest(domain: str, revision: str, root: Path) -> str:
    if domain not in {'report', 'archive'} or not re.fullmatch(r'[a-f0-9]{32}', revision):
        raise ValueError('Unqualified Local profile identity.')
    return hashlib.sha256(
        json.dumps(
            ['local-v1', domain, revision, str(root)],
            separators=(',', ':'),
        ).encode()
    ).hexdigest()


class CommittedLocalStorage(LocalArtifactStorage):
    """Reuse Local adapter while rejecting ambiguous object keys."""

    def _resolve_object_key(self, object_key: str) -> Path:
        require_scoped_key(object_key, '')
        root = _canonical_root(self.root_dir)
        path = root / object_key
        # Never follow a symlink to a different object, even inside the root.
        if path.resolve() != path:
            raise ValueError('Committed Local object path is unqualified.')
        return super()._resolve_object_key(object_key)


def require_local_profile(domain: str) -> StorageLocalProfile:
    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    row = db.session.scalars(
        select(StorageLocalProfile)
        .where(
            StorageLocalProfile.domain == domain,
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None or row.verified_digest != local_profile_digest(
        domain,
        row.revision,
        _canonical_root(row.root_dir),
    ):
        raise ValueError('Committed Local profile is unqualified.')
    return row


def _verify_local(root: Path) -> None:
    # Use an isolated private directory under the actual destination filesystem.
    # Never delete or overwrite any existing artifact or create a new root.
    with TemporaryDirectory(prefix='.kaori-local-qualification-', dir=root) as target:
        storage = CommittedLocalStorage(Path(target))
        with TemporaryDirectory(prefix='kaori-local-source-') as source_dir:
            source = Path(source_dir) / 'probe'
            payload = uuid4().hex.encode('ascii')
            source.write_bytes(payload)
            stored = storage.save_file(source, 'probe')
            if (
                not storage.exists(stored.object_key)
                or storage.stat(stored.object_key).size_bytes != len(payload)
                or storage.build_download_path(stored.object_key).read_bytes() != payload
            ):
                raise ValueError('Local storage content qualification failed.')
            storage.delete(stored.object_key)
            if storage.exists(stored.object_key):
                raise ValueError('Local storage cleanup qualification failed.')


def stage_managed_local_profile(
    domain: str,
    *,
    actor_id: int,
    managed_only: bool = False,
) -> tuple[StorageLocalProfile, dict[str, Any]]:
    """Stage a verified existing root and audit in the caller's transaction.

    Require exclusive ownership and preserve the deployment-managed location.
    The first migration cannot choose arbitrary paths or relocate artifacts.
    A previously qualified root cannot be silently replaced.
    """
    require_exclusive_runtime_lock(domain)
    if domain not in {'report', 'archive'}:
        raise ValueError('Unsupported storage domain.')
    if managed_only:
        # First committed Local target has no historical Local references.
        # Choose a fixed root independent of retired deployment selectors.
        parent = _canonical_root(Path(current_app.instance_path).resolve(strict=True)) / 'artifact-storage'
        root = parent / domain
        if parent.resolve() != parent or root.resolve() != root:
            raise ValueError('Managed Local destination is not canonical.')
    else:
        root = _canonical_root(
            resolve_app_path(
                current_app.config.get(f'{domain.upper()}_LOCAL_STORAGE_DIR'),
                Path(current_app.instance_path),
            )
        )
    peer = 'archive' if domain == 'report' else 'report'
    peer_profile = db.session.get(StorageLocalProfile, peer, populate_existing=True)
    peer_authority = db.session.get(StorageRuntimeAuthority, peer, populate_existing=True) if managed_only else None
    peer_committed = peer_authority is not None and peer_authority.active_source == 'committed'
    # A peer still on legacy authority may own historical files at its old
    # root, even when its current backend is S3. Do not bypass that boundary.
    peer_roots = (
        []
        if peer_committed
        else [
            resolve_app_path(
                current_app.config.get(f'{peer.upper()}_LOCAL_STORAGE_DIR'),
                Path(current_app.instance_path),
            )
        ]
    )
    if peer_profile is not None:
        peer_roots.append(_canonical_root(peer_profile.root_dir))
    if managed_only and peer_authority is not None and peer_committed and peer_profile is None:
        from app.models.archive import ArchiveArtifact
        from app.models.report import Report

        local_refs = (
            select(Report.id).where(Report.file_path.like('local:%'))
            if peer == 'report'
            else select(ArchiveArtifact.id).where(
                ArchiveArtifact.storage_backend == 'local', ArchiveArtifact.purged_at.is_(None)
            )
        )
        if db.session.execute(local_refs.limit(1)).first() is not None or peer_authority.active_backend == 'local':
            raise ValueError('Peer historical Local profile is missing.')
    if any(_roots_overlap(root, other) for other in peer_roots):
        raise ValueError('Managed Local storage roots overlap; explicit relocation qualification is required.')
    row = db.session.scalars(
        select(StorageLocalProfile)
        .where(
            StorageLocalProfile.domain == domain,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is not None:
        if row.root_dir != str(root) or row.verified_digest != local_profile_digest(domain, row.revision, root):
            raise ValueError('Local root relocation requires a separate recovery workflow.')
        revision = row.revision
    else:
        revision = uuid4().hex
    if managed_only:
        root.parent.mkdir(mode=0o700, exist_ok=True)
        root.mkdir(mode=0o700, exist_ok=True)
        _canonical_root(root)
        if any(_roots_overlap(root, other) for other in peer_roots):
            raise ValueError('Managed Local storage roots overlap.')
    _verify_local(root)
    now = datetime.now(UTC)
    if row is None:
        row = StorageLocalProfile(
            domain=domain,
            revision=revision,
            root_dir=str(root),
            verified_digest=local_profile_digest(domain, revision, root),
            verified_at=now,
        )
        db.session.add(row)
    else:
        row.verified_at = now
    feedback = stage_operational_activity(
        user_id=actor_id,
        event_type=f'{domain}_storage_local_qualification',
        status='success',
        title='Managed Local Storage Qualified',
        message='Existing managed Local root passed synthetic write, readback and cleanup. Active backend unchanged.',
        metadata={'domain': domain, 'revision': revision, 'outcome': 'local_qualified'},
    )
    return row, feedback


def stage_configured_local_profile(
    domain: str,
    value: str,
    *,
    actor_id: int,
    fresh_bootstrap: bool = False,
) -> StorageLocalProfile:
    """Verify and stage the managed destination without moving existing artifacts."""
    require_exclusive_runtime_lock('report')
    require_exclusive_runtime_lock('archive')
    root = validate_managed_local_directory(value, domain=domain)
    peer = 'archive' if domain == 'report' else 'report'
    instance = Path(current_app.instance_path).resolve(strict=True)
    peer_profile = db.session.get(StorageLocalProfile, peer, populate_existing=True)
    peer_roots = [instance / 'artifact-storage' / peer]
    if peer_profile is not None:
        peer_roots.append(_canonical_root(peer_profile.root_dir))
    # Fresh paired bootstrap has already proven both domains virgin; it
    # cannot adopt an ENV path, even if a stale selector is present.
    if fresh_bootstrap:
        if root != instance / 'artifact-storage' / domain or (root.exists() and any(root.iterdir())):
            raise ValueError('Fresh Local storage must use an empty managed domain directory.')
        if db.session.get(StorageLocalProfile, domain) is not None:
            raise ValueError('Fresh Local storage profile already exists.')
    else:
        # An unconfigured legacy peer still owns its declared directory.
        peer_authority = db.session.get(StorageRuntimeAuthority, peer, populate_existing=True)
        if peer_authority is None or peer_authority.active_source != 'committed':
            previous_peer_root = current_app.config.get(f'{peer.upper()}_LOCAL_STORAGE_DIR')
            if previous_peer_root:
                peer_roots.append(resolve_app_path(previous_peer_root, instance))
    if any(_roots_overlap(root, other) for other in peer_roots):
        raise ValueError('Report and Archive storage directories overlap.')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = _canonical_root(validate_managed_local_directory(str(root), domain=domain))
    if any(_roots_overlap(root, other) for other in peer_roots):
        raise ValueError('Report and Archive storage directories overlap.')
    _verify_local(root)
    row = db.session.get(StorageLocalProfile, domain, with_for_update=True, populate_existing=True)
    if row is not None and row.verified_digest != local_profile_digest(domain, row.revision, Path(row.root_dir)):
        raise ValueError('Previous Local profile identity is unqualified.')
    revision = row.revision if row is not None and row.root_dir == str(root) else uuid4().hex
    digest = local_profile_digest(domain, revision, root)
    if row is None:
        row = StorageLocalProfile(
            domain=domain, revision=revision, root_dir=str(root), verified_digest=digest, verified_at=datetime.now(UTC)
        )
        db.session.add(row)
    else:
        row.revision, row.root_dir, row.verified_digest = revision, str(root), digest
        row.verified_at = datetime.now(UTC)
    stage_operational_activity(
        user_id=actor_id,
        event_type=f'{domain}_storage_local_qualification',
        status='success',
        title='Local Storage Verified',
        message='Managed directory passed write, readback and cleanup verification.',
        metadata={'domain': domain, 'revision': revision, 'outcome': 'local_qualified'},
    )
    return row
