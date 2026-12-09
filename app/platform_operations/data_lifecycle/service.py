from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from celery.exceptions import CeleryError
from flask import current_app, url_for
from flask_wtf.csrf import validate_csrf
from kombu.exceptions import OperationalError as KombuOperationalError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest
from wtforms.validators import ValidationError

from app.access.authentication.mfa.service import require_personal_factor_assurance
from app.access.authentication.session import parse_authenticated_user_identifier
from app.artifact_storage.database_cutover import stage_candidate_target
from app.artifact_storage.legacy_adoption import legacy_adoption_values
from app.artifact_storage.local_profile import validate_managed_local_directory
from app.artifact_storage.runtime_lock import runtime_status_selection, storage_configuration_available
from app.extensions.db import db
from app.models.archive import ArchiveArtifact
from app.models.job import JobExecution
from app.models.user import User
from app.platform_operations.data_lifecycle.retention.domains import get_archive_domain
from app.platform_operations.data_lifecycle.retention.policy_service import get_policy, update_policy
from app.platform_operations.data_lifecycle.retention.service import get_archive_download_path, verify_archive_artifact
from app.platform_operations.data_lifecycle.retention.tasks import (
    apply_archive_storage_task,
    run_domain_retention_task,
    verify_archive_storage_candidate_task,
)
from app.platform_operations.data_lifecycle.retention.types import RetentionPolicy
from app.platform_operations.data_lifecycle.storage_candidate import (
    require_candidate_target,
    save_candidate,
)
from app.platform_operations.jobs.dispatcher import JobDispatchOptions, enqueue_canonical_job
from app.platform_operations.notifications.feedback import OperationalDeliveryPolicy
from app.platform_operations.notifications.service import record_operational_activity, stage_operational_activity


def _int_value(values: Mapping[str, Any], name: str, default: int) -> int:
    try:
        return int(values.get(name, default))
    except (TypeError, ValueError):
        return default


def _check_audit_event_governance(domain_name: str, user_id: int) -> None:
    if domain_name != 'audit_event':
        return
    user = db.session.get(User, user_id, populate_existing=True)
    if user is None or not user.is_active or not user.is_super_admin or user.auth_source != 'database':
        raise PermissionError('AuditEvent lifecycle requires authorized local Super Admin.')


class _LifecyclePolicyRejected(ValueError):
    """A submitted lifecycle policy is outside the domain's allowed operations."""


