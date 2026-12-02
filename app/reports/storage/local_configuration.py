"""DEV Report Local configuration, using the existing PostgreSQL Local profile."""

from datetime import UTC, datetime
from pathlib import Path
from shutil import disk_usage
from typing import Any
from uuid import uuid4

from flask import current_app

from app.artifact_storage.artifact_binding import build_artifact_binding, require_exact_binding
from app.artifact_storage.binding_migration import _read_local_digest, _registry_rows
from app.artifact_storage.local_profile import (
    CommittedLocalStorage, _canonical_root, _roots_overlap, _verify_local, local_profile_digest,
)
from app.artifact_storage.local_reconciliation import _copy_verified_object
from app.artifact_storage.retained_readers import _report_inventory
from app.artifact_storage.runtime_lock import development_report_storage, require_exclusive_runtime_lock
from app.artifact_storage.service import resolve_app_path
from app.extensions.db import db
from app.models.storage_runtime import StorageLocalProfile
from app.platform_operations.notifications.service import stage_operational_activity
from app.reports.storage.local import report_local_root


def validate_local_directory_boundary(value: str) -> Path:
    """Check the built-in storage boundary without creating a directory."""
    try:
        if not isinstance(value, str) or not value or len(value) > 1024:
            raise ValueError('Invalid storage directory.')
        root = Path(value)
        instance = _canonical_root(Path(current_app.instance_path).resolve(strict=True))
        managed = instance / 'artifact-storage'
        if (
            not root.is_absolute() or root.resolve() != root
            or managed.resolve() != managed or managed not in root.parents
            or root.relative_to(managed).parts[0] in {'archive', 'archives'}
        ):
            raise ValueError('Storage directory is outside the managed Report boundary.')
        # Reject existing nested filesystem mounts and non-directory parents
        # before mkdir. The instance volume itself is the deployment boundary.
        for parent in (root, *root.parents):
            if parent == instance:
                break
            if parent.exists() and (
                not parent.is_dir() or parent.is_mount()
                or parent.stat().st_dev != instance.stat().st_dev
            ):
                raise ValueError('Storage directory is not on the managed filesystem.')
        return root
    except OSError as exc:
        raise ReportLocalRelocationError('report_local_destination_unavailable') from exc
    except (ValueError, RuntimeError) as exc:
        raise ReportLocalRelocationError('report_local_destination_unmanaged') from exc


def prepare_local_directory(value: str) -> Path:
    """Recheck the boundary in the worker before creating a dedicated root."""
    root = validate_local_directory_boundary(value)
    instance = Path(current_app.instance_path).resolve(strict=True)
    try:
        peer = db.session.get(StorageLocalProfile, 'archive')
        if peer is not None and _roots_overlap(root, Path(peer.root_dir)):
            raise ValueError('Report and Archive storage directories overlap.')
        legacy_archive = resolve_app_path(current_app.config.get('ARCHIVE_LOCAL_STORAGE_DIR'), instance)
        if peer is None and (root == legacy_archive or root in legacy_archive.parents):
            raise ValueError('Report storage cannot contain the Archive storage root.')
        if peer is None and any(_roots_overlap(root, legacy_archive / name) for name in ('archive', 'archives')):
            raise ValueError('Report and Archive storage directories overlap.')
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        return _canonical_root(root)
    except OSError as exc:
        raise ReportLocalRelocationError('report_local_destination_unavailable') from exc
    except (ValueError, RuntimeError) as exc:
        raise ReportLocalRelocationError('report_local_destination_unmanaged') from exc


