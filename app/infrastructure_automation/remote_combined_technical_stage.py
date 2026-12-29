"""Private, unwired candidate combined technical result transaction.

The future domain owner must independently resolve and lock current
canonical authority before supplying the reader. No dispatch registration,
live authority reader, execution permission or full preflight gate exists.
Caller owns transaction commit/rollback and must preserve lock order.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select, text

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_combined_technical_binding import (
    COMBINED_TECHNICAL_RESULT_OPERATION,
    COMBINED_TECHNICAL_RESULT_TYPE,
    CombinedTechnicalResultBinding,
)
from app.infrastructure_automation.remote_combined_technical_confirmed_start import (
    ConfirmedFreshWorkerStart,
    confirmed_start_record,
)
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedWorkerStartEvidence,
)
from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import fresh_worker_acceptance_wire
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLifecycleObservation,
    lifecycle_statement,
    verify_lifecycle_observation,
)
from app.infrastructure_automation.remote_combined_technical_material import (
    CombinedMaterialUseReceipt,
    current_combined_material_use,
)
from app.infrastructure_automation.remote_combined_technical_replacement import CombinedCredentialReplacementEvidence
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedWorkerAuthority,
    combined_start_statement,
)
from app.infrastructure_automation.remote_combined_technical_source import CombinedTechnicalSourceReview
from app.infrastructure_automation.remote_combined_technical_summary import qualify_combined_technical_summary
from app.infrastructure_automation.remote_combined_technical_witness_authority import CombinedWitnessAppointment
from app.infrastructure_automation.remote_combined_technical_witness_bundle import decode_combined_witness_bundle
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_attempt import _attempt_lifecycle_current
from app.infrastructure_automation.remote_technical_context import TechnicalReviewContext
from app.infrastructure_automation.remote_technical_independent_witness import TechnicalWitnessInput
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.service import _set_progress_metadata, _terminalize
from app.platform_operations.notifications.service import stage_operational_activity

COMBINED_TECHNICAL_RESULT_EVENT = 'automation_combined_technical_observations_recorded'


@dataclass(frozen=True, slots=True, repr=False)
class CombinedTechnicalStageAuthority:
    context: TechnicalReviewContext
    attempt_authority_fingerprint: str
    worker_authority: CombinedWorkerAuthority
    reviewer_start_signature: bytes
    source_review: CombinedTechnicalSourceReview
    controller_authority: CombinedControllerAuthority
    worker_start: CombinedWorkerStartEvidence
    material_receipt: CombinedMaterialUseReceipt
    local_lifecycle_ref: str | None = None
    clock_reference_wire: bytes | None = None
    clock_observer_key: Ed25519PublicKey | None = None
    clock_reference_authority_ref: str | None = None
    witnesses: tuple[tuple[str, TechnicalWitnessInput], ...] = ()
    witness_appointment: CombinedWitnessAppointment | None = None
    witness_bundle_wire: bytes | None = None


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Technical partial result staging is unavailable or unqualified')


def _match_combined_technical_attempt(
    job: JobExecution | None, *, task_id: str, binding: CombinedTechnicalResultBinding, now: datetime
) -> CombinedTechnicalResultBinding:
    if (
        job is None
        or type(binding) is not CombinedTechnicalResultBinding
        or type(task_id) is not str
        or not 0 < len(task_id) <= 64
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or job.public_id != binding.job_public_id
        or job.celery_task_id != task_id
        or job.requested_by_user_id != binding.actor_id
        or job.integration_instance_id != binding.connection_id
        or job.operation != COMBINED_TECHNICAL_RESULT_OPERATION
        or job.integration_type != 'configuration_automation'
        or job.job_type != 'infrastructure_automation'
        or job.queue_name != 'automation'
        or job.workload_class != 'validation'
        or job.scope_type != 'ansible_source_connection'
        or job.scope_key != str(binding.connection_id)
        or job.resource_group != f'kubespray:combined-technical-preflight:{binding.connection_id}'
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
    authority: CombinedTechnicalStageAuthority | None,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
) -> str:
    if (
        type(authority) is not CombinedTechnicalStageAuthority
        or authority.attempt_authority_fingerprint != binding.attempt_authority_fingerprint
        or type(authority.worker_authority) is not CombinedWorkerAuthority
        or type(authority.source_review) is not CombinedTechnicalSourceReview
        or authority.source_review.fingerprint != binding.source_review_fingerprint
        or type(authority.reviewer_start_signature) is not bytes
        or len(authority.reviewer_start_signature) != 64
        or authority.context.fingerprint(targets) != binding.target_review_fingerprint
        or type(authority.controller_authority) is not CombinedControllerAuthority
        or type(authority.worker_start) not in (CombinedWorkerStartEvidence, ConfirmedFreshWorkerStart)
        or type(authority.material_receipt) is not CombinedMaterialUseReceipt
        or authority.worker_start.authority != authority.worker_authority
        or authority.worker_start.reviewer_signature != authority.reviewer_start_signature
        or authority.controller_authority.source != authority.source_review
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
                'source_review': authority.source_review.fingerprint,
                'source_revision': authority.source_review.revision,
                'attempt': authority.attempt_authority_fingerprint,
                'root': authority.worker_authority.root_public_key.hex(),
                'receipt': sha256(authority.worker_authority.receipt_wire).hexdigest(),
                'reviewer': authority.worker_authority.reviewer_public_key.hex(),
                'reviewer_authority_ref': authority.worker_authority.reviewer_authority_ref,
                'worker_parameter': authority.worker_authority.parameter_fingerprint,
                'worker_task': authority.worker_authority.task_id,
                'reviewer_start_signature': authority.reviewer_start_signature.hex(),
                **(
                    {
                        'fresh_worker_acceptance': sha256(
                            fresh_worker_acceptance_wire(authority.worker_start.acceptance)
                        ).hexdigest()
                    }
                    if type(authority.worker_start) is ConfirmedFreshWorkerStart
                    else {}
                ),
                'material': authority.material_receipt.fingerprint,
                'local_lifecycle_ref': authority.local_lifecycle_ref,
                'witnesses': witnesses,
                **(
                    {'witness_bundle': sha256(authority.witness_bundle_wire).hexdigest()}
                    if authority.witness_bundle_wire is not None
                    else {}
                ),
                **(
                    {
                        'witness_appointment': {
                            'wire': sha256(authority.witness_appointment.wire).hexdigest(),
                            'expected_fingerprint': authority.witness_appointment.expected_fingerprint,
                            'root_key': authority.witness_appointment.root_public_key.hex(),
                        }
                    }
                    if type(authority.witness_appointment) is CombinedWitnessAppointment
                    else {}
                ),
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


def witness_readback_ref(authority: CombinedTechnicalStageAuthority) -> str | None:
    if authority.witness_bundle_wire is None:
        return None
    appointment = authority.witness_appointment
    if type(appointment) is not CombinedWitnessAppointment or type(authority.witness_bundle_wire) is not bytes:
        raise _deny()
    return sha256(
        canonical_statement(
            {
                'appointment': sha256(appointment.wire).hexdigest(),
                'appointment_pin': appointment.expected_fingerprint,
                'root': appointment.root_public_key.hex(),
                'bundle': sha256(authority.witness_bundle_wire).hexdigest(),
            }
        )
    ).hexdigest()


def _require_current_material(
    authority: CombinedTechnicalStageAuthority,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    now: datetime,
    read_current_authority: Callable[[], CombinedTechnicalStageAuthority | None],
) -> None:
    def read_current():
        current = read_current_authority()
        return current.controller_authority if current is not None else None

    current = current_combined_material_use(
        binding=binding,
        targets=targets,
        start=authority.worker_start,
        now=now,
        read_current=read_current,
    )
    if current is None or current[1] != authority.material_receipt:
        raise _deny()


def _summary(
    authority: CombinedTechnicalStageAuthority,
    job: JobExecution,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    wire: bytes,
    now: datetime,
) -> dict[str, object]:
    if job.started_at is None or job.expires_at is None:
        raise _deny()
    worker = authority.worker_authority
    root_key = Ed25519PublicKey.from_public_bytes(worker.root_public_key)
    receipt = verify_combined_technical_key_receipt(
        worker.receipt_wire,
        binding=binding,
        root_key=root_key,
        not_before=job.started_at,
        not_after=job.expires_at,
        now=now,
    )
    if receipt.expires_at != job.expires_at or receipt.result_key == worker.reviewer_public_key:
        raise _deny()
    if type(authority.worker_start) is ConfirmedFreshWorkerStart:
        confirmed_start_record(authority.worker_start, now)
    else:
        statement = combined_start_statement(binding, job.celery_task_id, worker, job.started_at, job.expires_at)
        Ed25519PublicKey.from_public_bytes(worker.reviewer_public_key).verify(
            authority.reviewer_start_signature, statement
        )
    excluded = (
        worker.reviewer_public_key,
        authority.controller_authority.evidence.observer_key,
        authority.controller_authority.evidence.maker_key,
        authority.controller_authority.evidence.checker_key,
    )
    witnesses = dict(authority.witnesses)
    clock_wire, clock_key, clock_ref = (
        authority.clock_reference_wire,
        authority.clock_observer_key,
        authority.clock_reference_authority_ref,
    )
    if authority.witness_bundle_wire is not None:
        if witnesses or any(value is not None for value in (clock_wire, clock_key, clock_ref)):
            raise _deny()
        bundle = decode_combined_witness_bundle(
            authority.witness_bundle_wire,
            appointment=authority.witness_appointment,
            binding=binding,
            result_fingerprint=sha256(wire).hexdigest(),
            not_before=job.started_at,
            not_after=job.expires_at,
            now=now,
            excluded_keys=(root_key.public_bytes_raw(), receipt.result_key, *excluded),
        )
        witnesses = bundle.witnesses
        clock_wire, clock_key, clock_ref = (
            bundle.clock_reference_wire,
            bundle.clock_observer_key,
            bundle.clock_reference_authority_ref,
        )
    return qualify_combined_technical_summary(
        wire,
        context=authority.context,
        binding=binding,
        targets=targets,
        root_key=root_key,
        receipt_wire=worker.receipt_wire,
        not_before=job.started_at,
        not_after=job.expires_at,
        now=now,
        clock_reference_wire=clock_wire,
        clock_observer_key=clock_key,
        clock_reference_authority_ref=clock_ref,
        independent_witnesses=witnesses,
        witness_appointment=authority.witness_appointment,
        excluded_observer_keys=excluded,
    )


def stage_combined_technical_result(
    *,
    job_id: int,
    task_id: str,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    wire: bytes,
    read_current_authority: Callable[[], CombinedTechnicalStageAuthority | None],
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
        _require_current_material(authority, binding, targets, datetime.now(UTC), read_current_authority)
        job = session.execute(
            select(JobExecution)
            .where(JobExecution.id == job_id)
            .with_for_update(of=JobExecution)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        _match_combined_technical_attempt(job, task_id=task_id, binding=binding, now=datetime.now(UTC))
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
                event_type=COMBINED_TECHNICAL_RESULT_EVENT,
                status='success',
                title='Combined technical observations recorded',
                message='Combined fresh facts and technical observations recorded; full preflight and execution remain unverified.',
                metadata={
                    'actor_user_id': binding.actor_id,
                    'integration_instance_id': binding.connection_id,
                    'job_execution_id': job.id,
                    'result_fingerprint': fingerprint,
                    'start_fingerprint': authority.material_receipt.start_fingerprint,
                    'material_fingerprint': authority.material_receipt.fingerprint,
                    'replacement_fingerprint': authority.material_receipt.replacement_fingerprint,
                    'execution_authorized': False,
                    'full_preflight_verified': False,
                    **(
                        {'independent_witness_readback_ref': witness_readback_ref(authority)}
                        if authority.witness_bundle_wire is not None
                        else {}
                    ),
                    **(
                        {'local_worker_removal_ref': authority.local_lifecycle_ref}
                        if authority.local_lifecycle_ref
                        else {}
                    ),
                },
                delivery_policy='audit_only',
            )
            session.flush()
            current = read_current_authority()
            if current is None or _authority_identity(current, binding, targets) != identity:
                raise _deny()
            final_now = datetime.now(UTC)
            _require_current_material(current, binding, targets, final_now, read_current_authority)
            _match_combined_technical_attempt(job, task_id=task_id, binding=binding, now=final_now)
            if _summary(current, job, binding, targets, wire, final_now) != summary:
                raise _deny()
            _terminalize(job, 'partially_succeeded')
            job.result_type = COMBINED_TECHNICAL_RESULT_TYPE
            job.result_summary_json = summary
            job.progress_message = 'Combined technical observations recorded'
            _set_progress_metadata(job, percent=100, stage='Completed', target='')
            session.flush()
        return fingerprint
    except Exception:
        raise _deny() from None


def stage_closed_combined_technical_result(
    *,
    job_id: int,
    task_id: str,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    wire: bytes,
    created: CombinedLifecycleObservation,
    removed: CombinedLifecycleObservation,
    expected_worker_image_digest: str,
    read_current_authority: Callable[[], CombinedTechnicalStageAuthority | None],
) -> str:
    """Protected owner entrypoint: require exact independently observed local removal.

    No caller can supply an arbitrary local removal flag or reuse an old fact
    observation. Current material and controller readback still occurs inside
    the atomic result transaction. A local removal is NOT remote cessation.
    """

    def closed_authority():
        authority = read_current_authority()
        if type(authority) is not CombinedTechnicalStageAuthority:
            return None
        controller = authority.controller_authority
        proof = controller.replacement_evidence
        if (
            type(proof) is not CombinedCredentialReplacementEvidence
            or type(created) is not CombinedLifecycleObservation
            or created != authority.worker_start.observation
            or created.reservation.task_id != task_id
            or authority.worker_start.authority.task_id != task_id
            or proof.started.task_id != task_id
            or created.offer_key != authority.worker_start.offer.public_key
            or created.worker_image_digest != expected_worker_image_digest
            or created.observed_at < authority.worker_start.started_at
        ):
            return None
        attempt = proof.started.attempt
        if not verify_lifecycle_observation(
            binding, attempt, created, created.reservation, controller, phase='created', now=created.observed_at
        ):
            return None
        if not verify_lifecycle_observation(
            binding,
            attempt,
            removed,
            created.reservation,
            controller,
            phase='removed',
            now=datetime.now(UTC),
            original=created,
        ):
            return None
        ref = sha256(
            canonical_statement(
                {
                    'created': sha256(
                        lifecycle_statement(
                            binding, attempt, created, observer_ref=controller.evidence.observer_authority_ref
                        )
                        + created.signature
                    ).hexdigest(),
                    'removed': sha256(
                        lifecycle_statement(
                            binding, attempt, removed, observer_ref=controller.evidence.observer_authority_ref
                        )
                        + removed.signature
                    ).hexdigest(),
                }
            )
        ).hexdigest()
        return replace(authority, local_lifecycle_ref=ref)

    return stage_combined_technical_result(
        job_id=job_id,
        task_id=task_id,
        binding=binding,
        targets=targets,
        wire=wire,
        read_current_authority=closed_authority,
    )
