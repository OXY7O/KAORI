"""Application-owned Report Storage configuration transactions."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from celery.exceptions import CeleryError
from flask import current_app
from flask_wtf.csrf import validate_csrf
from kombu.exceptions import OperationalError as KombuOperationalError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest
from wtforms.validators import ValidationError

from app.access.authentication.mfa.service import require_personal_factor_assurance
from app.access.authentication.session import parse_authenticated_user_identifier
from app.artifact_storage.configuration import configuration_presentation
from app.artifact_storage.database_cutover import stage_candidate_target
from app.artifact_storage.legacy_adoption import legacy_adoption_values
from app.artifact_storage.runtime_lock import (
    development_report_storage,
    runtime_status_selection,
    storage_configuration_available,
)
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    qualify_report_s3_credential_payload,
)
from app.models.job import JobExecution
from app.models.user import User
from app.platform_operations.notifications.service import stage_operational_activity
from app.reports.domain_policy import stage_report_domain_policy
from app.reports.storage import publication_handoff as handoff
from app.reports.storage.database_candidate import require_candidate_target, save_candidate
from app.reports.storage.jobs import (
    ReportStorageRecoveryOptions,
    enqueue_report_storage_candidate_verification,
    enqueue_report_storage_recovery,
)
from app.reports.storage.transactions import rollback_incomplete_storage_transaction


class ReportStorageSubmissionError(Exception):
    """Preserve the failed application stage for bounded HTTP feedback."""

    def __init__(self, stage: str, error: Exception) -> None:
        super().__init__(stage)
        self.stage = stage
        self.error = error


def _candidate_actor(
    *,
    actor_id: int,
    session_identifier: object,
    fresh: bool,
    values: MultiDict[str, str],
    allow_development_reauthentication: bool = False,
    simple_development_storage: bool = False,
) -> User:
    """Require fresh primary proof on every storage mutation.

    In DEV, the submitted current password provides that proof even when
    Flask-Login has marked an otherwise admitted session nonfresh. Do not
    promote global session freshness or change other domain policies.
    """
    validate_csrf(values.get('csrf_token'))
    presented_id, generation = parse_authenticated_user_identifier(session_identifier)
    actor = db.session.get(User, actor_id, with_for_update={'of': User}, populate_existing=True)
    if (
        (
            not fresh
            and not (simple_development_storage and storage_configuration_available())
            and not (allow_development_reauthentication and development_report_storage())
        )
        or actor is None
        or not actor.is_active
        or actor.is_external
        or actor.id != presented_id
        or actor.auth_session_version != generation
        or not actor.has_permission('reports.manage_storage')
    ):
        raise ValueError('Unqualified actor')
    if not (simple_development_storage and storage_configuration_available()):
        require_personal_factor_assurance(actor, values['current_password'], now=datetime.now(UTC), strict_primary=True)
    return actor


def submit_report_credential_publication(
    *, actor_id: int, session_identifier: object, fresh: bool, values: MultiDict[str, str]
) -> tuple[handoff.PublicationIntent, bool]:
    with rollback_incomplete_storage_transaction(db.session.rollback):
        validate_csrf(values.get('csrf_token'))
        approved = handoff.intent()
        if (
            approved is None
            or approved.actor != actor_id
            or not handoff.socket_ready(approved)
            or not fresh
            or current_app.config.get('REPORT_STORAGE_BACKEND') != 'local'
            or set(values) != {'csrf_token', 'current_password', 'access_key_id', 'secret_access_key'}
            or any(len(values.getlist(key)) != 1 for key in values)
        ):
            raise ValueError('Unqualified publication request')
        payload = {
            'schema': SCHEMA,
            'access_key_id': values['access_key_id'],
            'secret_access_key': values['secret_access_key'],
        }
        qualify_report_s3_credential_payload(payload)
        presented_id, generation = parse_authenticated_user_identifier(session_identifier)
        actor = db.session.get(User, actor_id, with_for_update=True, populate_existing=True)
        if (
            actor is None
            or not actor.is_active
            or actor.id != presented_id
            or actor.auth_session_version != generation
            or not actor.has_permission('reports.manage_storage')
        ):
            raise ValueError('Unqualified actor')
        require_personal_factor_assurance(actor, values['current_password'], now=datetime.now(UTC), strict_primary=True)
        stage_operational_activity(
            user_id=actor_id,
            event_type='report_storage_publication',
            status='info',
            title='Report credential publication requested',
            message='An independently approved one-shot publication was requested.',
            metadata={'operation': approved.operation, 'cluster_id': approved.cluster, 'outcome': 'attempted'},
        )
        db.session.commit()
    try:
        published = handoff.submit(approved, dict(payload))
    except Exception:
        published = False
    return approved, published


def submit_report_s3_configuration(
    *,
    actor_id: int,
    session_identifier: object,
    fresh: bool,
    values: MultiDict[str, str],
    load_uploaded_ca: Callable[[], bytes | None],
) -> tuple[int, int]:
    stage = 'authorization'
    completed = False
    try:
        actor = _candidate_actor(
            actor_id=actor_id,
            session_identifier=session_identifier,
            fresh=fresh,
            values=values,
            allow_development_reauthentication=True,
            simple_development_storage=True,
        )
        stage = 'input'
        fields = {
            'csrf_token',
            'configure_and_verify',
            'revision',
            'endpoint_url',
            'bucket',
            'region',
            'prefix',
            'force_path_style',
            'access_key_id',
            'secret_access_key',
            'trust_mode',
        }
        submitted = set(values)
        fields.add('epoch')
        if submitted != fields or any(len(values.getlist(key)) != 1 for key in submitted):
            raise ValueError('Invalid S3 configuration.')
        stage = 'candidate_target'
        uploaded_ca = load_uploaded_ca()
        stage = 'selection'
        selection = runtime_status_selection('report')
        if (
            selection is None
            or selection.source not in {'legacy', 'committed'}
            or str(selection.epoch) != values['epoch']
        ):
            raise ValueError('Storage configuration changed or is busy.')
        stage = 'candidate_save'
        revision = save_candidate(values)
        db.session.flush()
        stage = 'candidate_target'
        stage_candidate_target(
            'report',
            revision,
            trust_mode=values['trust_mode'],
            uploaded_ca=uploaded_ca,
            require_custom_ca_file=True,
        )
        actor_id, generation = actor.id, actor.auth_session_version
        stage = 'audit'
        stage_operational_activity(
            user_id=actor_id,
            event_type='report_storage_database_candidate',
            status='info',
            title='Report Storage Configuration Requested',
            message='Encrypted S3 configuration saved for worker verification and activation.',
            metadata={'revision': revision, 'backend': 's3', 'trust_mode': values['trust_mode']},
        )
        db.session.commit()
        stage = 'dispatch'
        outcome = enqueue_report_storage_recovery(
            revision=revision,
            epoch=selection.epoch,
            backend='s3',
            requested_by_user_id=actor_id,
            auth_generation=generation,
            options=ReportStorageRecoveryOptions(verify_candidate=True, configuration_only=True),
        )
        if outcome.job is None:
            raise ValueError('Storage verification was not queued.')
        job_id = outcome.job.id
        completed = True
        return actor_id, job_id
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
        raise ReportStorageSubmissionError(stage, exc) from None
    finally:
        if not completed:
            db.session.rollback()


def save_report_storage_candidate(
    *, actor_id: int, session_identifier: object, fresh: bool, values: MultiDict[str, str]
) -> dict[str, Any]:
    with rollback_incomplete_storage_transaction(db.session.rollback):
        actor = _candidate_actor(
            actor_id=actor_id,
            session_identifier=session_identifier,
            fresh=fresh,
            values=values,
            allow_development_reauthentication=True,
        )
        fields = {
            'csrf_token',
            'current_password',
            'revision',
            'endpoint_url',
            'bucket',
            'region',
            'prefix',
            'force_path_style',
            'access_key_id',
            'secret_access_key',
        }
        adoption_fields = {'csrf_token', 'current_password', 'revision', 'adopt_existing'}
        submitted = set(values)
        if submitted not in (fields, adoption_fields) or any(len(values.getlist(key)) != 1 for key in submitted):
            raise ValueError('Invalid candidate input.')
        adopting = submitted == adoption_fields
        if adopting:
            if storage_configuration_available():
                raise ValueError('Enter the S3 credential pair directly.')
            if values['adopt_existing'] != 'true' or values['revision'] != '':
                raise ValueError('Legacy adoption requires an empty candidate.')
            revision = save_candidate(legacy_adoption_values('report'))
        else:
            revision = save_candidate(values)
        feedback = stage_operational_activity(
            user_id=actor.id,
            event_type='report_storage_database_candidate',
            status='info',
            title='Report S3 Configuration Adopted' if adopting else 'Report S3 candidate saved',
            message='Encrypted candidate saved. Active storage remains unchanged.',
            metadata={
                'revision': revision,
                'outcome': 'legacy_adopted' if adopting else 'saved',
                'feedback_delivery': 'toast',
            },
        )
        db.session.commit()
        return feedback


def submit_report_candidate_verification(
    *, actor_id: int, session_identifier: object, fresh: bool, values: MultiDict[str, str]
) -> tuple[int, str, JobExecution | None, bool]:
    with rollback_incomplete_storage_transaction(db.session.rollback):
        actor = _candidate_actor(
            actor_id=actor_id,
            session_identifier=session_identifier,
            fresh=fresh,
            values=values,
            allow_development_reauthentication=True,
        )
        fields = {'csrf_token', 'current_password', 'revision'}
        if set(values) != fields or any(len(values.getlist(key)) != 1 for key in fields):
            raise ValueError('Invalid candidate verification input')
        revision = values['revision']
        target_bound = stage_candidate_target('report', revision)
        require_candidate_target(revision)
        actor_id = actor.id
        # Release the user lock before canonical job dispatch.
        stage_operational_activity(
            user_id=actor_id,
            event_type='report_storage_database_candidate',
            status='info',
            title='Report S3 candidate verification requested',
            message='Worker verification requested for an inactive candidate.',
            metadata={
                'revision': revision,
                'outcome': 'verification_requested',
                'target_authority_committed': target_bound,
            },
        )
        db.session.commit()
        outcome = enqueue_report_storage_candidate_verification(revision=revision, requested_by_user_id=actor_id)
        job, created = outcome.job, outcome.created
        return actor_id, revision, job, created


def save_report_policy_configuration(
    *, actor_id: int, session_identifier: object, fresh: bool, values: MultiDict[str, str]
) -> dict[str, Any]:
    stage = 'authorization'
    completed = False
    try:
        actor = _candidate_actor(
            actor_id=actor_id,
            session_identifier=session_identifier,
            fresh=fresh,
            values=values,
            allow_development_reauthentication=True,
        )
        if not actor.has_permission('reports.manage_schedules'):
            raise ValueError('Schedule policy authorization is required.')
        stage = 'input'
        expected = {'csrf_token', 'current_password', 'revision', 'schedule_timezone', 'pdf_classification'}
        if set(values) != expected or any(len(values.getlist(key)) != 1 for key in expected):
            raise ValueError('Invalid report policy input.')
        stage = 'policy'
        policy = stage_report_domain_policy(
            expected_revision=int(values['revision']),
            schedule_timezone=values['schedule_timezone'],
            pdf_classification=values['pdf_classification'],
        )
        stage = 'audit'
        feedback = stage_operational_activity(
            user_id=actor.id,
            event_type='report_domain_policy',
            status='success',
            title='Report Domain Policy Saved',
            message='New schedule defaults and PDF publication classification now use committed configuration.',
            metadata={
                'revision': policy.revision,
                'schedule_timezone': policy.schedule_timezone,
                'pdf_classification': policy.pdf_classification,
                'feedback_delivery': 'toast',
            },
        )
        db.session.commit()
        completed = True
        return feedback
    except (BadRequest, ValidationError, ValueError, OSError, SQLAlchemyError) as exc:
        raise ReportStorageSubmissionError(stage, exc) from None
    finally:
        if not completed:
            db.session.rollback()


def submit_report_local_configuration(
    *, actor_id: int, session_identifier: object, fresh: bool, values: MultiDict[str, str], has_files: bool
) -> tuple[int, int]:
    stage = 'authorization'
    completed = False
    try:
        if not storage_configuration_available():
            raise ValueError('PostgreSQL storage configuration is required.')
        actor = _candidate_actor(
            actor_id=actor_id,
            session_identifier=session_identifier,
            fresh=fresh,
            values=values,
            simple_development_storage=True,
        )
        stage = 'input'
        fields = {'csrf_token', 'revision', 'epoch', 'backend', 'simple_configuration', 'local_path'}
        if (
            set(values) != fields
            or has_files
            or any(len(values.getlist(key)) != 1 for key in fields)
            or values['simple_configuration'] != 'true'
            or values['backend'] != 'local'
            or values['revision'] != ''
        ):
            raise ValueError('Invalid storage configuration.')
        local_path = values['local_path'].strip()
        from app.reports.storage.local_configuration import validate_local_directory_boundary

        stage = 'local_destination'
        validate_local_directory_boundary(local_path)
        stage = 'selection'
        posture = configuration_presentation('report')
        if not posture or posture.get('job_active') or values['epoch'] != str(posture['epoch']):
            raise ValueError('Storage configuration changed or is busy.')
        actor_id, generation = actor.id, actor.auth_session_version
        epoch = int(posture['epoch'])
        stage = 'audit'
        stage_operational_activity(
            user_id=actor_id,
            event_type='report_storage_transition',
            status='info',
            title='Report Storage Configuration Requested',
            message='The managed Local destination will be verified before activation.',
            metadata={'backend': 'local', 'epoch': epoch},
        )
        db.session.commit()
        stage = 'dispatch'
        outcome = enqueue_report_storage_recovery(
            revision='',
            epoch=epoch,
            backend='local',
            requested_by_user_id=actor_id,
            auth_generation=generation,
            options=ReportStorageRecoveryOptions(local_path=local_path, configuration_only=True),
        )
        if outcome.job is None:
            raise ValueError('Storage verification was not queued.')
        job_id = outcome.job.id
        completed = True
        return actor_id, job_id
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
        raise ReportStorageSubmissionError(stage, exc) from None
    finally:
        if not completed:
            db.session.rollback()


def submit_historical_report_reconnect(
    *, actor_id: int, session_identifier: object, fresh: bool, values: MultiDict[str, str], report_id: int
) -> tuple[int, int]:
    from app.artifact_storage.runtime_lock import runtime_selection, storage_runtime_lock
    from app.reports.storage.historical_recovery import stage_reconnect
    from app.reports.storage.jobs import enqueue_historical_report_reconnect

    with rollback_incomplete_storage_transaction(db.session.rollback):
        if not development_report_storage():
            raise ValueError('Historical reconnect requires DEV PostgreSQL.')
        fields = {'csrf_token', 'reconnect_scope'}
        submitted = set(values)
        if submitted not in (fields, fields | {'reader_access_key', 'reader_secret_key'}) or any(
            len(values.getlist(name)) != 1 for name in submitted
        ):
            raise ValueError('Historical recovery input is unqualified.')
        with storage_runtime_lock('report'):
            actor = _candidate_actor(
                actor_id=actor_id,
                session_identifier=session_identifier,
                fresh=fresh,
                values=values,
                allow_development_reauthentication=True,
                simple_development_storage=True,
            )
            selected = runtime_selection('report')
            scope = values['reconnect_scope']
            revision = stage_reconnect(
                report_id,
                scope,
                access_key=values.get('reader_access_key', ''),
                secret_key=values.get('reader_secret_key', ''),
                selection=selected,
            )
            actor_id, generation = actor.id, actor.auth_session_version
            stage_operational_activity(
                user_id=actor_id,
                event_type='report_storage_transition',
                status='info',
                title='Historical Report Recovery Requested',
                message='Original reader staged for exact object readback. Active storage remains unchanged.',
                metadata={'report_id': report_id, 'scope': scope, 'reader_revision': revision},
            )
            db.session.commit()
            outcome = enqueue_historical_report_reconnect(
                report_id=report_id,
                scope=scope,
                reader_revision=revision,
                epoch=selected.epoch,
                requested_by_user_id=actor_id,
                auth_generation=generation,
            )
            if (
                outcome.job is None
                or outcome.job.requested_by_user_id != actor_id
                or (outcome.job.payload_json or {}).get('reconnect_report_id') != report_id
            ):
                raise ValueError('Historical recovery was not queued.')
        return actor_id, outcome.job.id