def update_lifecycle_policy(*, domain_name: str, values: Mapping[str, Any], user_id: int) -> dict[str, Any]:
    _check_audit_event_governance(domain_name, user_id)
    domain = get_archive_domain(domain_name)
    fallback = domain.build_policy()
    committed = False
    failure: _LifecyclePolicyRejected | SQLAlchemyError | None = None
    try:
        settings = dict(fallback.settings or {})
        if not getattr(domain, 'cleanup_supported', True) and str(values.get('operation_mode') or '') != 'archive_only':
            raise _LifecyclePolicyRejected('This domain supports Archive Only; hot cleanup is not admitted.')
        batch_size = _int_value(values, 'batch_size', fallback.batch_size)
        if domain_name == 'job_execution':
            settings['workload_retention_days'] = {
                'runtime': max(_int_value(values, 'runtime_retention_days', 30), 1),
                'validation': max(_int_value(values, 'validation_retention_days', 30), 1),
                'analytics': max(_int_value(values, 'analytics_retention_days', 90), 1),
                'forecasting': max(_int_value(values, 'forecasting_retention_days', 180), 1),
                'standard': max(_int_value(values, 'hot_retention_days', 90), 1),
            }
            settings['failed_retention_days'] = max(_int_value(values, 'failed_retention_days', 90), 1)
            settings['preserve_result_references'] = True
        elif domain_name == 'generated_report':
            hot_days = max(_int_value(values, 'hot_retention_days', fallback.retention_days), 1)
            settings['failed_retention_days'] = max(_int_value(values, 'failed_retention_days', 30), 1)
            settings['archived_retention_days'] = max(
                _int_value(values, 'archived_retention_days', max(hot_days, 180)),
                hot_days,
            )
            settings['archive_binary_artifacts'] = True
            settings['protect_active_generation'] = True
            batch_size = max(100, min(batch_size, 2500))

        update_policy(
            domain=domain_name,
            fallback=fallback,
            enabled=values.get('enabled') == 'on',
            hot_retention_days=_int_value(values, 'hot_retention_days', fallback.retention_days),
            archive_retention_days=_int_value(values, 'archive_retention_days', fallback.archive_retention_days),
            batch_size=batch_size,
            operation_mode=str(values.get('operation_mode') or 'archive_and_cleanup'),
            schedule_enabled=(
                values.get('schedule_enabled') == 'on' and domain_name not in {'notification_delivery', 'audit_event'}
            ),
            schedule_hour=_int_value(values, 'schedule_hour', 2),
            schedule_minute=_int_value(values, 'schedule_minute', 0),
            protect_unreviewed=values.get('protect_unreviewed') == 'on',
            protected_max_days=(
                _int_value(values, 'protected_max_days', fallback.protected_max_days or fallback.retention_days)
                if domain_name == 'operational_activity'
                else None
            ),
            settings=settings,
        )
        committed = True
    except (_LifecyclePolicyRejected, SQLAlchemyError) as exc:
        failure = exc
    finally:
        if not committed:
            db.session.rollback()

    if failure is not None:
        current_app.logger.warning('Could not update data lifecycle policy (%s).', type(failure).__name__)
        return record_operational_activity(
            delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
            user_id=user_id,
            event_type='data_lifecycle_policy_update_failed',
            status='error',
            title='Data lifecycle policy update failed',
            message=(
                'This domain supports Archive Only; hot cleanup is not admitted.'
                if isinstance(failure, _LifecyclePolicyRejected)
                else 'KAORI could not confirm that the policy update was saved.'
            ),
            detail='Review the current policy and submitted values before retrying.',
            action_url=url_for('platform_operations.data_lifecycle.index', domain=domain_name),
            metadata={'domain': domain_name, 'error_type': type(failure).__name__},
        )

    return record_operational_activity(
        delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
        user_id=user_id,
        event_type='data_lifecycle_policy_updated',
        status='success',
        title='Data lifecycle policy updated',
        message=f'{domain_name.replace("_", " ").title()} now uses the updated retention and archive policy.',
        detail='The new boundary is applied by future previews and lifecycle jobs.',
        action_url=url_for('platform_operations.data_lifecycle.index', domain=domain_name),
        action_label='Open Data Lifecycle',
        action_icon='archive-restore',
        metadata={'domain': domain_name},
    )


def _lifecycle_execution_policy(domain_name: str, *, cleanup: bool) -> tuple[RetentionPolicy | None, str | None]:
    domain = get_archive_domain(domain_name)
    if cleanup and not getattr(domain, 'cleanup_supported', True):
        return None, 'cleanup_not_admitted'
    stored_policy = get_policy(domain_name)
    policy = domain.build_policy()
    if stored_policy is None or not policy.enabled:
        reason = 'policy_missing' if stored_policy is None else 'policy_disabled'
        return None, reason
    return policy, None


