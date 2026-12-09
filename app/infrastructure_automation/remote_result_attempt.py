"""Private candidate job/attempt lock for result consumption (#5559).

No creation, dispatch, authority resolution, job mutation or commit.
The future transaction owner must independently resolve fresh scope,
verify the result and stage terminal evidence and audit under this lock.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.common.job_execution_contract import REMOTE_PREFLIGHT_FACTS_OPERATION
from app.infrastructure_automation.remote_result_handoff import RemoteResultBinding, _binding
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint

# Reserved candidate identity, deliberately not registered for dispatch.
RESULT_OPERATION = REMOTE_PREFLIGHT_FACTS_OPERATION


@dataclass(frozen=True, slots=True, repr=False)
class RemoteResultAttempt:
    actor_id: int
    connection_id: int
    attempt_nonce: str
    source_review_fingerprint: str
    worker_review_fingerprint: str
    target_review_fingerprint: str
    runtime_evidence_fingerprint: str

    def parameters(self) -> dict[str, Any]:
        return {
            'schema_version': 1,
            'actor_id': self.actor_id,
            'connection_id': self.connection_id,
            'attempt_nonce': self.attempt_nonce,
            'source_review_fingerprint': self.source_review_fingerprint,
            'worker_review_fingerprint': self.worker_review_fingerprint,
            'target_review_fingerprint': self.target_review_fingerprint,
            'runtime_evidence_fingerprint': self.runtime_evidence_fingerprint,
            'execution_authorized': False,
            'mutation_authorized': False,
        }

    def binding(self, job_public_id: str) -> RemoteResultBinding:
        binding = RemoteResultBinding(
            job_public_id,
            self.attempt_nonce,
            payload_fingerprint(self.parameters()),
            self.source_review_fingerprint,
            self.worker_review_fingerprint,
            self.target_review_fingerprint,
            self.runtime_evidence_fingerprint,
        )
        _binding(binding)
        return binding


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Remote facts result attempt is unavailable or unqualified')


def _attempt_lifecycle_current(job: JobExecution, now: datetime) -> bool:
    return not (
        job.status != 'running'
        or job.max_attempts != 1
        or job.attempt_count != 1
        or job.cancel_requested_at is not None
        or job.completed_at is not None
        or job.result_summary_json is not None
        or job.result_reference is not None
        or job.result_type is not None
        or not job.active_deduplication_key
        or job.started_at is None
        or job.expires_at is None
        or any(value.utcoffset() is None for value in (job.queued_at, job.started_at, job.expires_at))
        or not job.queued_at <= job.started_at <= now < job.expires_at
    )


def _match_attempt(
    job: JobExecution | None, *, task_id: str, attempt: RemoteResultAttempt, now: datetime
) -> RemoteResultBinding:
    if (
        job is None
        or type(attempt) is not RemoteResultAttempt
        or type(attempt.actor_id) is not int
        or attempt.actor_id <= 0
        or type(attempt.connection_id) is not int
        or attempt.connection_id <= 0
        or type(task_id) is not str
        or not 0 < len(task_id) <= 64
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or job.celery_task_id != task_id
        or job.requested_by_user_id != attempt.actor_id
        or job.integration_instance_id != attempt.connection_id
        or job.operation != RESULT_OPERATION
        or job.integration_type != 'configuration_automation'
        or job.job_type != 'infrastructure_automation'
        or job.queue_name != 'automation'
        or job.workload_class != 'validation'
        or job.scope_type != 'ansible_source_connection'
        or job.scope_key != str(attempt.connection_id)
        or job.resource_group != f'kubespray:remote-preflight-facts:{attempt.connection_id}'
        or not _attempt_lifecycle_current(job, now)
    ):
        raise _deny()
    binding = attempt.binding(job.public_id)
    payload = job.payload_json
    if (
        not isinstance(payload, dict)
        or job.parameter_fingerprint != binding.parameter_fingerprint
        or payload_fingerprint({key: value for key, value in payload.items() if key != '_progress'})
        != binding.parameter_fingerprint
    ):
        raise _deny()
    return binding


def _lock_result_attempt(
    session: Session, *, job_id: int, task_id: str, attempt: RemoteResultAttempt, now: datetime
) -> tuple[JobExecution, RemoteResultBinding]:
    """Require caller-owned read-committed PostgreSQL transaction.

    The returned row is locked until caller commit/rollback. This helper
    does not consume or authenticate a result; the caller must revalidate
    current authority and time after locking, then stage one atomic write.
    Never use the existing review job or a mutable payload as authority.
    """
    if (
        type(job_id) is not int
        or job_id <= 0
        or not session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or session.get_bind().dialect.name != 'postgresql'
        or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
    ):
        raise _deny()
    job = session.execute(
        select(JobExecution)
        .where(JobExecution.id == job_id)
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    binding = _match_attempt(job, task_id=task_id, attempt=attempt, now=now)
    if job is None:
        raise _deny()
    return job, binding
