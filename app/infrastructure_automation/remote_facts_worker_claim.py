"""Private one-worker claim boundary for the undispatched facts job (#4799).

Caller must supply trusted local worker/runtime identities, never broker or
browser claims. This is a provisional claim, not a broker delivery, remote
transport permit, or running attempt. No live entry point is registered.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Unpack
from uuid import UUID

from sqlalchemy import select, text

from app.common.job_execution_contract import REMOTE_PREFLIGHT_FACTS_OPERATION
from app.extensions.db import db
from app.infrastructure_automation.remote_facts_job_admission import _staged_parameters
from app.infrastructure_automation.remote_facts_preparation_context import _BoundFactsPreparation
from app.infrastructure_automation.remote_runtime_admission import (
    RemoteRuntimeAdmissionEvidence,
    _Scope,
    read_current_remote_runtime_admission,
)
from app.infrastructure_automation.remote_runtime_consumption import _USE_ACTION, _USE_TARGET
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.serialization import to_json_compatible

_CLAIM_TARGET = 'automation_remote_facts_worker_claim'
_CLAIM_ACTION = 'automation.remote.facts_worker_claim_staged'


@dataclass(frozen=True, slots=True, repr=False)
class StagedRemoteFactsWorkerClaim:
    job_public_id: str
    fingerprint: str
    expires_at: datetime
    execution_authorized: bool = False


def _qualify_job(job: JobExecution | None, scope: _Scope, evidence: RemoteRuntimeAdmissionEvidence) -> bool:
    connection_id = scope['connection_id']
    resource_group = f'kubespray:remote-preflight-facts:{connection_id}'
    return job is not None and (
        job.operation == REMOTE_PREFLIGHT_FACTS_OPERATION
        and job.job_type == 'infrastructure_automation'
        and job.queue_name == 'automation'
        and job.workload_class == 'validation'
        and job.integration_type == 'configuration_automation'
        and job.integration_instance_id == connection_id
        and job.requested_by_user_id == scope['maker_id']
        and job.scope_type == 'ansible_source_connection'
        and job.scope_key == str(connection_id)
        and job.resource_group == resource_group
        and job.deduplication_key == job.active_deduplication_key == f'{resource_group}:admission'
        and job.status == 'queued'
        and job.attempt_count == 0
        and job.max_attempts == 1
        and all(
            value is None
            for value in (
                job.celery_task_id,
                job.cancel_requested_at,
                job.completed_at,
                job.started_at,
                job.heartbeat_at,
                job.result_type,
                job.result_reference,
                job.result_summary_json,
            )
        )
        and job.expires_at == evidence.attempt_expires_at
        and job.queued_at <= datetime.now(UTC) < evidence.attempt_expires_at
        and isinstance(job.payload_json, dict)
    )


def _consume_fingerprint(scope: _Scope, evidence: RemoteRuntimeAdmissionEvidence) -> str | None:
    rows = (
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _USE_TARGET, AuditEvent.target_id == scope['request_fingerprint'])
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    if len(rows) != 1:
        return None
    entry = rows[0]
    record = entry.metadata_json
    if entry.action != _USE_ACTION or entry.actor_user_id != scope['checker_id'] or not isinstance(record, dict):
        return None
    fingerprint = record.get('consumption_fingerprint')
    if (
        not isinstance(fingerprint, str)
        or not _digest(fingerprint)
        or payload_fingerprint({key: value for key, value in record.items() if key != 'consumption_fingerprint'})
        != fingerprint
        or record.get('status') != 'admission_use_staged'
        or record.get('connection_id') != scope['connection_id']
        or record.get('maker_id') != scope['maker_id']
        or record.get('checker_id') != scope['checker_id']
        or record.get('request_fingerprint') != scope['request_fingerprint']
        or record.get('admission_fingerprint') != evidence.fingerprint
        or record.get('preparation_fingerprint') != evidence.preparation_fingerprint
        or record.get('expires_at') != evidence.attempt_expires_at.isoformat()
        or record.get('attempt_authority')
        != (to_json_compatible(evidence.attempt_authority) if evidence.attempt_authority is not None else None)
        or any(
            record.get(flag) is not False
            for flag in ('runtime_activation_authorized', 'execution_authorized', 'mutation_authorized')
        )
    ):
        return None
    return fingerprint


def _stage_remote_facts_worker_claim(
    *, job_public_id: str, _bound: _BoundFactsPreparation | None = None, **scope: Unpack[_Scope]
) -> StagedRemoteFactsWorkerClaim | None:
    """Stage one claim against the exact job/approval without changing job status."""
    try:
        admission_reader = _bound.read_admission if _bound is not None else read_current_remote_runtime_admission
        session = db.session()
        if (
            str(UUID(job_public_id)) != job_public_id
            or not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
        ):
            return None
        # Canonical request/authority locks precede the job row lock.
        evidence = admission_reader(**scope)
        if evidence is None:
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
        expected = payload_fingerprint(_staged_parameters(scope, evidence, consumption))
        if job.parameter_fingerprint != expected or payload_fingerprint(job.payload_json) != expected:
            return None
        if (
            session.execute(
                select(AuditEvent.id)
                .where(AuditEvent.target_type == _CLAIM_TARGET, AuditEvent.target_id == job_public_id)
                .limit(1)
            ).first()
            is not None
        ):
            return None
        if admission_reader(**scope) != evidence:
            return None
        now = datetime.now(UTC)
        if now >= evidence.expires_at:
            return None
        material = {
            'schema_version': 1,
            'status': 'worker_claim_staged',
            'job_public_id': job_public_id,
            'admission_fingerprint': evidence.fingerprint,
            'consumption_fingerprint': consumption,
            'parameter_fingerprint': expected,
            'recorded_at': now.isoformat(),
            'expires_at': evidence.attempt_expires_at.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        fingerprint = payload_fingerprint(material)
        with session.begin_nested():
            session.add(
                AuditEvent(
                    actor_user_id=scope['maker_id'],
                    target_type=_CLAIM_TARGET,
                    target_id=job_public_id,
                    action=_CLAIM_ACTION,
                    summary='Remote facts worker claim staged; no transport authority.',
                    metadata_json={**material, 'claim_fingerprint': fingerprint},
                )
            )
            session.flush()
            if admission_reader(**scope) != evidence or datetime.now(UTC) >= evidence.expires_at:
                raise AutomationPilotDenied('Worker claim evidence is no longer current')
        return StagedRemoteFactsWorkerClaim(job_public_id, fingerprint, evidence.attempt_expires_at)
    except Exception:
        return None
