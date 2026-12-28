"""Private, unwired candidate technical partial-result transaction.

The future domain owner must independently resolve and lock current
canonical authority before supplying the reader. No dispatch registration,
live authority reader, execution permission or full preflight gate exists.
Caller owns transaction commit/rollback and must preserve lock order.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select, text

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_attempt import _attempt_lifecycle_current
from app.infrastructure_automation.remote_technical_context import TechnicalReviewContext
from app.infrastructure_automation.remote_technical_independent_witness import TechnicalWitnessInput
from app.infrastructure_automation.remote_technical_result_binding import (
    TECHNICAL_RESULT_OPERATION,
    TechnicalResultBinding,
)
from app.infrastructure_automation.remote_technical_summary import qualify_technical_partial_summary
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.service import _set_progress_metadata, _terminalize
from app.platform_operations.notifications.service import stage_operational_activity

TECHNICAL_PARTIAL_RESULT_TYPE = 'automation_kubespray_technical_observations_v1'
TECHNICAL_RESULT_EVENT = 'automation_technical_observations_recorded'


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalStageAuthority:
    context: TechnicalReviewContext
    attempt_authority_fingerprint: str
    root_public_key: bytes
    receipt_wire: bytes
    clock_reference_wire: bytes | None = None
    clock_observer_key: Ed25519PublicKey | None = None
    clock_reference_authority_ref: str | None = None
    witnesses: tuple[tuple[str, TechnicalWitnessInput], ...] = ()


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Technical partial result staging is unavailable or unqualified')


def _match_technical_attempt(
    job: JobExecution | None, *, task_id: str, binding: TechnicalResultBinding, now: datetime
) -> TechnicalResultBinding:
    if (
        job is None
        or type(binding) is not TechnicalResultBinding
        or type(task_id) is not str
        or not 0 < len(task_id) <= 64
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or job.public_id != binding.job_public_id
        or job.celery_task_id != task_id
        or job.requested_by_user_id != binding.actor_id
        or job.integration_instance_id != binding.connection_id
        or job.operation != TECHNICAL_RESULT_OPERATION
        or job.integration_type != 'configuration_automation'
        or job.job_type != 'infrastructure_automation'
        or job.queue_name != 'automation'
        or job.workload_class != 'validation'
        or job.scope_type != 'ansible_source_connection'
        or job.scope_key != str(binding.connection_id)
        or job.resource_group != f'kubespray:technical-observations:{binding.connection_id}'
        or not _attempt_lifecycle_current(job, now)
    ):
        raise _deny()
    parameter = binding.statement()['parameter_fingerprint']
    if (
        not isinstance(job.payload_json, dict)
        or job.parameter_fingerprint != parameter
        or payload_fingerprint({key: value for key, value in job.payload_json.items() if key != '_progress'})
        != parameter
    ):
        raise _deny()
    return binding


def _authority_identity(
    authority: TechnicalStageAuthority | None, binding: TechnicalResultBinding, targets: tuple[RemoteFactsTarget, ...]
) -> str:
    if (
        type(authority) is not TechnicalStageAuthority
        or authority.attempt_authority_fingerprint != binding.attempt_authority_fingerprint
        or type(authority.root_public_key) is not bytes
        or len(authority.root_public_key) != 32
        or type(authority.receipt_wire) is not bytes
        or authority.context.fingerprint(targets) != binding.target_review_fingerprint
        or type(authority.witnesses) is not tuple
    ):
        raise _deny()
    witnesses = {}
    for purpose, item in authority.witnesses:
        if type(item) is not TechnicalWitnessInput or purpose in witnesses:
            raise _deny()
        witnesses[purpose] = {
            'wire': sha256(item.wire).hexdigest(),
            'key': item.observer_key.public_bytes_raw().hex(),
            'authority_ref': item.authority_ref,
        }
    return sha256(
        canonical_statement(
            {
                'context': authority.context.fingerprint(targets),
                'attempt': authority.attempt_authority_fingerprint,
                'root': authority.root_public_key.hex(),
                'receipt': sha256(authority.receipt_wire).hexdigest(),
                'witnesses': witnesses,
                'clock_wire': sha256(authority.clock_reference_wire).hexdigest()
                if authority.clock_reference_wire
                else None,
                'clock_key': authority.clock_observer_key.public_bytes_raw().hex()
                if authority.clock_observer_key
                else None,
                'clock_authority_ref': authority.clock_reference_authority_ref,
            }
        )
    ).hexdigest()


def _summary(
    authority: TechnicalStageAuthority,
    job: JobExecution,
    binding: TechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    wire: bytes,
    now: datetime,
) -> dict[str, object]:
    if job.started_at is None or job.expires_at is None:
        raise _deny()
    return qualify_technical_partial_summary(
        wire,
        context=authority.context,
        binding=binding,
        targets=targets,
        root_key=Ed25519PublicKey.from_public_bytes(authority.root_public_key),
        receipt_wire=authority.receipt_wire,
        not_before=job.started_at,
        not_after=job.expires_at,
        now=now,
        clock_reference_wire=authority.clock_reference_wire,
        clock_observer_key=authority.clock_observer_key,
        clock_reference_authority_ref=authority.clock_reference_authority_ref,
        independent_witnesses=dict(authority.witnesses),
    )


def stage_technical_partial_result(
    *,
    job_id: int,
    task_id: str,
    binding: TechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    wire: bytes,
    read_current_authority: Callable[[], TechnicalStageAuthority | None],
) -> str:
    """Stage only under caller-owned read-committed transaction, no commit or new Run."""
    try:
        session = db.session()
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
        # The future canonical reader owns authority locking before the job lock.
        authority = read_current_authority()
        identity = _authority_identity(authority, binding, targets)
        if authority is None:
            raise _deny()
        job = session.execute(
            select(JobExecution)
            .where(JobExecution.id == job_id)
            .with_for_update(of=JobExecution)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        _match_technical_attempt(job, task_id=task_id, binding=binding, now=datetime.now(UTC))
        if job is None:
            raise _deny()
        with session.begin_nested():
            now = datetime.now(UTC)
            summary = _summary(authority, job, binding, targets, wire, now)
            fingerprint = summary['result_fingerprint']
            if not isinstance(fingerprint, str) or summary['full_preflight_verified'] is not False:
                raise _deny()
            stage_operational_activity(
                user_id=binding.actor_id,
                event_type=TECHNICAL_RESULT_EVENT,
                status='success',
                title='Partial technical observations recorded',
                message='Technical observations recorded; full preflight and execution remain unverified.',
                metadata={
                    'actor_user_id': binding.actor_id,
                    'integration_instance_id': binding.connection_id,
                    'job_execution_id': job.id,
                    'result_fingerprint': fingerprint,
                    'execution_authorized': False,
                    'full_preflight_verified': False,
                },
                delivery_policy='audit_only',
            )
            session.flush()
            current = read_current_authority()
            if current is None or _authority_identity(current, binding, targets) != identity:
                raise _deny()
            final_now = datetime.now(UTC)
            _match_technical_attempt(job, task_id=task_id, binding=binding, now=final_now)
            if _summary(current, job, binding, targets, wire, final_now) != summary:
                raise _deny()
            _terminalize(job, 'partially_succeeded')
            job.result_type = TECHNICAL_PARTIAL_RESULT_TYPE
            job.result_summary_json = summary
            job.progress_message = 'Partial technical observations recorded'
            _set_progress_metadata(job, percent=100, stage='Completed', target='')
            session.flush()
        return fingerprint
    except Exception:
        raise _deny() from None
