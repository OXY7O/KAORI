"""Requested-target qualification under the exact durable drain fence.

This is a transition receipt, never active readiness or worker convergence.
No route, worker dispatch or activation is authorized by this primitive.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from app.artifact_storage.binding_migration import _locked_authority
from app.artifact_storage.committed_adapter import open_committed_s3
from app.artifact_storage.database_cutover import require_custodied_generation
from app.artifact_storage.local_profile import _verify_local, require_local_profile
from app.artifact_storage.transition_estate import bound_estate_fingerprint
from app.models.storage_runtime import StorageRuntimeAuthority
from app.platform_operations.notifications.service import stage_operational_activity

_MAX_PROOF_AGE = timedelta(minutes=5)


def _target(domain: str, row: StorageRuntimeAuthority) -> tuple[str, str, str]:
    if row.requested_backend == 'local' and row.requested_revision is None:
        profile = require_local_profile(domain)
        return 'local', profile.revision, profile.verified_digest
    if row.requested_backend == 's3' and row.requested_revision is not None:
        candidate = require_custodied_generation(domain, row.requested_revision)
        return 's3', candidate.revision, candidate.approved_target_digest
    raise ValueError('Requested storage target is unqualified.')


def _identity(domain: str, transition_id: str, epoch: int, target: tuple[str, str, str]) -> dict[str, Any]:
    backend, revision, digest = target
    fields = {
        'schema_version': 1,
        'domain': domain,
        'transition_id': transition_id,
        'epoch': epoch,
        'backend': backend,
        'revision': revision,
        'target_digest': digest,
    }
    fingerprint = hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return {**fields, 'fingerprint': fingerprint}


def _probe(domain: str, target: tuple[str, str, str]) -> None:
    backend, revision, digest = target
    if backend == 'local':
        profile = require_local_profile(domain)
        if (profile.revision, profile.verified_digest) != (revision, digest):
            raise ValueError('Requested Local profile changed.')
        _verify_local(Path(profile.root_dir))
        return
    with TemporaryDirectory(prefix='kaori-transition-storage-') as directory:
        root = Path(directory)
        with open_committed_s3(
            domain,
            revision,
            cache_root=root / 'cache',
            expected_digest=digest,
            writable=True,
        ) as storage:
            if domain == 'report':
                from app.reports.storage.service import verify_report_storage_backend

                result = verify_report_storage_backend(
                    storage,
                    's3',
                    publish_readiness=False,
                    require_readback=True,
                )
                if not all(result.get(key) is True for key in ('verified', 'readback_verified', 'cleanup_confirmed')):
                    raise RuntimeError('Requested Report target proof is incomplete.')
            else:
                from app.platform_operations.data_lifecycle.storage_candidate import verify_archive_synthetic_backend

                verify_archive_synthetic_backend(storage, root)


def stage_requested_target_readiness(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Perform fresh synthetic proof and stage receipt/audit in caller transaction.

    Caller must retain exclusive ownership and rollback on any error. This
    receipt is not a worker or recovery admission, and does not select a backend.
    """
    row = _locked_authority(domain, transition_id, expected_epoch)
    if row.target_readiness is not None:
        raise ValueError('Existing transition proof must be explicitly renewed by the coordinator.')
    target = _target(domain, row)
    estate = bound_estate_fingerprint(domain)
    _probe(domain, target)
    row = _locked_authority(domain, transition_id, expected_epoch)
    if _target(domain, row) != target or row.target_readiness is not None or bound_estate_fingerprint(domain) != estate:
        raise ValueError('Requested storage authority changed during verification.')
    receipt = {
        **_identity(domain, transition_id, expected_epoch, target),
        'estate_fingerprint': estate,
        'verified_at': datetime.now(UTC).isoformat(),
        'write_readback_cleanup_verified': True,
    }
    row.target_readiness = receipt
    feedback = stage_operational_activity(
        user_id=actor_id,
        event_type=f'{domain}_storage_transition',
        status='success',
        title='Requested Storage Target Qualified',
        message='Synthetic write, readback and cleanup verified. Active runtime unchanged.',
        metadata=receipt,
    )
    return receipt, feedback


def require_requested_target_readiness(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
) -> dict[str, Any]:
    """Validate a fresh persisted exact transition receipt, not supplied proof."""
    row = _locked_authority(domain, transition_id, expected_epoch)
    identity = _identity(domain, transition_id, expected_epoch, _target(domain, row))
    receipt = row.target_readiness
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {*identity, 'verified_at', 'write_readback_cleanup_verified', 'estate_fingerprint'}
        or any(type(receipt[key]) is not type(value) or receipt[key] != value for key, value in identity.items())
        or receipt['write_readback_cleanup_verified'] is not True
        or receipt['estate_fingerprint'] != bound_estate_fingerprint(domain)
        or not isinstance(receipt['verified_at'], str)
    ):
        raise ValueError('Requested storage target readiness is unqualified.')
    try:
        checked = datetime.fromisoformat(receipt['verified_at'])
        age = datetime.now(UTC) - checked
    except (TypeError, ValueError) as exc:
        raise ValueError('Requested storage target proof timestamp is unqualified.') from exc
    if not timedelta(0) <= age <= _MAX_PROOF_AGE:
        raise ValueError('Requested storage target proof is stale.')
    return dict(receipt)
