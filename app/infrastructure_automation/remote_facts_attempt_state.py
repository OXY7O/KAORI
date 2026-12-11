"""Stage one selected facts attempt and consume only its authenticated result.

Internal #4799 candidates; no live caller, task registration, broker, SSH or
authority to start a job. The owning transaction alone may commit.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Unpack

from sqlalchemy import select, text

from app.extensions.db import db
from app.infrastructure_automation.remote_facts_attempt_binding import (
    PreparedRemoteFactsAttempt,
    _claim_is_current,
    _prepare_remote_facts_attempt,
    _prepared_targets,
)
from app.infrastructure_automation.remote_facts_job_admission import _staged_parameters
from app.infrastructure_automation.remote_facts_worker_claim import _consume_fingerprint
from app.infrastructure_automation.remote_preflight_source import (
    REMOTE_CANDIDATE_SHA,
    RemoteSourceReview,
    review_remote_source_candidate,
)
from app.infrastructure_automation.remote_result_attempt import RemoteResultAttempt
from app.infrastructure_automation.remote_result_stage import _stage_authenticated_result
from app.infrastructure_automation.remote_runtime_admission import (
    RemoteRuntimeAdmissionEvidence,
    _Scope,
    read_current_remote_runtime_admission,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest, _time
from app.infrastructure_automation.remote_runtime_preparation import (
    RemoteRuntimePreparation,
    resolve_current_runtime_preparation,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_TARGET = 'automation_remote_facts_attempt_prepared'
_ACTION = 'automation.remote.facts_attempt_prepared'


@dataclass(frozen=True, slots=True, repr=False)
class _AttemptAuthority:
    evidence: RemoteRuntimeAdmissionEvidence
    preparation: RemoteRuntimePreparation
    source: RemoteSourceReview


def _authority(scope: _Scope, source_path: str) -> _AttemptAuthority | None:
    evidence = read_current_remote_runtime_admission(**scope)
    preparation = resolve_current_runtime_preparation(**scope)
    if (
        evidence is None
        or preparation is None
        or evidence.preparation_fingerprint != preparation.fingerprint
        or not datetime.now(UTC)
        < evidence.expires_at
        <= min(preparation.expires_at, preparation.measurement.expires_at)
    ):
        return None
    source = review_remote_source_candidate(source_path)
    if source.revision != REMOTE_CANDIDATE_SHA or source.execution_authorized is not False:
        return None
    return _AttemptAuthority(evidence, preparation, source)


def _lock_job(job_public_id: str) -> JobExecution | None:
    return db.session.execute(
        select(JobExecution)
        .where(JobExecution.public_id == job_public_id)
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _attempt_rows(job_public_id: str) -> list[AuditEvent]:
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == job_public_id)
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _stage_remote_facts_attempt(
    *, job_public_id: str, claim_fingerprint: str, source_path: str, **scope: Unpack[_Scope]
) -> PreparedRemoteFactsAttempt | None:
    """Select only one nonce under the job lock; do not dispatch or start."""
    try:
        prepared = _prepare_remote_facts_attempt(
            job_public_id=job_public_id, claim_fingerprint=claim_fingerprint, source_path=source_path, **scope
        )
        if prepared is None:
            return None
        job = _lock_job(job_public_id)
        if job is None or _attempt_rows(job_public_id):
            return None
        material = {
            'schema_version': 1,
            'status': 'attempt_prepared',
            'job_public_id': job_public_id,
            'claim_fingerprint': claim_fingerprint,
            'admission_fingerprint': prepared.admission_fingerprint,
            'staged_parameter_fingerprint': job.parameter_fingerprint,
            'attempt_parameter_fingerprint': prepared.binding.parameter_fingerprint,
            'recorded_at': datetime.now(UTC).isoformat(),
            'expires_at': prepared.expires_at.isoformat(),
            'execution_authorized': False,
        }
        session = db.session()
        with session.begin_nested():
            job.payload_json = prepared.attempt.parameters()
            job.parameter_fingerprint = prepared.binding.parameter_fingerprint
            job.progress_message = 'Attempt prepared; awaiting independent start'
            session.add(
                AuditEvent(
                    actor_user_id=scope['maker_id'],
                    target_type=_TARGET,
                    target_id=job_public_id,
                    action=_ACTION,
                    summary='One read-only result attempt prepared; job not started.',
                    metadata_json={**material, 'record_fingerprint': payload_fingerprint(material)},
                )
            )
            session.flush()
            current = _authority(scope, source_path)
            if (
                current is None
                or current.evidence.fingerprint != prepared.admission_fingerprint
                or current.evidence.expires_at != prepared.expires_at
                or current.source.fingerprint != prepared.attempt.source_review_fingerprint
                or current.preparation.fingerprint != prepared.attempt.target_review_fingerprint
                or current.preparation.measurement != prepared.measurement
                or _prepared_targets(current.preparation) != prepared.targets
            ):
                raise AutomationPilotDenied('Prepared attempt authority changed')
        return prepared
    except Exception:
        return None


def _attempt_from_ledger(job: JobExecution, scope: _Scope, authority: _AttemptAuthority) -> RemoteResultAttempt | None:
    rows = _attempt_rows(job.public_id)
    if len(rows) != 1 or rows[0].actor_user_id != scope['maker_id'] or rows[0].action != _ACTION:
        return None
    record = rows[0].metadata_json
    if not isinstance(record, dict):
        return None
    material = {key: val for key, val in record.items() if key != 'record_fingerprint'}
    recorded_at = _time(record.get('recorded_at'))
    claim, expiry = record.get('claim_fingerprint'), authority.evidence.expires_at
    if (
        record.get('record_fingerprint') != payload_fingerprint(material)
        or record.get('status') != 'attempt_prepared'
        or record.get('job_public_id') != job.public_id
        or record.get('admission_fingerprint') != authority.evidence.fingerprint
        or record.get('execution_authorized') is not False
        or record.get('expires_at') != expiry.isoformat()
        or job.expires_at != expiry
        or recorded_at is None
        or job.started_at is None
        or not job.queued_at <= recorded_at <= job.started_at <= datetime.now(UTC) < expiry
        or not isinstance(claim, str)
        or not _digest(claim)
        or not isinstance(job.payload_json, dict)
    ):
        return None
    consumption = _consume_fingerprint(scope, authority.evidence)
    if consumption is None:
        return None
    staged = payload_fingerprint(_staged_parameters(scope, authority.evidence, consumption))
    if record.get('staged_parameter_fingerprint') != staged or not _claim_is_current(
        job_public_id=job.public_id,
        scope=scope,
        claim_fingerprint=claim,
        admission_fingerprint=authority.evidence.fingerprint,
        consumption=consumption,
        parameter_fingerprint=staged,
        expires_at=expiry,
    ):
        return None
    nonce = job.payload_json.get('attempt_nonce')
    if not isinstance(nonce, str) or not _digest(nonce):
        return None
    attempt = RemoteResultAttempt(
        actor_id=scope['maker_id'],
        connection_id=scope['connection_id'],
        attempt_nonce=nonce,
        source_review_fingerprint=authority.source.fingerprint,
        worker_review_fingerprint=claim,
        target_review_fingerprint=authority.preparation.fingerprint,
        runtime_evidence_fingerprint=authority.preparation.measurement.fingerprint,
    )
    expected = attempt.binding(job.public_id).parameter_fingerprint
    if record.get('attempt_parameter_fingerprint') != expected or job.parameter_fingerprint != expected:
        return None
    return attempt


def _stage_claimed_remote_facts_result(
    *, job_public_id: str, task_id: str, source_path: str, wire: bytes, **scope: Unpack[_Scope]
) -> str | None:
    """Stage partial evidence only for an independently started exact attempt."""
    try:
        session = db.session()
        if (
            not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
        ):
            return None
        authority = _authority(scope, source_path)
        if authority is None:
            return None
        job = _lock_job(job_public_id)
        if job is None or job.status != 'running' or job.celery_task_id != task_id:
            return None
        attempt = _attempt_from_ledger(job, scope, authority)
        if attempt is None:
            return None
        with session.begin_nested():
            result = _stage_authenticated_result(
                job_id=job.id,
                task_id=task_id,
                attempt=attempt,
                measurement=authority.preparation.measurement,
                targets=_prepared_targets(authority.preparation),
                wire=wire,
            )
            if _authority(scope, source_path) != authority:
                raise AutomationPilotDenied('Facts result authority changed before commit')
        return result
    except Exception:
        return None