def queue_lifecycle_execution(*, domain_name: str, mode: str, user_id: int) -> dict[str, Any]:
    _check_audit_event_governance(domain_name, user_id)
    normalized_mode = str(mode or '').strip().lower()
    if normalized_mode not in {'archive_only', 'archive_and_cleanup'}:
        return record_operational_activity(
            delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
            user_id=user_id,
            event_type='data_lifecycle_execution_rejected',
            status='error',
            title='Data lifecycle execution was not queued',
            message='The requested lifecycle mode is not supported.',
            detail='Choose Archive Only or Archive & Cleanup. No archive was created and no hot record was removed.',
            action_url=url_for('platform_operations.data_lifecycle.index', domain=domain_name),
            metadata={'domain': domain_name, 'mode': normalized_mode or 'missing'},
        )

    cleanup = normalized_mode == 'archive_and_cleanup'
    queued: tuple[JobExecution, bool] | None = None
    reason: str | None = None
    failure: Exception | None = None
    completed = False
    try:
        policy, reason = _lifecycle_execution_policy(domain_name, cleanup=cleanup)
        if policy is not None:
            queued = enqueue_canonical_job(
                task=run_domain_retention_task,
                task_kwargs={
                    'domain_name': domain_name,
                    'cleanup': cleanup,
                    'trigger_type': 'manual',
                    'requested_by_user_id': user_id,
                },
                job_type='data_lifecycle',
                operation=normalized_mode,
                queue_name=str(current_app.config.get('RETENTION_CELERY_QUEUE', 'maintenance')),
                workload_class='maintenance',
                requested_by_user_id=user_id,
                resource_group=f'data-lifecycle:{domain_name}',
                scope_type='data_domain',
                scope_key=domain_name,
                parameters={
                    'domain': domain_name,
                    'mode': normalized_mode,
                    'retention_days': policy.retention_days,
                    'archive_retention_days': policy.archive_retention_days,
                },
                payload={'trigger_type': 'manual'},
                max_attempts=2,
            )
        completed = True
    except (ValueError, RuntimeError, CeleryError, KombuOperationalError, OSError, RedisError, SQLAlchemyError) as exc:
        # Dispatch uses RuntimeError for an unavailable storage guard/task ID,
        # job quotas, and other domain admission failures.
        failure = exc
    finally:
        if not completed:
            db.session.rollback()

    if failure is not None:
        error_type = type(failure).__name__
        current_app.logger.warning('Could not confirm data lifecycle queue submission (%s).', error_type)
        return record_operational_activity(
            delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
            user_id=user_id,
            event_type='data_lifecycle_execution_queue_failed',
            status='error',
            title='Data lifecycle queue submission not confirmed',
            message='KAORI could not confirm whether the request was queued.',
            detail='Check Jobs & Executions before submitting again.',
            action_url=url_for('jobs.executions'),
            metadata={'domain': domain_name, 'error_type': error_type},
        )

    # Feedback is not part of policy admission or the canonical dispatcher.
    if reason == 'cleanup_not_admitted':
        return record_operational_activity(
            delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
            user_id=user_id,
            event_type='data_lifecycle_execution_rejected',
            status='warning',
            title='Archive-only safety boundary',
            message='Hot cleanup is not admitted for this evidence domain.',
            detail='Use Archive Only. Verified archives do not authorize deletion of the committed hot records.',
            action_url=url_for('platform_operations.data_lifecycle.index', domain=domain_name),
            metadata={'domain': domain_name, 'mode': normalized_mode, 'reason': 'cleanup_not_admitted'},
        )
    if reason is not None:
        title = (
            'Data lifecycle policy is not persisted'
            if reason == 'policy_missing'
            else 'Data lifecycle policy is paused'
        )
        detail = (
            'Save the policy before execution so KAORI has an authoritative persisted lifecycle contract.'
            if reason == 'policy_missing'
            else ('Preview remains available while the policy is paused. Enable and save the policy before execution.')
        )
        return record_operational_activity(
            delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
            user_id=user_id,
            event_type='data_lifecycle_execution_rejected',
            status='warning',
            title=title,
            message=(
                f'{domain_name.replace("_", " ").title()} must have an enabled persisted policy '
                'before an archive job can be queued.'
            ),
            detail=detail,
            action_url=url_for('platform_operations.data_lifecycle.index', domain=domain_name),
            action_label='Review Data Lifecycle',
            action_icon='archive-restore',
            metadata={'domain': domain_name, 'mode': normalized_mode, 'reason': reason},
        )
    if queued is None:
        raise RuntimeError('Lifecycle dispatch did not return a job or a rejection reason.')

    job, created = queued
    return record_operational_activity(
        delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
        user_id=user_id,
        event_type='data_lifecycle_execution_requested',
        status='info',
        title='Data lifecycle execution queued' if created else 'Data lifecycle execution already active',
        message=(
            f'{domain_name.replace("_", " ").title()} archive processing was queued.'
            if created
            else (
                f'{domain_name.replace("_", " ").title()} already has an active lifecycle job; '
                'this request was attached to it.'
            )
        ),
        detail='KAORI writes and verifies the archive before cleanup can begin.',
        action_url=url_for('jobs.executions'),
        action_label='Open Jobs & Executions',
        action_icon='list-checks',
        metadata={
            'domain': domain_name,
            'mode': normalized_mode,
            'job_execution_id': job.id,
            'celery_task_id': job.celery_task_id,
            'created': created,
            # Foreground acknowledgment is a toast; the canonical job
            # already appears in Notification Deck → Active Work.
            'feedback_delivery': 'toast',
        },
    )


