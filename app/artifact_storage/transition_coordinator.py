"""Internal drain, qualification, selection and explicit committed recovery.

The caller must already have fresh operator authorization and a drained
deployment. This internal function owns its dedicated ORM transaction; no
public route, CLI or canonical worker dispatch exists yet.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from app.artifact_storage.binding_migration import _locked_authority, _registry_rows, stage_initial_artifact_bindings
from app.artifact_storage.local_profile import require_local_profile, stage_managed_local_profile
from app.artifact_storage.runtime_lock import storage_runtime_lock
from app.artifact_storage.runtime_state import RuntimeSelection, require_committed_selection
from app.artifact_storage.transition_estate import bound_estate_fingerprint
from app.artifact_storage.transition_intent import (
    _locked_state,
    require_transition_quiescence,
    stage_transition_failure,
    stage_transition_intent,
)
from app.artifact_storage.transition_readiness import (
    _identity,
    _probe,
    require_requested_target_readiness,
    stage_requested_target_readiness,
)
from app.extensions.db import db
from app.models.storage_runtime import StorageLocalProfile
from app.platform_operations.notifications.service import stage_operational_activity


@contextmanager
def _rollback_incomplete_transition_phase() -> Iterator[None]:
    completed = False
    try:
        yield
        completed = True
    finally:
        if not completed:
            db.session.rollback()


@contextmanager
def _qualifying_prepared_transition(domain: str, token: str, epoch: int, actor_id: int) -> Iterator[None]:
    """Record preparation failures only after the intent is acknowledged."""
    settled = False
    try:
        yield
    except Exception:
        # If rollback fails, do not try to record failure on an uncertain session.
        settled = True
        db.session.rollback()
        # An ambiguous qualification commit still preserves the drain fence
        # and may have committed bindings. Never retry qualification here.
        with _rollback_incomplete_transition_phase():
            stage_transition_failure(domain, transition_id=token, expected_epoch=epoch, actor_id=actor_id)
            db.session.commit()
        raise
    else:
        settled = True
    finally:
        if not settled:
            # Cancellation is not a provider/qualification failure. Retain
            # the acknowledged drain for explicit recovery.
            db.session.rollback()


def prepare_initial_transition(
    domain: str,
    *,
    backend: str,
    revision: str | None,
    retained_s3_revision: str | None,
    expected_epoch: int,
    actor_id: int,
) -> dict[str, Any]:
    """Durably fence, qualify, and commit historical binding plus target proof.

    Success is prepared/draining, never activated. Any failure after the
    acknowledged intent commit is durably fenced; no automatic ENV fallback.
    An uncertain commit also leaves the persisted fence to recovery.
    """
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Storage transition requires an isolated transaction.')
    with storage_runtime_lock(domain, exclusive=True):
        with _rollback_incomplete_transition_phase():
            require_transition_quiescence()
            token, _ = stage_transition_intent(
                domain,
                backend=backend,
                revision=revision,
                expected_epoch=expected_epoch,
                actor_id=actor_id,
            )
            db.session.commit()
        epoch = expected_epoch + 1
        with _qualifying_prepared_transition(domain, token, epoch, actor_id):
            rows = _registry_rows(domain)
            if backend == 'local' or any(
                (row.file_path or '').startswith('local:') if domain == 'report' else row.storage_backend == 'local'
                for row in rows
            ):
                stage_managed_local_profile(domain, actor_id=actor_id)
                db.session.flush()
            binding, _ = stage_initial_artifact_bindings(
                domain,
                transition_id=token,
                expected_epoch=epoch,
                retained_s3_revision=retained_s3_revision,
                actor_id=actor_id,
            )
            db.session.flush()
            stage_requested_target_readiness(domain, transition_id=token, expected_epoch=epoch, actor_id=actor_id)
            db.session.flush()
            readiness = require_requested_target_readiness(domain, transition_id=token, expected_epoch=epoch)
            db.session.commit()
        return {
            'domain': domain,
            'transition_id': token,
            'epoch': epoch,
            'phase': 'draining',
            'outcome': 'prepared_not_activated',
            'binding_receipt': binding,
            'target_readiness': readiness,
        }


def _qualify_committed_local_target(domain: str, row: Any, *, actor_id: int) -> None:
    """Qualify a first Local target only after retained estate readback."""
    if db.session.get(StorageLocalProfile, domain, populate_existing=True) is not None:
        require_local_profile(domain)
        return
    receipt = row.active_receipt
    if (
        row.active_backend != 's3'
        or not isinstance(receipt, dict)
        or not isinstance(receipt.get('previous'), dict)
        or receipt['previous'].get('backend') == 'local'
    ):
        raise ValueError('Previously selected Local profile is missing.')
    # A missing profile with retained Local bindings would already have failed
    # estate readback. A new fixed managed root never consults own legacy ENV.
    stage_managed_local_profile(domain, actor_id=actor_id, managed_only=True)
    db.session.flush()
    require_local_profile(domain)


def prepare_committed_transition(
    domain: str,
    *,
    backend: str,
    revision: str | None,
    expected_epoch: int,
    actor_id: int,
) -> dict[str, Any]:
    """Prepare a Local/S3 switch or rollback without repinning retained readers.

    Only committed authority can enter this path. Old revisions must retain
    usable credentials; retiring them needs a separate proven repin.
    """
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Storage transition requires an isolated transaction.')
    with storage_runtime_lock(domain, exclusive=True):
        with _rollback_incomplete_transition_phase():
            require_transition_quiescence()
            row = _locked_state(domain, expected_epoch)
            if row.active_source != 'committed' or row.active_receipt is None:
                raise ValueError('Committed active storage authority is required.')
            token, _ = stage_transition_intent(
                domain,
                backend=backend,
                revision=revision,
                expected_epoch=expected_epoch,
                actor_id=actor_id,
                expected_source='committed',
            )
            db.session.commit()
        epoch = expected_epoch + 1
        with _qualifying_prepared_transition(domain, token, epoch, actor_id):
            estate = bound_estate_fingerprint(domain, readback=True)
            if backend == 'local':
                draining = _locked_authority(domain, token, epoch)
                _qualify_committed_local_target(domain, draining, actor_id=actor_id)
            receipt, _ = stage_requested_target_readiness(
                domain,
                transition_id=token,
                expected_epoch=epoch,
                actor_id=actor_id,
            )
            if receipt['estate_fingerprint'] != estate:
                raise ValueError('Retained storage estate changed during qualification.')
            db.session.commit()
        return {
            'domain': domain,
            'transition_id': token,
            'epoch': epoch,
            'phase': 'draining',
            'outcome': 'prepared_not_activated',
            'target_readiness': receipt,
        }


@contextmanager
def _fenced_transition_transaction(domain: str) -> Iterator[None]:
    """Release incomplete ORM work inside the exclusive runtime fence.

    No fallback or replay: the last durable transition stays authoritative.
    """
    with storage_runtime_lock(domain, exclusive=True), _rollback_incomplete_transition_phase():
        yield


def renew_prepared_transition(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
) -> dict[str, Any]:
    """Explicit renewal under the same drain; never renew a changed estate."""
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Storage proof renewal requires an isolated transaction.')
    with _fenced_transition_transaction(domain):
        row = _locked_authority(domain, transition_id, expected_epoch)
        before = row.target_readiness
        if not isinstance(before, dict) or before.get('estate_fingerprint') != bound_estate_fingerprint(
            domain, readback=True
        ):
            raise ValueError('Prepared storage estate is missing or changed.')
        row.target_readiness = None
        receipt, _ = stage_requested_target_readiness(
            domain,
            transition_id=transition_id,
            expected_epoch=expected_epoch,
            actor_id=actor_id,
        )
        if any(
            receipt[key] != before.get(key)
            for key in (
                'domain',
                'transition_id',
                'epoch',
                'backend',
                'revision',
                'target_digest',
                'estate_fingerprint',
            )
        ):
            raise ValueError('Prepared storage target changed.')
        db.session.commit()
        return receipt


def _stage_prepared_selection(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
    repin_from_revision: str | None = None,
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
            domain,
            row.active_backend,
            row.active_revision,
            expected_epoch - 1,
            row.active_receipt,
        )
        prior = {
            'source': previous.source,
            'backend': previous.backend,
            'revision': previous.revision,
            'target_digest': previous.target_digest,
        }
    elif row.active_source == 'legacy' and row.active_receipt is None:
        prior = {'source': 'legacy', 'backend': None, 'revision': None, 'target_digest': None}
    else:
        raise ValueError('Previous storage authority is unqualified.')
    backend, revision = row.requested_backend, row.requested_revision
    if backend != proof['backend'] or (backend == 's3' and revision != proof['revision']):
        raise ValueError('Prepared storage selector differs.')
    estate_fingerprint = proof['estate_fingerprint']
    if repin_from_revision is not None:
        if backend != 's3' or revision is None or row.active_source != 'committed':
            raise ValueError('Historical credential repin requires a committed S3 transition.')
        from app.artifact_storage.credential_repin import stage_historical_credential_repin

        repin = stage_historical_credential_repin(
            domain,
            transition_id=transition_id,
            expected_epoch=expected_epoch,
            from_revision=repin_from_revision,
            to_revision=revision,
            expected_estate=estate_fingerprint,
            actor_id=actor_id,
        )
        estate_fingerprint = repin['estate_fingerprint']
        # Bind the final selection to a freshly qualified target and the new estate.
        row.target_readiness = None
        renewed, _ = stage_requested_target_readiness(
            domain,
            transition_id=transition_id,
            expected_epoch=expected_epoch,
            actor_id=actor_id,
        )
        if (
            any(
                renewed[key] != proof[key]
                for key in (
                    'domain',
                    'transition_id',
                    'epoch',
                    'backend',
                    'revision',
                    'target_digest',
                    'fingerprint',
                )
            )
            or renewed['estate_fingerprint'] != estate_fingerprint
        ):
            raise ValueError('Target changed during historical credential repin.')
        proof = require_requested_target_readiness(domain, transition_id=transition_id, expected_epoch=expected_epoch)
    receipt = {
        'schema_version': 1,
        'domain': domain,
        'backend': backend,
        'revision': revision,
        'target_revision': proof['revision'],
        'target_digest': proof['target_digest'],
        'epoch': expected_epoch + 1,
        'transition_id': transition_id,
        'estate_fingerprint': proof['estate_fingerprint'],
        'prepared_fingerprint': proof['fingerprint'],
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
        user_id=actor_id,
        event_type=f'{domain}_storage_transition',
        status='success',
        title='Storage Backend Selected',
        message=(
            'Exact committed selection and historical credential repin staged.'
            if repin_from_revision is not None
            else 'Exact committed backend selection staged. Historical bindings remain unchanged.'
        ),
        metadata=receipt,
    )
    return receipt


def commit_prepared_selection(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
    repin_from_revision: str | None = None,
) -> dict[str, Any]:
    """Internal transaction owner; do not expose before operational admission."""
    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Storage selection requires an isolated transaction.')
    with _fenced_transition_transaction(domain):
        require_transition_quiescence()
        receipt = _stage_prepared_selection(
            domain,
            transition_id=transition_id,
            expected_epoch=expected_epoch,
            actor_id=actor_id,
            repin_from_revision=repin_from_revision,
        )
        require_transition_quiescence()
        db.session.commit()
        return receipt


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

    if not isinstance(backend, str) or backend not in ('local', 's3'):
        raise ValueError('Previous committed rollback backend is unqualified.')
    if _profile(domain, RuntimeSelection('committed', backend, revision, expected_epoch))[2] != digest:
        raise ValueError('Previous committed rollback target differs.')
    # Epoch check inside prepare_committed_transition rejects a concurrent switch.
    return prepare_committed_transition(
        domain,
        backend=backend,
        revision=revision,
        expected_epoch=expected_epoch,
        actor_id=actor_id,
    )


def recover_failed_committed_transition(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
) -> dict[str, Any]:
    """Explicitly recover the last active committed target from a failed fence."""
    return _recover_committed_transition(
        domain,
        transition_id=transition_id,
        expected_epoch=expected_epoch,
        actor_id=actor_id,
        expected_phase='failed',
    )


def recover_interrupted_committed_transition(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
) -> dict[str, Any]:
    """Explicitly abandon an interrupted drain and requalify the prior target.

    Exclusive ownership prevents recovery while a coordinator holds its lock.
    This is not an automatic timeout or a public dispatch authorization.
    """
    return _recover_committed_transition(
        domain,
        transition_id=transition_id,
        expected_epoch=expected_epoch,
        actor_id=actor_id,
        expected_phase='draining',
    )


def _recover_committed_transition(
    domain: str,
    *,
    transition_id: str,
    expected_epoch: int,
    actor_id: int,
    expected_phase: str,
) -> dict[str, Any]:
    """Never clear a legacy fence or infer a different target."""
    from app.artifact_storage.active_readiness import _profile

    if db.session.new or db.session.dirty or db.session.deleted:
        raise RuntimeError('Storage recovery requires an isolated transaction.')
    with _fenced_transition_transaction(domain):
        row = _locked_state(domain, expected_epoch)
        old_receipt = row.active_receipt
        if (
            row.phase != expected_phase
            or row.transition_id != transition_id
            or row.active_source != 'committed'
            or not isinstance(old_receipt, dict)
            or type(old_receipt.get('epoch')) is not int
            or old_receipt['epoch'] != expected_epoch - (2 if expected_phase == 'failed' else 1)
        ):
            raise ValueError('Failed committed transition recovery is unqualified.')
        previous = require_committed_selection(
            domain,
            row.active_backend,
            row.active_revision,
            old_receipt['epoch'],
            old_receipt,
        )
        target = _profile(domain, previous)
        estate = bound_estate_fingerprint(domain, readback=True)
        _probe(domain, target)
        fresh = _locked_state(domain, expected_epoch)
        if (
            fresh.phase != expected_phase
            or fresh.transition_id != transition_id
            or fresh.active_receipt != old_receipt
            or fresh.active_source != previous.source
            or fresh.active_backend != previous.backend
            or fresh.active_revision != previous.revision
            or _profile(domain, previous) != target
            or bound_estate_fingerprint(domain) != estate
        ):
            raise ValueError('Failed committed transition authority changed.')
        proof = _identity(domain, transition_id, expected_epoch, target)
        receipt = {
            **old_receipt,
            'epoch': expected_epoch + 1,
            'transition_id': transition_id,
            'prepared_fingerprint': proof['fingerprint'],
            'estate_fingerprint': estate,
        }
        require_committed_selection(domain, previous.backend, previous.revision, expected_epoch + 1, receipt)
        fresh.active_receipt = receipt
        fresh.phase = 'idle'
        fresh.epoch = expected_epoch + 1
        fresh.target_readiness = None
        fresh.transition_id = None
        fresh.requested_backend = None
        fresh.requested_revision = None
        fresh.updated_at = datetime.now(UTC)
        stage_operational_activity(
            user_id=actor_id,
            event_type=f'{domain}_storage_transition',
            status='success',
            title='Committed Storage Recovered',
            message='Previous committed target requalified. Historical bindings remain unchanged.',
            metadata=receipt,
        )
        db.session.commit()
        return receipt
