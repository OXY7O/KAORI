"""Prepare the exact result binding for a claimed read-only facts job (#4799).

There is no registered caller. Preparing a binding does not start the job,
admit a result key, accept a result, or permit remote execution.
"""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Unpack
from uuid import UUID

from sqlalchemy import select, text

from app.extensions.db import db
from app.infrastructure_automation.remote_facts_job_admission import _staged_parameters
from app.infrastructure_automation.remote_facts_preparation_context import _BoundFactsPreparation
from app.infrastructure_automation.remote_facts_worker_claim import (
    _CLAIM_ACTION,
    _CLAIM_TARGET,
    _consume_fingerprint,
    _qualify_job,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, review_remote_source_candidate
from app.infrastructure_automation.remote_result_attempt import RemoteResultAttempt
from app.infrastructure_automation.remote_result_handoff import RemoteResultBinding
from app.infrastructure_automation.remote_runtime_admission import _Scope, read_current_remote_runtime_admission
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence, _digest, _time
from app.infrastructure_automation.remote_runtime_preparation import (
    RemoteRuntimePreparation,
    resolve_current_runtime_preparation,
)
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint


@dataclass(frozen=True, slots=True, repr=False)
class PreparedRemoteFactsAttempt:
    attempt: RemoteResultAttempt
    binding: RemoteResultBinding
    targets: tuple[RemoteFactsTarget, ...]
    measurement: RuntimeMeasurementEvidence
    expires_at: datetime
    admission_fingerprint: str
    execution_authorized: bool = False


def _claim_is_current(
    *,
    job_public_id: str,
    scope: _Scope,
    claim_fingerprint: str,
    admission_fingerprint: str,
    consumption: str,
    parameter_fingerprint: str,
    expires_at: datetime,
) -> bool:
    records = (
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _CLAIM_TARGET, AuditEvent.target_id == job_public_id)
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    if len(records) != 1:
        return False
    row = records[0]
    record = row.metadata_json
    if row.action != _CLAIM_ACTION or row.actor_user_id != scope['maker_id'] or not isinstance(record, dict):
        return False
    recorded_at = _time(record.get('recorded_at'))
    return (
        record.get('claim_fingerprint') == claim_fingerprint
        and payload_fingerprint({key: val for key, val in record.items() if key != 'claim_fingerprint'})
        == claim_fingerprint
        and record.get('status') == 'worker_claim_staged'
        and record.get('job_public_id') == job_public_id
        and record.get('admission_fingerprint') == admission_fingerprint
        and record.get('consumption_fingerprint') == consumption
        and record.get('parameter_fingerprint') == parameter_fingerprint
        and record.get('expires_at') == expires_at.isoformat()
        and recorded_at is not None
        and recorded_at <= datetime.now(UTC) < expires_at
        and record.get('execution_authorized') is False
        and record.get('mutation_authorized') is False
    )


def _prepared_targets(preparation: RemoteRuntimePreparation) -> tuple[RemoteFactsTarget, ...]:
    targets = _qualified_targets(preparation.targets)
    return tuple(targets[alias] for alias in sorted(targets))


def _prepare_remote_facts_attempt(
    *,
    job_public_id: str,
    claim_fingerprint: str,
    source_path: str,
    _bound: _BoundFactsPreparation | None = None,
    **scope: Unpack[_Scope],
) -> PreparedRemoteFactsAttempt | None:
    """Re-derive context instead of trusting a result-supplied job or target.

    Caller supplies a trusted local source checkout and trusted worker
    identities. The future admitted owner must persist this attempt and
    bind an independently issued result key before executing anything.
    """
    try:
        admission_reader = _bound.read_admission if _bound is not None else read_current_remote_runtime_admission
        session = db.session()
        if (
            str(UUID(job_public_id)) != job_public_id
            or not _digest(claim_fingerprint)
            or not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
        ):
            return None
        # Canonical activation/authority locks precede the job row lock.
        evidence = admission_reader(**scope)
        preparation_reader = _bound.read_preparation if _bound is not None else resolve_current_runtime_preparation
        preparation = preparation_reader(**scope)
        if (
            evidence is None
            or preparation is None
            or preparation.fingerprint != evidence.preparation_fingerprint
            or evidence.expires_at > min(preparation.expires_at, preparation.measurement.expires_at)
        ):
            return None
        job = session.execute(
            select(JobExecution)
            .where(JobExecution.public_id == job_public_id)
            .with_for_update(of=JobExecution)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if job is None or not _qualify_job(job, scope, evidence):
            return None
        consumption = _consume_fingerprint(scope, evidence)
        if consumption is None:
            return None
        staged_fingerprint = payload_fingerprint(_staged_parameters(scope, evidence, consumption))
        if (
            job.parameter_fingerprint != staged_fingerprint
            or payload_fingerprint(job.payload_json) != staged_fingerprint
            or not _claim_is_current(
                job_public_id=job_public_id,
                scope=scope,
                claim_fingerprint=claim_fingerprint,
                admission_fingerprint=evidence.fingerprint,
                consumption=consumption,
                parameter_fingerprint=staged_fingerprint,
                expires_at=evidence.attempt_expires_at,
            )
        ):
            return None
        source = (
            _bound.read_source(source_path, **scope)
            if _bound is not None
            else review_remote_source_candidate(source_path)
        )
        if source is None or source.revision != REMOTE_CANDIDATE_SHA or source.execution_authorized is not False:
            return None
        targets = _prepared_targets(preparation)
        attempt = RemoteResultAttempt(
            actor_id=scope['maker_id'],
            connection_id=scope['connection_id'],
            attempt_nonce=secrets.token_hex(32),
            source_review_fingerprint=source.fingerprint,
            # The verified claim binds both the admitted worker and this job.
            worker_review_fingerprint=claim_fingerprint,
            # Preparation binds the exact ordered host membership and access.
            target_review_fingerprint=preparation.fingerprint,
            runtime_evidence_fingerprint=preparation.measurement.fingerprint,
        )
        binding = attempt.binding(job_public_id)
        if (
            (
                _bound.read_source(source_path, **scope)
                if _bound is not None
                else review_remote_source_candidate(source_path)
            )
            != source
            or admission_reader(**scope) != evidence
            or preparation_reader(**scope) != preparation
            or datetime.now(UTC) >= evidence.expires_at
        ):
            return None
        return PreparedRemoteFactsAttempt(
            attempt, binding, targets, preparation.measurement, evidence.attempt_expires_at, evidence.fingerprint
        )
    except Exception:
        return None