class ReportLocalRelocationError(ValueError):
    """Bounded, non-secret preflight failure for the Report configuration job."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _preflight_local_relocation(
    source: CommittedLocalStorage, target: CommittedLocalStorage, inventory: list[dict[str, Any]],
) -> dict[str, str]:
    """Qualify every registered source and destination before any artifact copy.

    Matching destination copies can be reused. Free space is a preflight
    estimate, not a reservation; the actual copy and commit remain guarded.
    """
    if not inventory:
        return {}
    if source.root_dir.samefile(target.root_dir):
        raise ReportLocalRelocationError('report_local_relocation_conflict')
    digests: dict[str, str] = {}
    required = 0
    target_device = target.root_dir.stat().st_dev
    for item in inventory:
        key, size = item['key'], item['size']
        try:
            original = source.build_download_path(key)
            digest = _read_local_digest(source, key, size)
        except (OSError, ValueError) as exc:
            raise ReportLocalRelocationError('report_local_relocation_source') from exc
        if key in digests or target.root_dir in original.parents:
            raise ReportLocalRelocationError('report_local_relocation_conflict')
        try:
            destination = target.build_download_path(key)
            parent = destination.parent
            while not parent.exists():
                parent = parent.parent
            if not parent.is_dir() or parent.stat().st_dev != target_device:
                raise ValueError('Destination filesystem differs.')
            if destination.exists():
                if (destination.stat().st_nlink != 1 or original.samefile(destination)
                        or _read_local_digest(target, key, size) != digest):
                    raise ValueError('Destination content differs.')
            else:
                required += size
        except (OSError, ValueError) as exc:
            raise ReportLocalRelocationError('report_local_relocation_conflict') from exc
        digests[key] = digest
    if required > disk_usage(target.root_dir).free:
        raise ReportLocalRelocationError('report_local_relocation_capacity')
    return digests


def stage_development_local_path(value: str, *, actor_id: int, committed: bool) -> StorageLocalProfile:
    """Verify and persist a Local root; keep existing registered files readable."""
    require_exclusive_runtime_lock('report')
    if not development_report_storage():
        raise ValueError('Development Local configuration is required.')
    root = prepare_local_directory(value)
    profile = db.session.get(StorageLocalProfile, 'report')
    old_root = report_local_root()
    try:
        _verify_local(root)
    except (OSError, ValueError) as exc:
        raise ReportLocalRelocationError('report_local_destination_unavailable') from exc
    rows = _registry_rows('report')
    inventory = _report_inventory('', 'local', rows=rows)
    previous_revision = profile.revision if profile is not None else None
    by_id = {row.id: row for row in rows}
    if committed:
        # A relocation must not repair or silently overwrite an unqualified
        # historical identity. Validate against the current profile first.
        for item in inventory:
            require_exact_binding(
                'report', 'local', by_id[item['id']].storage_binding, object_keys=[item['key']],
            )
    if old_root == root:
        # A synthetic probe alone does not prove the retained files still exist.
        storage = CommittedLocalStorage(root)
        for item in inventory:
            try:
                _read_local_digest(storage, item['key'], item['size'])
            except (OSError, ValueError) as exc:
                raise ReportLocalRelocationError('report_local_relocation_source') from exc
    else:
        if committed:
            from app.artifact_storage.credential_repin import _require_no_pending_cleanup

            _require_no_pending_cleanup('report', rows)
        source, target = CommittedLocalStorage(old_root), CommittedLocalStorage(root)
        digests = _preflight_local_relocation(source, target, inventory)
        for item in inventory:
            _copy_verified_object(source, target, item['key'], item['size'], digests[item['key']])
    revision = profile.revision if profile is not None and old_root == root else uuid4().hex
    digest = local_profile_digest('report', revision, root)
    if profile is None:
        profile = StorageLocalProfile(domain='report', revision=revision, root_dir=str(root),
                                      verified_digest=digest, verified_at=datetime.now(UTC))
        db.session.add(profile)
    else:
        profile.revision = revision
        profile.root_dir = str(root)
        profile.verified_digest = digest
        profile.verified_at = datetime.now(UTC)
    db.session.flush()
    if committed:
        for item in inventory:
            by_id[item['id']].storage_binding = build_artifact_binding(
                'report', 'local', revision=revision, object_keys=[item['key']],
            )
    stage_operational_activity(
        user_id=actor_id, event_type='report_storage_local_qualification', status='success',
        title='Report Local Storage Verified',
        message='The configured directory passed write, read and cleanup verification.',
        metadata={'revision': revision, 'previous_revision': previous_revision,
                  'reference_count': len(inventory), 'relocated': old_root != root,
                  'qualified_bytes': sum(item['size'] for item in inventory)},
    )
    return profile
