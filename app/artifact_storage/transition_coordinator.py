"""Initial transition preparation orchestration; no activation authority.

The caller must already have fresh operator authorization and a drained
deployment. This internal function owns its dedicated ORM transaction; no
public route, CLI or canonical worker dispatch exists yet.
"""

from __future__ import annotations

from typing import Any

from app.artifact_storage.binding_migration import _registry_rows, stage_initial_artifact_bindings
from app.artifact_storage.local_profile import stage_managed_local_profile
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
