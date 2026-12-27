"""Stage an undispatched read-only facts JobExecution and its one-use audit.

Private candidate for the admitted domain owner (#4799). No user route,
registered task, broker publish, credentials, provider I/O or arbitrary
playbook parameters. A row staged here cannot enter the result consumer.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Unpack

from app.common.job_execution_contract import REMOTE_PREFLIGHT_FACTS_OPERATION
from app.extensions.db import db
from app.infrastructure_automation.remote_facts_preparation_context import _BoundFactsPreparation
from app.infrastructure_automation.remote_runtime_admission import (
    RemoteRuntimeAdmissionEvidence,
    _Scope,
    read_current_remote_runtime_admission,
)
from app.infrastructure_automation.remote_runtime_consumption import _stage_runtime_admission_use
from app.infrastructure_automation.source import AutomationPilotDenied
from app.platform_operations.jobs.service import JobCreationSpec, stage_job_execution


@dataclass(frozen=True, slots=True, repr=False)
class StagedRemoteFactsJob:
    job_public_id: str
    expires_at: datetime
    execution_authorized: bool = False


def _staged_parameters(scope: _Scope, evidence: RemoteRuntimeAdmissionEvidence, consumption: str) -> dict[str, Any]:
    return {
        'schema_version': 1,
        'dispatch_state': 'not_dispatched',
        'connection_id': scope['connection_id'],
        'actor_id': scope['maker_id'],
        'request_fingerprint': scope['request_fingerprint'],
        'admission_fingerprint': evidence.fingerprint,
        'preparation_fingerprint': evidence.preparation_fingerprint,
        'consumption_fingerprint': consumption,
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _stage_remote_facts_job(
    *, _bound: _BoundFactsPreparation | None = None, **scope: Unpack[_Scope]
) -> StagedRemoteFactsJob | None:
    """Require fresh independent evidence and stage exactly one inert job.

    Caller owns the transaction. The savepoint prevents a partially
    staged use marker or orphaned job from surviving any denial. The
    reserved operation remains blocked in generic job lifecycle paths.
    """
    try:
        admission_reader = _bound.read_admission if _bound is not None else read_current_remote_runtime_admission
        session = db.session()
        if not session.in_transaction() or session.new or session.dirty or session.deleted:
            return None
        evidence = admission_reader(**scope)
        if evidence is None or datetime.now(UTC) >= evidence.expires_at:
            return None
        if evidence.runtime_activation_authorized or evidence.execution_authorized or evidence.mutation_authorized:
            return None
        connection_id = scope['connection_id']
        resource_group = f'kubespray:remote-preflight-facts:{connection_id}'
        with session.begin_nested():
            consumption = _stage_runtime_admission_use(
                expected_evidence=evidence, **({'_bound': _bound} if _bound is not None else {}), **scope
            )
            if consumption is None:
                raise AutomationPilotDenied('Runtime admission could not be consumed')
            parameters = _staged_parameters(scope, evidence, consumption)
            job, created = stage_job_execution(
                JobCreationSpec(
                    job_type='infrastructure_automation',
                    operation=REMOTE_PREFLIGHT_FACTS_OPERATION,
                    queue_name='automation',
                    workload_class='validation',
                    requested_by_user_id=scope['maker_id'],
                    integration_type='configuration_automation',
                    integration_instance_id=connection_id,
                    scope_type='ansible_source_connection',
                    scope_key=str(connection_id),
                    resource_group=resource_group,
                    deduplication_key=f'{resource_group}:admission',
                    parameters=parameters,
                    max_attempts=1,
                )
            )
            if not created:
                raise AutomationPilotDenied('Remote facts job already exists')
            # The generic staging helper allocates an ID, but no task may
            # be associated with this inert record before a separate claim.
            job.celery_task_id = None
            job.expires_at = evidence.attempt_expires_at
            job.progress_message = 'Awaiting independent worker claim; not dispatched'
            session.flush()
            final_evidence = admission_reader(**scope)
            if final_evidence != evidence or datetime.now(UTC) >= evidence.expires_at:
                raise AutomationPilotDenied('Runtime admission changed before job staging completed')
        return StagedRemoteFactsJob(job.public_id, evidence.attempt_expires_at)
    except Exception:
        return None
