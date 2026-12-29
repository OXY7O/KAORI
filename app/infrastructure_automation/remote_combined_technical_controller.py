"""Combined operation's private one-use canonical admission owner.

The deployment reader must resolve current independently authenticated
purpose keys and measurement/intent evidence and native policy. No route,
broker dispatch, material access or worker start is registered here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import or_, select, text

from app.extensions.db import db
from app.infrastructure_automation.remote_combined_technical_admission import (
    CombinedAttemptEvidence,
    CombinedConsumedAttempt,
    verify_combined_attempt_admission,
)
from app.infrastructure_automation.remote_combined_technical_binding import (
    COMBINED_TECHNICAL_RESULT_OPERATION,
    CombinedTechnicalResultBinding,
)
from app.infrastructure_automation.remote_combined_technical_context import read_combined_technical_context
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedKeyOffer,
    CombinedWorkerAuthority,
    combined_key_offer_statement,
    combined_start_statement,
)
from app.infrastructure_automation.remote_combined_technical_source import CombinedTechnicalSourceReview
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_context import TechnicalDnsRequirement
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.service import JobCreationSpec, acquire_resource_admission_locks, stage_job_execution

if TYPE_CHECKING:
    from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLifecycleObservation

_TARGET = 'automation_combined_technical_attempt'
_ACTION = 'automation.combined.technical_attempt_consumed'
_START_TARGET = 'automation_combined_technical_worker_start'
_START_ACTION = 'automation.combined.technical_worker_started'
_FRESH_RESERVATION_TARGET = 'automation_combined_fresh_start_reservation'
_FRESH_RESERVATION_ACTION = 'automation.combined.fresh_start_reserved'


@dataclass(frozen=True, slots=True, repr=False)
class CombinedControllerAuthority:
    source: CombinedTechnicalSourceReview
    evidence: CombinedAttemptEvidence
    result_root_key: bytes
    result_root_authority_ref: str
    reviewer_key: bytes
    reviewer_authority_ref: str
    dns_policy_ref: str | None = None
    dns_requirements: tuple[TechnicalDnsRequirement, ...] = ()
    replacement_evidence: object | None = None


@dataclass(frozen=True, slots=True, repr=False)
class CombinedStagedAttempt:
    job_public_id: str
    consumption_fingerprint: str
    consumed: CombinedConsumedAttempt
    execution_authorized: bool = False
    mutation_authorized: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class CombinedWorkerStartEvidence:
    offer: CombinedKeyOffer
    authority: CombinedWorkerAuthority
    reviewer_signature: bytes
    started_at: datetime
    observation: CombinedLifecycleObservation


@dataclass(frozen=True, slots=True, repr=False)
class CombinedStartedAttempt:
    attempt: CombinedStagedAttempt
    task_id: str
    started_at: datetime
    start_fingerprint: str
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined technical controller admission is unavailable or unqualified')


def _transaction() -> bool:
    session = db.session()
    return (
        session.in_transaction()
        and not session.new
        and not session.dirty
        and not session.deleted
        and session.get_bind().dialect.name == 'postgresql'
        and session.execute(text('SHOW transaction_isolation')).scalar_one() == 'read committed'
    )


def _context(
    authority: CombinedControllerAuthority,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    now: datetime,
):
    if (
        type(authority) is not CombinedControllerAuthority
        or type(binding) is not CombinedTechnicalResultBinding
        or type(authority.evidence) is not CombinedAttemptEvidence
        or type(authority.result_root_key) is not bytes
        or len(authority.result_root_key) != 32
        or type(authority.reviewer_key) is not bytes
        or len(authority.reviewer_key) != 32
        or len(
            {
                authority.result_root_key,
                authority.reviewer_key,
                authority.evidence.observer_key,
                authority.evidence.maker_key,
                authority.evidence.checker_key,
            }
        )
        != 5
        or any(
            type(ref) is not str or re.fullmatch(r'[a-f0-9]{64}', ref) is None
            for ref in (authority.result_root_authority_ref, authority.reviewer_authority_ref)
        )
        or len(
            {
                authority.result_root_authority_ref,
                authority.reviewer_authority_ref,
                authority.evidence.observer_authority_ref,
                authority.evidence.maker_authority_ref,
                authority.evidence.checker_authority_ref,
            }
        )
        != 5
    ):
        raise _deny()
    if authority.replacement_evidence is None:
        current = read_combined_technical_context(
            actor_id=binding.actor_id,
            connection_id=binding.connection_id,
            now=now,
            source=authority.source,
            dns_policy_ref=authority.dns_policy_ref,
            dns_requirements=authority.dns_requirements,
        )
    else:
        from app.infrastructure_automation.remote_combined_technical_replacement import current_combined_replacement

        replacement = current_combined_replacement(
            binding=binding, targets=targets, authority=authority, proof=authority.replacement_evidence, now=now
        )
        current = replacement[0] if replacement is not None else None
    if (
        current is None
        or current.targets != targets
        or current.context.dns_policy_ref != authority.dns_policy_ref
        or current.context.dns_requirements != authority.dns_requirements
        or current.context_fingerprint != binding.target_review_fingerprint
        or current.context.host_registry_fingerprint != binding.host_registry_fingerprint
        or current.context.host_access_fingerprint != binding.host_access_fingerprint
        or current.context.inventory_store_binding != binding.inventory_store_binding
        or current.execution_environment_digest != binding.ee_digest
        or authority.source.fingerprint != binding.source_review_fingerprint
        or authority.source.revision != current.source_revision
        or current.expires_at <= now
        or current.execution_authorized is not False
        or current.mutation_authorized is not False
    ):
        raise _deny()
    from app.infrastructure_automation.remote_combined_technical_request import current_combined_request_decision

    decision = current_combined_request_decision(
        binding, targets, source=authority.source, target=current, checker_id=authority.evidence.checker_id, now=now
    )
    if decision is None or authority.evidence.authority_not_after > decision.expires_at:
        raise _deny()
    measured = _timestamp(json.loads(authority.evidence.measurement_wire)['payload']['measured_at'])
    if not decision.acknowledged_at <= measured <= now:
        raise _deny()
    return current


def _resource(binding: CombinedTechnicalResultBinding) -> str:
    return f'kubespray:combined-technical-preflight:{binding.connection_id}'


def _record(
    binding: CombinedTechnicalResultBinding, consumed: CombinedConsumedAttempt, authority: CombinedControllerAuthority
) -> dict:
    return {
        'schema_version': 1,
        'operation': COMBINED_TECHNICAL_RESULT_OPERATION,
        'status': 'admission_consumed_not_dispatched',
        'job_public_id': binding.job_public_id,
        'actor_id': binding.actor_id,
        'connection_id': binding.connection_id,
        'parameter_fingerprint': binding.statement()['parameter_fingerprint'],
        'attempt_nonce': binding.attempt_nonce,
        'measurement_fingerprint': consumed.measurement_fingerprint,
        'intent_fingerprint': consumed.intent_fingerprint,
        'authority_fingerprint': consumed.authority_fingerprint,
        'result_root_fingerprint': sha256(authority.result_root_key).hexdigest(),
        'result_root_authority_ref': authority.result_root_authority_ref,
        'reviewer_key_fingerprint': sha256(authority.reviewer_key).hexdigest(),
        'reviewer_authority_ref': authority.reviewer_authority_ref,
        **(
            {
                'dns_policy_ref': authority.dns_policy_ref,
                'dns_requirements_fingerprint': payload_fingerprint(
                    {
                        'requirements': [
                            {'asset_id': item.asset_id, 'name': item.name, 'expected_ipv4': item.expected_ipv4}
                            for item in authority.dns_requirements
                        ]
                    }
                ),
            }
            if authority.dns_policy_ref is not None
            else {}
        ),
        'consumed_at': consumed.consumed_at.isoformat(),
        'freshness_expires_at': consumed.freshness_expires_at.isoformat(),
        'expires_at': consumed.expires_at.isoformat(),
        'use_limit': 1,
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _marker_rows(binding: CombinedTechnicalResultBinding):
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(
                AuditEvent.target_type == _TARGET,
                or_(
                    AuditEvent.target_id == binding.job_public_id,
                    AuditEvent.metadata_json['attempt_nonce'].as_string() == binding.attempt_nonce,
                ),
            )
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def stage_combined_attempt(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    now: datetime,
) -> CombinedStagedAttempt | None:
    """Consume the current measurement once and stage an inert private job."""
    try:
        if not _transaction():
            return None
        session = db.session()
        authority = read_current()
        if authority is None or authority.replacement_evidence is not None:
            return None
        context = _context(authority, binding, targets, now)
        consumed = verify_combined_attempt_admission(
            binding=binding, targets=targets, evidence=authority.evidence, consumed_at=now
        )
        if consumed.expires_at > context.expires_at:
            return None
        acquire_resource_admission_locks(f'combined-technical-attempt:{binding.attempt_nonce}')
        if _marker_rows(binding):
            return None
        with session.begin_nested():
            job, created = stage_job_execution(
                JobCreationSpec(
                    job_type='infrastructure_automation',
                    operation=COMBINED_TECHNICAL_RESULT_OPERATION,
                    queue_name='automation',
                    workload_class='validation',
                    requested_by_user_id=binding.actor_id,
                    integration_type='configuration_automation',
                    integration_instance_id=binding.connection_id,
                    scope_type='ansible_source_connection',
                    scope_key=str(binding.connection_id),
                    resource_group=_resource(binding),
                    parameters=binding.parameters(),
                    deduplication_key=_resource(binding) + ':admission',
                    max_attempts=1,
                )
            )
            if not created:
                raise _deny()
            job.public_id = binding.job_public_id
            job.celery_task_id = None
            job.queued_at = consumed.consumed_at
            job.expires_at = consumed.expires_at
            job.progress_message = 'Awaiting qualified combined worker; not dispatched'
            record = _record(binding, consumed, authority)
            fingerprint = payload_fingerprint(record)
            session.add(
                AuditEvent(
                    actor_user_id=binding.actor_id,
                    target_type=_TARGET,
                    target_id=binding.job_public_id,
                    action=_ACTION,
                    summary='Combined technical read-only attempt consumed; no dispatch or execution permission.',
                    metadata_json={**record, 'record_fingerprint': fingerprint},
                )
            )
            session.flush()
            current = read_current()
            final_now = max(now, datetime.now(UTC))
            if (
                current != authority
                or current is None
                or final_now >= min(consumed.freshness_expires_at, consumed.expires_at)
            ):
                raise _deny()
            final = _context(current, binding, targets, final_now)
            if final.context_fingerprint != context.context_fingerprint or final.expires_at < consumed.expires_at:
                raise _deny()
        return CombinedStagedAttempt(binding.job_public_id, fingerprint, consumed)
    except Exception:
        return None


def _read_attempt(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    now: datetime,
    start: CombinedWorkerStartEvidence | None = None,
):
    """Re-read the exact committed marker; freshness applies only at consumption."""
    try:
        if not _transaction():
            return None
        authority = read_current()
        if authority is None:
            return None
        context = _context(authority, binding, targets, now)
        rows = _marker_rows(binding)
        if len(rows) != 1:
            return None
        entry = rows[0]
        data = entry.metadata_json
        if (
            entry.actor_user_id != binding.actor_id
            or entry.target_id != binding.job_public_id
            or entry.action != _ACTION
            or type(data) is not dict
        ):
            return None
        consumed = verify_combined_attempt_admission(
            binding=binding, targets=targets, evidence=authority.evidence, consumed_at=_timestamp(data['consumed_at'])
        )
        record = _record(binding, consumed, authority)
        fingerprint = payload_fingerprint(record)
        if data != {**record, 'record_fingerprint': fingerprint} or now >= min(consumed.expires_at, context.expires_at):
            return None
        job = db.session.execute(
            select(JobExecution)
            .where(JobExecution.public_id == binding.job_public_id)
            .with_for_update(of=JobExecution)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if (
            job is None
            or job.operation != COMBINED_TECHNICAL_RESULT_OPERATION
            or (
                start is None
                and (
                    job.status != 'queued'
                    or job.attempt_count != 0
                    or job.celery_task_id is not None
                    or job.started_at is not None
                )
            )
            or (
                start is not None
                and (
                    job.status != 'running'
                    or job.attempt_count != 1
                    or job.celery_task_id != start.authority.task_id
                    or job.started_at != start.started_at
                )
            )
            or job.max_attempts != 1
            or job.requested_by_user_id != binding.actor_id
            or job.integration_instance_id != binding.connection_id
            or job.integration_type != 'configuration_automation'
            or job.job_type != 'infrastructure_automation'
            or job.queue_name != 'automation'
            or job.workload_class != 'validation'
            or job.scope_type != 'ansible_source_connection'
            or job.scope_key != str(binding.connection_id)
            or job.resource_group != _resource(binding)
            or job.active_deduplication_key != _resource(binding) + ':admission'
            or job.parameter_fingerprint != binding.statement()['parameter_fingerprint']
            or payload_fingerprint(job.payload_json) != job.parameter_fingerprint
            or job.queued_at != consumed.consumed_at
            or job.expires_at != consumed.expires_at
            or any(
                value is not None
                for value in (
                    job.cancel_requested_at,
                    job.completed_at,
                    job.result_summary_json,
                    job.result_type,
                    job.result_reference,
                )
            )
            or read_current() != authority
        ):
            return None
        return CombinedStagedAttempt(binding.job_public_id, fingerprint, consumed), job, authority
    except Exception:
        return None


def current_combined_attempt(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    now: datetime,
) -> CombinedStagedAttempt | None:
    value = _read_attempt(binding=binding, targets=targets, read_current=read_current, now=now)
    return value[0] if value is not None else None


def _start_record(
    binding: CombinedTechnicalResultBinding,
    attempt: CombinedStagedAttempt,
    authority: CombinedControllerAuthority,
    start: CombinedWorkerStartEvidence,
    now: datetime,
) -> dict:
    from app.infrastructure_automation.remote_combined_technical_confirmed_start import (
        ConfirmedFreshWorkerStart,
        confirmed_start_record,
    )

    if type(start) is ConfirmedFreshWorkerStart:
        if (
            start.context.binding != binding
            or start.context.attempt != attempt
            or start.context.authority != replace(authority, replacement_evidence=None)
        ):
            raise _deny()
        return confirmed_start_record(start, now)
    if (
        type(start) is not CombinedWorkerStartEvidence
        or type(start.offer) is not CombinedKeyOffer
        or type(start.authority) is not CombinedWorkerAuthority
        or type(start.offer.public_key) is not bytes
        or len(start.offer.public_key) != 32
        or type(start.offer.signature) is not bytes
        or len(start.offer.signature) != 64
        or type(start.reviewer_signature) is not bytes
        or len(start.reviewer_signature) != 64
        or type(start.started_at) is not datetime
        or start.started_at.utcoffset() != timedelta(0)
        or not attempt.consumed.consumed_at <= start.started_at <= now < attempt.consumed.expires_at
        or start.authority.root_public_key != authority.result_root_key
        or start.authority.reviewer_public_key != authority.reviewer_key
        or start.authority.reviewer_authority_ref != authority.reviewer_authority_ref
    ):
        raise _deny()
    from app.infrastructure_automation.remote_combined_technical_lifecycle import (
        CombinedLifecycleObservation,
        lifecycle_statement,
        verify_lifecycle_observation,
    )

    worker = start.authority
    launch = start.observation
    # A created/running-closed capture is durable evidence at its original
    # observed time, not a claim of current liveness after the 60s freshness
    # window. The exact start audit binds it for the entire one-use attempt.
    if (
        type(launch) is not CombinedLifecycleObservation
        or launch.reservation.task_id != worker.task_id
        or launch.offer_key != start.offer.public_key
        or not start.started_at <= launch.observed_at <= now
        or not verify_lifecycle_observation(
            binding, attempt, launch, launch.reservation, authority, phase='created', now=launch.observed_at
        )
    ):
        raise _deny()
    launch_fingerprint = sha256(
        lifecycle_statement(binding, attempt, launch, observer_ref=authority.evidence.observer_authority_ref)
        + launch.signature
    ).hexdigest()
    receipt = verify_combined_technical_key_receipt(
        worker.receipt_wire,
        binding=binding,
        root_key=Ed25519PublicKey.from_public_bytes(authority.result_root_key),
        not_before=start.started_at,
        not_after=attempt.consumed.expires_at,
        now=now,
    )
    if (
        receipt.result_key != start.offer.public_key
        or receipt.expires_at != attempt.consumed.expires_at
        or receipt.result_key
        in (
            authority.evidence.observer_key,
            authority.evidence.maker_key,
            authority.evidence.checker_key,
            authority.reviewer_key,
        )
    ):
        raise _deny()
    Ed25519PublicKey.from_public_bytes(start.offer.public_key).verify(
        start.offer.signature,
        combined_key_offer_statement(
            binding, worker.task_id, start.offer.public_key, start.started_at, receipt.expires_at
        ),
    )
    statement = combined_start_statement(binding, worker.task_id, worker, start.started_at, receipt.expires_at)
    Ed25519PublicKey.from_public_bytes(worker.reviewer_public_key).verify(start.reviewer_signature, statement)
    return {
        'schema_version': 1,
        'operation': COMBINED_TECHNICAL_RESULT_OPERATION,
        'status': 'combined_worker_started',
        'job_public_id': binding.job_public_id,
        'actor_id': binding.actor_id,
        'parameter_fingerprint': binding.statement()['parameter_fingerprint'],
        'consumption_fingerprint': attempt.consumption_fingerprint,
        'task_id': worker.task_id,
        'launch_nonce': launch.reservation.nonce,
        'container_id': launch.container_id,
        'worker_image_digest': launch.worker_image_digest,
        'native_capture_ref': launch.native_capture_ref,
        'launch_observation_fingerprint': launch_fingerprint,
        'launch_observed_at': launch.observed_at.isoformat(),
        'result_key_receipt_fingerprint': receipt.fingerprint,
        'worker_key_fingerprint': sha256(start.offer.public_key).hexdigest(),
        'offer_signature_fingerprint': sha256(start.offer.signature).hexdigest(),
        'reviewer_start_fingerprint': sha256(statement + start.reviewer_signature).hexdigest(),
        'started_at': start.started_at.isoformat(),
        'expires_at': receipt.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _start_rows(binding: CombinedTechnicalResultBinding):
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(
                AuditEvent.target_type == _START_TARGET,
                AuditEvent.target_id == binding.job_public_id,
            )
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _fresh_start_reservation_rows(binding: CombinedTechnicalResultBinding):
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(
                AuditEvent.target_type == _FRESH_RESERVATION_TARGET,
                AuditEvent.target_id == binding.job_public_id,
            )
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def stage_combined_worker_start(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    start: CombinedWorkerStartEvidence,
    now: datetime,
    expected_attempt: CombinedStagedAttempt | None = None,
) -> CombinedStartedAttempt | None:
    """Write the one independently confirmed worker start, not a broker dispatch."""
    try:
        current = _read_attempt(binding=binding, targets=targets, read_current=read_current, now=now)
        if current is None:
            return None
        attempt, job, authority = current
        if (expected_attempt is not None and attempt != expected_attempt) or authority.replacement_evidence is not None:
            return None
        record = _start_record(binding, attempt, authority, start, now)
        if (
            now - start.started_at > timedelta(seconds=5)
            or not start.observation.observed_at <= now < start.observation.expires_at
            or _start_rows(binding)
            or _fresh_start_reservation_rows(binding)
        ):
            return None
        session = db.session()
        if (
            session.execute(
                select(JobExecution.id).where(JobExecution.celery_task_id == start.authority.task_id).limit(1)
            ).first()
            is not None
        ):
            return None
        fingerprint = payload_fingerprint(record)
        with session.begin_nested():
            job.status = 'running'
            job.attempt_count = 1
            job.celery_task_id = start.authority.task_id
            job.started_at = start.started_at
            job.heartbeat_at = now
            job.progress_message = 'Combined worker start confirmed; awaiting independent material authorization'
            session.add(
                AuditEvent(
                    actor_user_id=binding.actor_id,
                    target_type=_START_TARGET,
                    target_id=binding.job_public_id,
                    action=_START_ACTION,
                    summary='Combined operation worker key and reviewer start confirmed; material remains unadmitted.',
                    metadata_json={**record, 'record_fingerprint': fingerprint},
                )
            )
            session.flush()
            final_now = max(now, datetime.now(UTC))
            final = current_combined_worker(
                binding=binding, targets=targets, read_current=read_current, start=start, now=final_now
            )
            result = CombinedStartedAttempt(attempt, start.authority.task_id, start.started_at, fingerprint)
            if final != result or final_now >= start.observation.expires_at:
                raise _deny()
        return result
    except Exception:
        return None


def current_combined_worker(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    start: CombinedWorkerStartEvidence,
    now: datetime,
) -> CombinedStartedAttempt | None:
    """Read exact durable consumption, start and current separate authority."""
    from app.infrastructure_automation.remote_combined_technical_confirmed_start import (
        ConfirmedFreshWorkerStart,
        current_confirmed_fresh_worker,
    )

    if type(start) is ConfirmedFreshWorkerStart:
        return current_confirmed_fresh_worker(
            binding=binding, targets=targets, read_current=read_current, start=start, now=now
        )
    try:
        current = _read_attempt(binding=binding, targets=targets, read_current=read_current, now=now, start=start)
        if current is None:
            return None
        attempt, _job, authority = current
        rows = _start_rows(binding)
        if len(rows) != 1:
            return None
        record = _start_record(binding, attempt, authority, start, now)
        fingerprint = payload_fingerprint(record)
        row = rows[0]
        if (
            row.actor_user_id != binding.actor_id
            or row.action != _START_ACTION
            or row.metadata_json != {**record, 'record_fingerprint': fingerprint}
        ):
            return None
        return CombinedStartedAttempt(attempt, start.authority.task_id, start.started_at, fingerprint)
    except Exception:
        return None
