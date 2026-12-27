"""Private candidate partial-result staging boundary; no runtime registration.

Caller must own a clean PostgreSQL transaction and independently resolve
and lock canonical authority before supplying the attempt and measurement.
This is not the admitted consumer, an authorization API or a dispatcher.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.extensions.db import db
from app.infrastructure_automation.remote_attempt_authority import ConsumedAttemptAuthority
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_attempt import (
    RemoteResultAttempt,
    _lock_result_attempt,
    _match_attempt,
)
from app.infrastructure_automation.remote_result_key import verify_independently_bound_result
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from app.infrastructure_automation.source import AutomationPilotDenied
from app.platform_operations.jobs.service import _set_progress_metadata, _terminalize
from app.platform_operations.notifications.service import stage_operational_activity

RESULT_TYPE = 'automation_remote_preflight_facts_v1'
RESULT_EVENT = 'automation_remote_preflight_facts_observed'


def _stage_authenticated_result(
    *,
    job_id: int,
    task_id: str,
    attempt: RemoteResultAttempt,
    measurement: RuntimeMeasurementEvidence,
    targets: tuple[RemoteFactsTarget, ...],
    wire: bytes,
    _attempt_authority: ConsumedAttemptAuthority | None = None,
) -> str:
    """Stage result and audit together, never commit or grant authority.

    The caller must roll back on failure and commit immediately on success
    after its final canonical authority revalidation. No live resolver is
    wired in this candidate. A savepoint prevents partial staging on error.
    """
    session = db.session()
    job, binding = _lock_result_attempt(session, job_id=job_id, task_id=task_id, attempt=attempt, now=datetime.now(UTC))
    try:
        with session.begin_nested():
            now = datetime.now(UTC)
            if _match_attempt(job, task_id=task_id, attempt=attempt, now=now) != binding:
                raise AutomationPilotDenied('Remote facts result attempt changed')
            if job.started_at is None or job.expires_at is None:
                raise AutomationPilotDenied('Remote facts result window unavailable')
            result = verify_independently_bound_result(
                wire,
                binding=binding,
                measurement=measurement,
                targets=targets,
                not_before=job.started_at,
                not_after=job.expires_at,
                now=now,
                _attempt_authority=_attempt_authority,
            )
            stage_operational_activity(
                user_id=attempt.actor_id,
                event_type=RESULT_EVENT,
                status='success',
                title='Remote partial facts evidence recorded',
                message='Partial facts recorded; full preflight and execution authority remain unverified.',
                metadata={
                    'actor_user_id': attempt.actor_id,
                    'integration_instance_id': attempt.connection_id,
                    'job_execution_id': job.id,
                    'result_fingerprint': result.fingerprint,
                    'execution_authorized': False,
                    'full_preflight_verified': False,
                },
                delivery_policy='audit_only',
            )
            session.flush()
            final_now = datetime.now(UTC)
            final_result = verify_independently_bound_result(
                wire,
                binding=binding,
                measurement=measurement,
                targets=targets,
                not_before=job.started_at,
                not_after=job.expires_at,
                now=final_now,
                _attempt_authority=_attempt_authority,
            )
            if (
                final_result != result
                or _match_attempt(job, task_id=task_id, attempt=attempt, now=final_now) != binding
                or result.execution_authorized is not False
            ):
                raise AutomationPilotDenied('Remote facts result changed before staging')
            _terminalize(job, 'partially_succeeded')
            job.result_type = RESULT_TYPE
            job.result_summary_json = {
                **result.facts.committed_summary(),
                'result_fingerprint': result.fingerprint,
                'source_review_fingerprint': attempt.source_review_fingerprint,
                'worker_review_fingerprint': attempt.worker_review_fingerprint,
                'target_review_fingerprint': attempt.target_review_fingerprint,
                'runtime_evidence_fingerprint': attempt.runtime_evidence_fingerprint,
                'mutation_authorized': False,
                'remote_cessation_verified': False,
                'runtime_attestation_verified': False,
            }
            job.progress_message = 'Partial facts recorded'
            _set_progress_metadata(job, percent=100, stage='Completed', target='')
            session.flush()
        return result.fingerprint
    except Exception:
        raise AutomationPilotDenied('Remote facts result and audit staging unavailable or unqualified') from None
