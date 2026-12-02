"""Initial transition preparation orchestration; no activation authority.

The caller must already have fresh operator authorization and a drained
deployment. This internal function owns its dedicated ORM transaction; no
public route, CLI or canonical worker dispatch exists yet.
"""

from __future__ import annotations

from typing import Any

from app.artifact_storage.binding_migration import _locked_authority, _registry_rows, stage_initial_artifact_bindings
from app.artifact_storage.local_profile import require_local_profile, stage_managed_local_profile
from app.artifact_storage.transition_estate import bound_estate_fingerprint
from app.artifact_storage.runtime_lock import storage_runtime_lock
from app.artifact_storage.transition_intent import stage_transition_failure, stage_transition_intent
from app.artifact_storage.transition_readiness import require_requested_target_readiness, stage_requested_target_readiness
from app.extensions.db import db


def prepare_initial_transition(
    domain: str, *, backend: str, revision: str | None, retained_s3_revision: str | None,
    expected_epoch: int, actor_id: int,
) -> dict[str, Any]:
    """Durably fence, qualify, and commit historical binding plus target proof.

    Success is prepared/draining, never activated. Any failure after the
    acknowledged intent commit is durably fenced; no automatic ENV fallback.
    An uncertain commit also leaves the persisted fence to recovery.
    """
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Storage transition requires an isolated transaction.')
    with storage_runtime_lock(domain, exclusive=True):
        try:
            token, _ = stage_transition_intent(
                domain, backend=backend, revision=revision, expected_epoch=expected_epoch, actor_id=actor_id,
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        epoch = expected_epoch + 1
        try:
            rows = _registry_rows(domain)
            if backend == 'local' or any(
                (row.file_path or '').startswith('local:') if domain == 'report' else row.storage_backend == 'local'
                for row in rows
            ):
                stage_managed_local_profile(domain, actor_id=actor_id)
                db.session.flush()
            binding, _ = stage_initial_artifact_bindings(
                domain, transition_id=token, expected_epoch=epoch,
                retained_s3_revision=retained_s3_revision, actor_id=actor_id,
            )
            db.session.flush()
            stage_requested_target_readiness(domain, transition_id=token, expected_epoch=epoch, actor_id=actor_id)
            db.session.flush()
            readiness = require_requested_target_readiness(domain, transition_id=token, expected_epoch=epoch)
            db.session.commit()
        except Exception:
            db.session.rollback()
            # If the preparation commit was ambiguous, marking failure still
            # preserves the drain fence and any bindings already committed.
            try:
                stage_transition_failure(domain, transition_id=token, expected_epoch=epoch, actor_id=actor_id)
                db.session.commit()
            except Exception:
                db.session.rollback()
                raise
            raise
        return {
            'domain': domain, 'transition_id': token, 'epoch': epoch,
            'phase': 'draining', 'outcome': 'prepared_not_activated',
            'binding_receipt': binding, 'target_readiness': readiness,
        }


def prepare_committed_transition(
    domain: str, *, backend: str, revision: str | None, expected_epoch: int, actor_id: int,
) -> dict[str, Any]:
    """Prepare a Local/S3 switch or rollback without repinning retained readers.

    Only committed authority can enter this path. Old revisions must retain
    usable credentials; retiring them needs a separate proven repin.
    """
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Storage transition requires an isolated transaction.')
    from app.artifact_storage.transition_intent import _locked_state

    with storage_runtime_lock(domain, exclusive=True):
        try:
            row = _locked_state(domain, expected_epoch)
            if row.active_source != 'committed' or row.active_receipt is None:
                raise ValueError('Committed active storage authority is required.')
            if backend == 'local':
                require_local_profile(domain)
            token, _ = stage_transition_intent(
                domain, backend=backend, revision=revision, expected_epoch=expected_epoch, actor_id=actor_id,
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        epoch = expected_epoch + 1
        try:
            estate = bound_estate_fingerprint(domain, readback=True)
            receipt, _ = stage_requested_target_readiness(
                domain, transition_id=token, expected_epoch=epoch, actor_id=actor_id,
            )
            if receipt['estate_fingerprint'] != estate:
                raise ValueError('Retained storage estate changed during qualification.')
            db.session.commit()
        except Exception:
            db.session.rollback()
            try:
                stage_transition_failure(domain, transition_id=token, expected_epoch=epoch, actor_id=actor_id)
                db.session.commit()
            except Exception:
                db.session.rollback()
                raise
            raise
        return {'domain': domain, 'transition_id': token, 'epoch': epoch,
                'phase': 'draining', 'outcome': 'prepared_not_activated', 'target_readiness': receipt}


def renew_prepared_transition(
    domain: str, *, transition_id: str, expected_epoch: int, actor_id: int,
) -> dict[str, Any]:
    """Explicit renewal under the same drain; never renew a changed estate."""
    with storage_runtime_lock(domain, exclusive=True):
        try:
            row = _locked_authority(domain, transition_id, expected_epoch)
            before = row.target_readiness
            if not isinstance(before, dict) or before.get('estate_fingerprint') != bound_estate_fingerprint(domain, readback=True):
                raise ValueError('Prepared storage estate is missing or changed.')
            row.target_readiness = None
            receipt, _ = stage_requested_target_readiness(
                domain, transition_id=transition_id, expected_epoch=expected_epoch, actor_id=actor_id,
            )
            if any(receipt[key] != before.get(key) for key in (
                'domain', 'transition_id', 'epoch', 'backend', 'revision', 'target_digest', 'estate_fingerprint',
            )):
                raise ValueError('Prepared storage target changed.')
            db.session.commit()
            return receipt
        except Exception:
            db.session.rollback()
            raise
