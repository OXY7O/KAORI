"""Explicit historical S3 credential rotation with exact same-target readback.

No object is rewritten or deleted. Repin is part of the atomic selection
transaction, and the previous active generation remains in rollback custody.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from sqlalchemy import select

from app.artifact_storage import retained_readers as retained
from app.artifact_storage.artifact_binding import build_artifact_binding
from app.artifact_storage.binding_migration import _locked_authority, _registry_rows
from app.artifact_storage.committed_adapter import open_committed_s3
from app.artifact_storage.database_cutover import require_custodied_generation
from app.artifact_storage.transition_estate import bound_estate_fingerprint
from app.extensions.db import db
from app.models.archive import ArchiveArtifact
from app.platform_operations.notifications.service import stage_operational_activity


def _same_destination(domain: str, old: Any, new: Any) -> bool:
    return (
        retained._locator(old, domain) == retained._locator(new, domain)
        and old.approved_ca_bundle == new.approved_ca_bundle
    )


def _require_no_pending_cleanup(domain: str, rows: list[Any]) -> None:
    if domain == 'archive':
        for row in rows:
            metadata = row.metadata_json or {}
            if not isinstance(metadata, dict) or any(
                metadata.get(key) is not None for key in ('retained_purge_v1', 'report_source_cleanup_pending')
            ):
                raise ValueError('Pending Archive deletion must be reconciled before credential repin.')
            if row.status in {'pending', 'archiving', 'verifying', 'cleaning', 'cleanup_partial'}:
                raise ValueError('Incomplete Archive lifecycle must be reconciled before credential repin.')
    else:
        # Generated Report cleanup holds shared ownership of both domains.
        # Our Report exclusive drain prevents a new source-deletion receipt.
        records = db.session.execute(
            select(ArchiveArtifact.status, ArchiveArtifact.metadata_json)
            .where(
                ArchiveArtifact.domain == 'generated_report',
                ArchiveArtifact.purged_at.is_(None),
            )
            .limit(retained._MAX_ROWS + 1)
        ).all()
        if len(records) > retained._MAX_ROWS or any(
            status in {'pending', 'archiving', 'verifying', 'cleaning', 'cleanup_partial'}
            or not isinstance(metadata or {}, dict)
            or (metadata or {}).get('report_source_cleanup_pending') is not None
            for status, metadata in records
        ):
            raise ValueError('Incomplete Generated Report cleanup must be reconciled before credential repin.')


def _repin_objects(domain: str, old: Any, row: Any) -> list[tuple[str, int, str | None]]:
    if domain == 'report':
        items = retained._report_inventory(old.prefix, 's3', rows=[row])
        if len(items) != 1:
            raise ValueError('Retained Report URI differs.')
        return [(items[0]['key'], items[0]['size'], None)]
    else:
        items = retained._archive_inventory(retained._locator(old, domain), old.prefix, rows=[row])
        if len(items) != 1:
            raise ValueError('Retained Archive locator differs.')
        return items[0]['objects']


def stage_historical_credential_repin(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    from_revision: str,
    to_revision: str,
    expected_estate: str,
    actor_id: int,
) -> dict[str, Any]:
    """Rebind exact retained readers only in the requested same-target switch.

    Both immutable generations must remain usable throughout the proof.
    Report size-only historical rows get a fresh old/new full-content
    comparison; Archive rows also require their persisted checksums.
    Caller owns the exclusive drain and must commit selection and repin
    together, or roll back all staged bindings on failure.
    """
    authority = _locked_authority(domain, transition_id, expected_epoch)
    if (
        authority.active_source != 'committed'
        or authority.requested_backend != 's3'
        or authority.requested_revision != to_revision
        or from_revision == to_revision
    ):
        raise ValueError('Historical credential repin requires an explicit committed S3 transition.')
    old = require_custodied_generation(domain, from_revision)
    new = require_custodied_generation(domain, to_revision)
    if not _same_destination(domain, old, new):
        raise ValueError('Credential repin cannot change destination or TLS trust.')
    old_digest, new_digest = old.approved_target_digest, new.approved_target_digest
    if bound_estate_fingerprint(domain) != expected_estate:
        raise ValueError('Retained estate changed before credential repin.')
    rows = _registry_rows(domain)
    _require_no_pending_cleanup(domain, rows)
    proposed: dict[Any, dict[str, Any]] = {}
    original_bindings = {row.id: deepcopy(row.storage_binding) for row in rows}
    object_count = 0
    with TemporaryDirectory(prefix='kaori-s3-credential-repin-') as directory:
        root = Path(directory)
        with (
            open_committed_s3(
                domain,
                from_revision,
                cache_root=root / 'old',
                expected_digest=old_digest,
            ) as old_reader,
            open_committed_s3(
                domain,
                to_revision,
                cache_root=root / 'new',
                expected_digest=new_digest,
            ) as new_reader,
        ):
            for row in rows:
                binding = row.storage_binding
                if not isinstance(binding, dict):
                    raise ValueError('Retained artifact binding is missing.')
                if binding.get('backend') != 's3' or binding.get('revision') != from_revision:
                    continue
                objects = _repin_objects(domain, old, row)
                keys = [key for key, _, _ in objects]
                if binding != build_artifact_binding(domain, 's3', revision=from_revision, object_keys=keys):
                    raise ValueError('Old retained binding differs.')
                for key, size, checksum in objects:
                    object_count += 1
                    if object_count > retained._MAX_OBJECTS:
                        raise ValueError('Historical credential repin exceeds bounded qualification.')
                    before = retained._read_digest(old_reader, key, size)
                    after = retained._read_digest(new_reader, key, size)
                    if before != after or (checksum is not None and before != checksum):
                        raise ValueError('Historical credential readback differs.')
                proposed[row.id] = build_artifact_binding(
                    domain,
                    's3',
                    revision=to_revision,
                    object_keys=keys,
                )
    fresh = _locked_authority(domain, transition_id, expected_epoch)
    old = require_custodied_generation(domain, from_revision)
    new = require_custodied_generation(domain, to_revision)
    if (
        fresh.active_source != 'committed'
        or fresh.requested_backend != 's3'
        or fresh.requested_revision != to_revision
        or (old.approved_target_digest, new.approved_target_digest) != (old_digest, new_digest)
        or not _same_destination(domain, old, new)
        or bound_estate_fingerprint(domain) != expected_estate
    ):
        raise ValueError('Credential repin authority changed.')
    refreshed = _registry_rows(domain)
    _require_no_pending_cleanup(domain, refreshed)
    if {row.id: row.storage_binding for row in refreshed} != original_bindings:
        raise ValueError('Historical bindings changed during credential repin.')
    for row in refreshed:
        if row.id in proposed:
            row.storage_binding = proposed[row.id]
    db.session.flush()
    fingerprint = bound_estate_fingerprint(domain)
    receipt = {
        'domain': domain,
        'transition_id': transition_id,
        'epoch': expected_epoch,
        'from_revision': from_revision,
        'to_revision': to_revision,
        'from_target_digest': old_digest,
        'to_target_digest': new_digest,
        'previous_estate_fingerprint': expected_estate,
        'estate_fingerprint': fingerprint,
        'references': len(proposed),
        'verified_objects': object_count,
        'outcome': 'historical_credential_repin_staged',
    }
    stage_operational_activity(
        user_id=actor_id,
        event_type=f'{domain}_storage_credential_repin',
        status='success',
        title='Historical Storage Readers Requalified',
        message='Exact retained objects verified with both credential generations. Old credential custody preserved.',
        metadata=receipt,
    )
    return receipt