def verify_lifecycle_archive(*, archive_id: str, user_id: int) -> dict[str, Any]:
    artifact = db.session.get(ArchiveArtifact, archive_id)
    if artifact is not None:
        # Verify can mutate archive integrity/status metadata. Source authorization
        # must precede verification, even when a caller knows an unlisted UUID.
        _check_audit_event_governance(artifact.domain, user_id)
    failure: Exception | None = None
    verified = False
    result: dict[str, Any] = {}
    try:
        result = verify_archive_artifact(archive_id)
        verified = True
    except (
        LookupError,
        ValueError,
        RuntimeError,
        OSError,
        BotoCoreError,
        ClientError,
        RedisError,
        SQLAlchemyError,
    ) as exc:
        # The legacy reader still raises RuntimeError for unavailable storage
        # configuration; integrity failures and runtime fences also derive from it.
        failure = exc
    finally:
        if not verified:
            db.session.rollback()

    if failure is not None:
        current_app.logger.warning('Could not verify lifecycle archive (%s).', type(failure).__name__)
        return record_operational_activity(
            delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
            user_id=user_id,
            event_type='data_lifecycle_archive_verification_failed',
            status='error',
            title='Archive verification failed',
            message=f'The archive could not be verified because of {type(failure).__name__}.',
            detail='No hot record was modified.',
            action_url=url_for('platform_operations.data_lifecycle.index', tab='history'),
            metadata={
                'archive_id': archive_id,
                'error_type': type(failure).__name__,
                'feedback_delivery': 'toast',
            },
        )
    # The archive result is already committed. A feedback error must not
    # publish a conflicting verification failure or start another probe.
    return record_operational_activity(
        delivery_policy=OperationalDeliveryPolicy.DECK_ON_FAILURE,
        user_id=user_id,
        event_type='data_lifecycle_archive_verified',
        status='success',
        title='Archive verification completed',
        message='KAORI verified the archive data and manifest checksums.',
        detail='The archive remains available according to its domain archive-retention policy.',
        action_url=url_for('platform_operations.data_lifecycle.index', tab='history'),
        metadata={**result, 'feedback_delivery': 'toast'},
    )


def lifecycle_archive_download(archive_id: str, *, kind: str):
    return get_archive_download_path(archive_id, kind=kind)


class ArchiveStorageSubmissionError(Exception):
    """Preserve the failed application stage for bounded HTTP feedback."""

    def __init__(self, stage: str, error: Exception) -> None:
        super().__init__(stage)
        self.stage = stage
        self.error = error


@dataclass(slots=True)
class _ArchiveSubmission:
    stage: str


@contextmanager
def _archive_submission(stage: str = 'authorization') -> Iterator[_ArchiveSubmission]:
    submission = _ArchiveSubmission(stage)
    completed = False
    try:
        yield submission
        completed = True
    except (
        BadRequest,
        ValidationError,
        ValueError,
        RuntimeError,
        OSError,
        SQLAlchemyError,
        RedisError,
        CeleryError,
        KombuOperationalError,
    ) as exc:
        # The route exposes only approved stage/type messages. Keep the
        # underlying exception available to that mapper without chaining it.
        raise ArchiveStorageSubmissionError(submission.stage, exc) from None
    finally:
        if not completed:
            db.session.rollback()


def _storage_candidate_actor(
    *,
    actor_id: int,
    session_identifier: str | None,
    fresh: bool,
    values: MultiDict[str, str],
    simple_storage_configuration: bool = False,
) -> User:
    """Use the admitted local session for normal storage configuration."""
    validate_csrf(values.get('csrf_token'))
    presented_id, generation = parse_authenticated_user_identifier(session_identifier)
    actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
    if (
        not fresh
        and (not storage_configuration_available())
        or actor is None
        or (not actor.is_active)
        or actor.is_external
        or (actor.id != presented_id)
        or (actor.auth_session_version != generation)
        or (not actor.has_permission('platform_operations.manage_data_lifecycle'))
    ):
        raise ValueError('Unqualified actor.')
    if not (simple_storage_configuration and storage_configuration_available()):
        require_personal_factor_assurance(actor, values['current_password'], now=datetime.now(UTC), strict_primary=True)
    return actor


