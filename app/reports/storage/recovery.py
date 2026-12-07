"""Apply verified Report S3 configuration from the development UI."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from flask import current_app
from sqlalchemy import select

from app.artifact_storage.binding_migration import stage_initial_artifact_bindings
from app.artifact_storage.database_cutover import (
    candidate_digest,
    latest_candidate,
    matches_legacy_report_destination,
    qualification_digest,
    require_verified_committed_generation,
)
from app.artifact_storage.local_profile import require_local_profile, stage_managed_local_profile
from app.artifact_storage.retained_readers import _report_inventory
from app.artifact_storage.runtime_lock import (
    development_report_storage,
    runtime_status_selection,
    storage_runtime_lock,
)
from app.artifact_storage.runtime_state import RuntimeSelection
from app.artifact_storage.transition_coordinator import _stage_prepared_selection
from app.artifact_storage.transition_intent import stage_transition_intent
from app.artifact_storage.transition_readiness import stage_requested_target_readiness
from app.extensions.db import db
from app.models.job import JobExecution
from app.models.report import ReportStorageCandidate
from app.models.storage_runtime import StorageLocalProfile
from app.models.user import User
from app.reports.storage.database_candidate import (
    build_candidate_backend,
    require_candidate_revision,
    require_candidate_target,
)
from app.reports.storage.transactions import rollback_incomplete_storage_transaction


class RetainedReportQualificationRequired(ValueError):
    """The original unbound S3 estate is not independently qualified."""


class HistoricalHandlingReviewRequired(ValueError):
    """The acknowledged historical scope is stale or unqualified."""


def _references(revision: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    require_candidate_revision(revision)
    target = require_verified_committed_generation('report', revision)
    s3 = _report_inventory(target.prefix)
    if s3 and (
        not matches_legacy_report_destination(target)
        or qualification_digest('report', target) != target.approved_target_digest
    ):
        raise RetainedReportQualificationRequired('Retained S3 reports require the original destination.')
    return s3, _report_inventory('', 'local')


def recovery_presentation(revision: str, *, backend: str = 's3') -> dict[str, Any]:
    """Metadata for the existing Apply action, for either managed backend."""
    if not development_report_storage() or backend not in {'local', 's3'}:
        return {}
    try:
        selected = runtime_status_selection('report')
        if selected is None or selected.source not in {'legacy', 'committed'}:
            return {}
        if backend == 's3':
            if not revision or (selected.source == 'committed' and selected.revision == revision):
                return {}
            require_candidate_revision(revision)
            require_verified_committed_generation('report', revision)
        from app.reports.storage.historical_handling import historical_presentation

        references = []
        if selected.source == 'legacy':
            references = _report_inventory('') + _report_inventory('', 'local')
        jobs = db.session.scalars(
            select(JobExecution)
            .where(
                JobExecution.job_type == 'report_storage',
                JobExecution.operation == 'recover_same_target',
                JobExecution.scope_key == 's3-recovery',
            )
            .order_by(JobExecution.created_at.desc())
            .limit(20)
        ).all()
        job = next(
            (
                item
                for item in jobs
                if 'reconnect_report_id' not in (item.payload_json or {})
                and (item.payload_json or {}).get('epoch') == selected.epoch
            ),
            None,
        )
        return {
            'epoch': selected.epoch,
            'references': references,
            'historical_handling': historical_presentation(selected) if selected.source == 'committed' else {},
            'root_dir': profile.root_dir
            if (profile := db.session.get(StorageLocalProfile, 'report')) is not None
            else str(Path(current_app.instance_path) / 'artifact-storage' / 'report'),
            'job_active': job is not None and job.status in {'queued', 'running', 'retrying', 'cancel_requested'},
            'job_status': job.status.replace('_', ' ').title() if job is not None else '',
        }
    except (ValueError, OSError, RuntimeError):
        return {}


def require_recovery_job(job_id: int | None, task_id: str, *, lock: bool = False) -> JobExecution:
    job = db.session.get(JobExecution, job_id, with_for_update=lock, populate_existing=True) if job_id else None
    if (
        job is None
        or job.celery_task_id != task_id
        or job.job_type != 'report_storage'
        or job.operation != 'recover_same_target'
        or job.scope_type != 'report_storage_backend'
        or job.scope_key != 's3-recovery'
        or job.requested_by_user_id is None
        or job.status not in {'queued', 'running'}
        or not timedelta(0) <= datetime.now(UTC) - job.queued_at <= timedelta(minutes=5)
    ):
        raise ValueError('Storage apply job is unqualified.')
    return job


def _verify_recovery_candidate(revision: str, candidate: Any) -> None:
    from app.reports.storage.service import verify_report_storage_backend

    require_candidate_target(revision)
    digest = candidate_digest('report', revision)
    with TemporaryDirectory(prefix='kaori-report-candidate-ca-') as directory:
        storage = build_candidate_backend(revision, ca_directory=Path(directory))
        try:
            result = verify_report_storage_backend(storage, 's3', require_readback=True)
        finally:
            storage.client.close()
    if not all(result.get(key) is True for key in ('verified', 'readback_verified', 'cleanup_confirmed')):
        raise ValueError('S3 verification failed.')
    require_candidate_target(revision)
    if candidate_digest('report', revision) != digest:
        raise ValueError('S3 configuration changed.')
    candidate.verified_target_digest = digest
    db.session.flush()


def _stage_recovery_history(
    selection: RuntimeSelection,
    payload: dict[str, Any],
    decision: dict[str, Any],
    backend: str,
    revision: str,
    actor_id: int,
) -> tuple[int, list[dict[str, Any]], str | None, bool]:
    from app.reports.storage.historical_handling import stage_historical_disconnect

    source = selection.source
    retained_revision = None
    retained_read_only = False
    original_reader_revision = payload.get('retained_reader_revision')
    if original_reader_revision is not None and (
        source != 'legacy' or backend != 's3' or not isinstance(original_reader_revision, str)
    ):
        raise RetainedReportQualificationRequired('Original Report reader request is unqualified.')
    local = []
    if backend == 's3' or source == 'legacy':
        candidate = latest_candidate(ReportStorageCandidate, lock=True)
        if backend == 's3' and (candidate is None or candidate.revision != revision):
            raise ValueError('Storage candidate changed.')
        if backend == 's3' and payload.get('verify_candidate') is True:
            _verify_recovery_candidate(revision, candidate)
        try:
            disconnected_count = stage_historical_disconnect(
                selection,
                decision,
                target_backend=backend,
                target_revision=revision if backend == 's3' else None,
                actor_id=actor_id,
            )
        except ValueError as exc:
            raise HistoricalHandlingReviewRequired('Historical handling requires review.') from exc
        if source == 'legacy':
            local = _report_inventory('', 'local')
            if _report_inventory(''):
                if original_reader_revision is not None:
                    from app.reports.storage.legacy_reader import verify_original_reader

                    try:
                        verify_original_reader(original_reader_revision)
                    except Exception as exc:
                        raise RetainedReportQualificationRequired(
                            'Original Report reader could not qualify all retained objects.',
                        ) from exc
                    retained_revision = original_reader_revision
                    retained_read_only = True
                else:
                    if candidate is None or not matches_legacy_report_destination(candidate):
                        raise RetainedReportQualificationRequired(
                            'Qualify the original retained S3 reports before activating a new destination.',
                        )
                    retained_revision = candidate.revision
                    _references(retained_revision)
            elif original_reader_revision is not None:
                raise RetainedReportQualificationRequired('Original Report estate changed before activation.')
    else:
        try:
            disconnected_count = stage_historical_disconnect(
                selection,
                decision,
                target_backend=backend,
                target_revision=None,
                actor_id=actor_id,
            )
        except ValueError as exc:
            raise HistoricalHandlingReviewRequired('Historical handling requires review.') from exc
    return disconnected_count, local, retained_revision, retained_read_only


def _require_recovery_actor(
    job: JobExecution, payload: dict[str, Any], epoch: object, revision: object, backend: object
) -> User:
    actor_id = job.requested_by_user_id
    if actor_id is None:
        raise ValueError('Storage apply actor is required.')
    actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
    if (
        actor is None
        or not actor.is_active
        or actor.is_external
        or actor.auth_session_version != payload['auth_generation']
        or not actor.has_permission('reports.manage_storage')
        or type(epoch) is not int
        or not isinstance(revision, str)
        or backend not in {'local', 's3'}
    ):
        raise ValueError('Storage apply actor or input is unqualified.')
    return actor


def apply_recovery(job_id: int, task_id: str) -> dict[str, Any]:
    """Commit the verified S3 revision and retained bindings in one transaction."""
    # Normal operator configuration is shared with Archive and is not a
    # recovery operation. Old queued payloads cannot enter this path.
    from app.artifact_storage.configuration import stage_storage_configuration
    from app.artifact_storage.runtime_lock import storage_configuration_available, storage_runtime_pair_lock

    job = require_recovery_job(job_id, task_id)
    if (job.payload_json or {}).get('configuration_only') is True:
        if not storage_configuration_available():
            raise ValueError('PostgreSQL storage configuration is required.')
        with storage_runtime_pair_lock():
            with rollback_incomplete_storage_transaction(db.session.rollback):
                job = require_recovery_job(job_id, task_id, lock=True)
                receipt = stage_storage_configuration('report', job)
                db.session.commit()
                return receipt
    if not development_report_storage():
        raise ValueError('Legacy Report operation is unavailable.')
    with storage_runtime_lock('report', exclusive=True):
        with rollback_incomplete_storage_transaction(db.session.rollback):
            job = require_recovery_job(job_id, task_id, lock=True)
            payload = job.payload_json or {}
            revision, epoch = payload['revision'], payload['epoch']
            backend = payload.get('backend', 's3')
            actor = _require_recovery_actor(job, payload, epoch, revision, backend)
            from app.artifact_storage.transition_intent import _locked_state

            authority = _locked_state('report', epoch)
            source = authority.active_source
            if source not in {'legacy', 'committed'} or authority.phase != 'idle':
                raise ValueError('Storage authority changed.')
            from app.artifact_storage.runtime_state import require_committed_selection

            selection = (
                require_committed_selection(
                    'report', authority.active_backend, authority.active_revision, epoch, authority.active_receipt
                )
                if source == 'committed'
                else RuntimeSelection('legacy', None, None, epoch)
            )
            decision = payload.get('historical_handling', {'mode': 'retain'})
            if payload.get('retained_reader_revision') is not None and decision != {'mode': 'retain'}:
                raise RetainedReportQualificationRequired('Historical reader and disconnect cannot be combined.')
            local_path = payload.get('local_path')
            if backend == 'local' and local_path is not None:
                from app.reports.storage.local_configuration import stage_development_local_path

                if source == 'legacy':
                    if decision != {'mode': 'retain'}:
                        raise RetainedReportQualificationRequired('Local is already active.')
                    # Local is already the DEV runtime backend. Save its independent
                    # root without requiring credentials for unrelated old S3 reports.
                    profile = stage_development_local_path(local_path, actor_id=actor.id, committed=False)
                    authority.epoch += 1
                    authority.updated_at = datetime.now(UTC)
                    receipt = {
                        'backend': 'local',
                        'revision': None,
                        'target_revision': profile.revision,
                        'epoch': authority.epoch,
                    }
                    db.session.commit()
                    return receipt
            disconnected_count, local, retained_revision, retained_read_only = _stage_recovery_history(
                selection, payload, decision, backend, revision, actor.id
            )
            token, _ = stage_transition_intent(
                'report',
                backend=backend,
                revision=revision if backend == 's3' else None,
                expected_epoch=epoch,
                actor_id=actor.id,
                expected_source=source,
            )
            db.session.flush()
            if backend == 'local' and local_path is not None:
                from app.reports.storage.local_configuration import stage_development_local_path

                stage_development_local_path(local_path, actor_id=actor.id, committed=True)
                db.session.flush()
            elif backend == 'local' or local:
                if db.session.get(StorageLocalProfile, 'report') is None:
                    stage_managed_local_profile('report', actor_id=actor.id, managed_only=not local)
                    db.session.flush()
                else:
                    require_local_profile('report')
            if source == 'legacy':
                stage_initial_artifact_bindings(
                    'report',
                    transition_id=token,
                    expected_epoch=epoch + 1,
                    retained_s3_revision=retained_revision,
                    actor_id=actor.id,
                    development_same_target=retained_revision is not None and not retained_read_only,
                    development_retained_reader=retained_read_only,
                )
                db.session.flush()
            stage_requested_target_readiness(
                'report',
                transition_id=token,
                expected_epoch=epoch + 1,
                actor_id=actor.id,
            )
            db.session.flush()
            receipt = _stage_prepared_selection(
                'report',
                transition_id=token,
                expected_epoch=epoch + 1,
                actor_id=actor.id,
            )
            db.session.commit()
            return {**receipt, 'disconnected_count': disconnected_count}
