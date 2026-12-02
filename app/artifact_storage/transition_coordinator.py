"""Initial transition preparation orchestration; no activation authority.

The caller must already have fresh operator authorization and a drained
deployment. This internal function owns its dedicated ORM transaction; no
public route, CLI or canonical worker dispatch exists yet.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.artifact_storage.binding_migration import _locked_authority, _registry_rows, stage_initial_artifact_bindings
from app.artifact_storage.local_profile import require_local_profile, stage_managed_local_profile
from app.artifact_storage.transition_estate import bound_estate_fingerprint
from app.artifact_storage.runtime_lock import storage_runtime_lock
from app.artifact_storage.runtime_state import require_committed_selection
from app.platform_operations.notifications.service import stage_operational_activity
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
                expected_source='committed',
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


def _stage_prepared_selection(
    domain: str, *, transition_id: str, expected_epoch: int, actor_id: int,
) -> dict[str, Any]:
    """Atomically stage the exact committed selector; caller owns transaction.

    Internal primitive for a qualified, drained review deployment. There is
    deliberately no route, CLI or task dispatch to this function until
    worker/consumer and recovery admission is proven. Synthetic target proof
    alone is not deployment admission.
    """
    row = _locked_authority(domain, transition_id, expected_epoch)
    proof = require_requested_target_readiness(domain, transition_id=transition_id, expected_epoch=expected_epoch)
    if proof['estate_fingerprint'] != bound_estate_fingerprint(domain, readback=True):
        raise ValueError('Retained estate differs from prepared selection.')
    # Provider readback can take time; require a still-fresh receipt again.
    if require_requested_target_readiness(domain, transition_id=transition_id, expected_epoch=expected_epoch) != proof:
        raise ValueError('Prepared selection changed during readback.')
    if row.active_source == 'committed':
        previous = require_committed_selection(
            domain, row.active_backend, row.active_revision, expected_epoch - 1, row.active_receipt,
        )
        prior = {'source': previous.source, 'backend': previous.backend, 'revision': previous.revision,
                 'target_digest': previous.target_digest}
    elif row.active_source == 'legacy' and row.active_receipt is None:
        prior = {'source': 'legacy', 'backend': None, 'revision': None, 'target_digest': None}
    else:
        raise ValueError('Previous storage authority is unqualified.')
    backend, revision = row.requested_backend, row.requested_revision
    if backend != proof['backend'] or (backend == 's3' and revision != proof['revision']):
        raise ValueError('Prepared storage selector differs.')
    receipt = {
        'schema_version': 1, 'domain': domain, 'backend': backend, 'revision': revision,
        'target_revision': proof['revision'], 'target_digest': proof['target_digest'],
        'epoch': expected_epoch + 1, 'transition_id': transition_id,
        'estate_fingerprint': proof['estate_fingerprint'], 'prepared_fingerprint': proof['fingerprint'],
        'previous': prior,
    }
    require_committed_selection(domain, backend, revision, expected_epoch + 1, receipt)
    row.active_source = 'committed'
    row.active_backend = backend
    row.active_revision = revision
    row.active_receipt = receipt
    row.phase = 'idle'
    row.epoch = expected_epoch + 1
    row.target_readiness = None
    row.transition_id = None
    row.requested_backend = None
    row.requested_revision = None
    row.updated_at = datetime.now(UTC)
    stage_operational_activity(
        user_id=actor_id, event_type=f'{domain}_storage_transition', status='success',
        title='Storage Backend Selected',
        message='Exact committed backend selection staged. Historical bindings remain unchanged.',
        metadata=receipt,
    )
    return receipt


def commit_prepared_selection(
    domain: str, *, transition_id: str, expected_epoch: int, actor_id: int,
) -> dict[str, Any]:
    """Internal transaction owner; do not expose before operational admission."""
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Storage selection requires an isolated transaction.')
    with storage_runtime_lock(domain, exclusive=True):
        try:
            receipt = _stage_prepared_selection(
                domain, transition_id=transition_id, expected_epoch=expected_epoch, actor_id=actor_id,
            )
            db.session.commit()
            return receipt
        except Exception:
            db.session.rollback()
            # No automatic fallback: the previously durable draining state
            # remains authoritative unless the commit actually succeeded.
            raise


def prepare_committed_rollback(domain: str, *, expected_epoch: int, actor_id: int) -> dict[str, Any]:
    """Prepare rollback to the exact previous committed target, never ENV."""
    from app.artifact_storage.runtime_lock import runtime_status_selection
    from app.models.storage_runtime import StorageRuntimeAuthority

    selected = runtime_status_selection(domain)
    row = db.session.get(StorageRuntimeAuthority, domain, populate_existing=True)
    if selected is None or selected.source != 'committed' or selected.epoch != expected_epoch or row is None:
        raise ValueError('Committed rollback authority is unqualified.')
    receipt = row.active_receipt
    if not isinstance(receipt, dict):
        raise ValueError('Committed rollback receipt is missing.')
    prior = receipt.get('previous')
    if not isinstance(prior, dict) or prior.get('source') != 'committed':
        raise ValueError('Legacy rollback requires independent recovery; no automatic fallback.')
    backend, revision, digest = prior.get('backend'), prior.get('revision'), prior.get('target_digest')
    from app.artifact_storage.active_readiness import _profile
    from app.artifact_storage.runtime_state import RuntimeSelection

    if _profile(domain, RuntimeSelection('committed', backend, revision, expected_epoch))[2] != digest:
        raise ValueError('Previous committed rollback target differs.')
    # Epoch check inside prepare_committed_transition rejects a concurrent switch.
    return prepare_committed_transition(
        domain, backend=backend, revision=revision, expected_epoch=expected_epoch, actor_id=actor_id,
    )