def _archive_configuration_epoch(values: MultiDict[str, str]) -> int:
    selection = runtime_status_selection('archive')
    epoch = int(values['epoch'])
    if selection is None or selection.source == 'fenced' or selection.epoch != epoch:
        raise ValueError('Archive storage authority changed. Refresh and retry.')
    return epoch


def _enqueue_storage_candidate_verification(revision: str, actor_id: int) -> tuple[JobExecution, bool]:
    """Dispatch the canonical verification for save-and-verify and explicit retry."""
    return enqueue_canonical_job(
        task=verify_archive_storage_candidate_task,
        task_kwargs={'revision': revision},
        job_type='data_lifecycle',
        operation='verify_storage_candidate',
        queue_name=str(current_app.config.get('RETENTION_CELERY_QUEUE', 'maintenance')),
        workload_class='maintenance',
        requested_by_user_id=actor_id,
        resource_group='archive-storage:s3-candidate',
        scope_type='archive_storage_candidate',
        scope_key='s3',
        parameters={'revision': revision},
        payload={'revision': revision},
        max_attempts=1,
        dispatch_options=JobDispatchOptions(
            soft_time_limit_seconds=90, hard_time_limit_seconds=120, require_registered_worker=True
        ),
    )


def _enqueue_archive_configuration(
    *,
    actor_id: int,
    auth_generation: int,
    epoch: int,
    backend: str,
    revision: str | None,
    local_path: str | None = None,
) -> tuple[JobExecution, bool]:
    payload = {
        'backend': backend,
        'revision': revision,
        'epoch': epoch,
        'auth_generation': auth_generation,
        'configuration_only': True,
        'local_path': local_path,
    }
    return enqueue_canonical_job(
        task=apply_archive_storage_task,
        task_kwargs={},
        job_type='data_lifecycle',
        operation='apply_archive_storage',
        queue_name=str(current_app.config.get('RETENTION_CELERY_QUEUE', 'maintenance')),
        workload_class='maintenance',
        requested_by_user_id=actor_id,
        resource_group='archive-storage:s3-candidate',
        scope_type='archive_storage_candidate',
        scope_key='apply',
        parameters=payload,
        payload=payload,
        max_attempts=1,
        dispatch_options=JobDispatchOptions(
            soft_time_limit_seconds=240, hard_time_limit_seconds=300, require_registered_worker=True
        ),
    )


def submit_archive_local_configuration(
    *, actor_id: int, session_identifier: str | None, fresh: bool, values: MultiDict[str, str], has_files: bool
) -> tuple[int, int]:
    with _archive_submission() as submission:
        if not storage_configuration_available():
            raise ValueError('PostgreSQL storage configuration is required.')
        actor = _storage_candidate_actor(
            actor_id=actor_id,
            session_identifier=session_identifier,
            fresh=fresh,
            values=values,
            simple_storage_configuration=True,
        )
        submission.stage = 'input'
        fields = {'csrf_token', 'epoch', 'local_path'}
        if set(values) != fields or has_files or any(len(values.getlist(key)) != 1 for key in fields):
            raise ValueError('Invalid storage configuration.')
        submission.stage = 'selection'
        epoch = _archive_configuration_epoch(values)
        submission.stage = 'local_destination'
        local_path = str(validate_managed_local_directory(values['local_path'].strip(), domain='archive'))
        actor_id, generation = (actor.id, actor.auth_session_version)
        submission.stage = 'audit'
        db.session.commit()
        submission.stage = 'dispatch'
        job, _created = _enqueue_archive_configuration(
            actor_id=actor_id,
            auth_generation=generation,
            epoch=epoch,
            backend='local',
            revision=None,
            local_path=local_path,
        )
        job_id = job.id
        return actor_id, job_id


def save_archive_storage_configuration(
    *,
    actor_id: int,
    session_identifier: str | None,
    fresh: bool,
    values: MultiDict[str, str],
    has_files: bool,
    load_uploaded_ca: Callable[[], bytes | None],
) -> tuple[int, int, str, bool, bool, int | None]:
    with _archive_submission() as submission:
        explicit_tls = storage_configuration_available()
        combined = explicit_tls and values.get('configure_and_verify') == 'true'
        actor = _storage_candidate_actor(
            actor_id=actor_id,
            session_identifier=session_identifier,
            fresh=fresh,
            values=values,
            simple_storage_configuration=combined,
        )
        fields = {
            'csrf_token',
            'revision',
            'endpoint_url',
            'bucket',
            'region',
            'prefix',
            'force_path_style',
            'access_key_id',
            'secret_access_key',
        }
        submission.stage = 'input'
        if explicit_tls:
            fields.add('trust_mode')
        activate = combined and values.get('activate_storage') == 'true'
        if combined:
            fields.add('configure_and_verify')
            if activate:
                fields.update({'activate_storage', 'epoch'})
        else:
            fields.add('current_password')
        adoption_fields = {'csrf_token', 'current_password', 'revision', 'adopt_existing'}
        submitted = set(values)
        if submitted not in (fields, adoption_fields) or any(len(values.getlist(key)) != 1 for key in submitted):
            raise ValueError('Invalid candidate input.')
        adopting = submitted == adoption_fields
        if storage_configuration_available() and adopting:
            raise ValueError('Invalid candidate input.')
        if activate:
            epoch = _archive_configuration_epoch(values)
        else:
            epoch = None
        if has_files and (adopting or not explicit_tls):
            raise ValueError('Unexpected storage CA file.')
        if adopting:
            if values['adopt_existing'] != 'true' or values['revision'] != '':
                raise ValueError('Legacy adoption requires an empty candidate.')
            revision = save_candidate(legacy_adoption_values('archive'))
        else:
            uploaded_ca = load_uploaded_ca() if explicit_tls else None
            revision = save_candidate(values)
            if explicit_tls:
                submission.stage = 'candidate_target'
                db.session.flush()
                stage_candidate_target(
                    'archive',
                    revision,
                    trust_mode=values['trust_mode'],
                    uploaded_ca=uploaded_ca,
                    require_custom_ca_file=True,
                )
        actor_id, generation = (actor.id, actor.auth_session_version)
        submission.stage = 'audit'
        stage_operational_activity(
            user_id=actor.id,
            event_type='archive_storage_database_candidate',
            status='info',
            title='Archive S3 Configuration Adopted' if adopting else 'Archive S3 candidate saved',
            message='Independent encrypted candidate saved; active Archive storage is unchanged.',
            metadata={
                'revision': revision,
                'outcome': 'legacy_adopted' if adopting else 'saved',
                'feedback_delivery': 'activity_center',
            },
        )
        db.session.commit()
        return actor_id, generation, revision, combined, activate, epoch


def dispatch_archive_candidate_configuration(
    *, actor_id: int, generation: int, revision: str, activate: bool, epoch: int | None
) -> tuple[JobExecution, bool]:
    with _archive_submission('dispatch'):
        if activate and epoch is not None:
            job, created = _enqueue_archive_configuration(
                actor_id=actor_id, auth_generation=generation, epoch=epoch, backend='s3', revision=revision
            )
        else:
            job, created = _enqueue_storage_candidate_verification(revision, actor_id)
        return job, created


def submit_archive_candidate_verification(
    *, actor_id: int, session_identifier: str | None, fresh: bool, values: MultiDict[str, str]
) -> tuple[int, str, JobExecution, bool]:
    with _archive_submission() as submission:
        simple_retry = storage_configuration_available() and values.get('simple_configuration') == 'true'
        actor = _storage_candidate_actor(
            actor_id=actor_id,
            session_identifier=session_identifier,
            fresh=fresh,
            values=values,
            simple_storage_configuration=simple_retry,
        )
        fields = {'csrf_token', 'revision'}
        fields.add('simple_configuration' if simple_retry else 'current_password')
        if set(values) != fields or any(len(values.getlist(key)) != 1 for key in fields):
            raise ValueError('Invalid verification input.')
        revision = values['revision']
        target_bound = stage_candidate_target('archive', revision)
        require_candidate_target(revision)
        actor_id = actor.id
        submission.stage = 'audit'
        stage_operational_activity(
            user_id=actor_id,
            event_type='archive_storage_database_candidate',
            status='info',
            title='Archive S3 candidate verification requested',
            message='Synthetic checksum verification requested; retention and historical artifacts are unchanged.',
            metadata={
                'revision': revision,
                'outcome': 'verification_requested',
                'target_authority_committed': target_bound,
            },
        )
        db.session.commit()
        submission.stage = 'dispatch'
        job, created = _enqueue_storage_candidate_verification(revision, actor_id)
        return actor_id, revision, job, created
