"""Private latest terminal evidence selection, not a Plan or approval.

A valid historical archive may still be superseded. Always independently
select the newest combined attempt, even when it failed. No legacy result
fallback, source admission, live provider call or job mutation is introduced.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta

from sqlalchemy import select

from app.bootstrap import combined_technical_poststart_operator as owner
from app.bootstrap.combined_terminal_review_archive import ArchivedTerminalReview
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.plan_review import PLAN_FRESHNESS
from app.infrastructure_automation.remote_combined_technical_binding import (
    COMBINED_TECHNICAL_RESULT_OPERATION,
    CombinedTechnicalResultBinding,
)
from app.infrastructure_automation.remote_combined_technical_posture import (
    _bound_parameters,
    review_combined_technical_posture,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer.combined_terminal_review_archive_delivery import (
    read_protected_terminal_request,
    verify_protected_terminal_archive,
)
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, appointment_fingerprint


@dataclass(frozen=True, slots=True, repr=False)
class LatestTerminalPointer:
    appointment_fingerprint: str
    binding: CombinedTechnicalResultBinding
    result_fingerprint: str
    summary_fingerprint: str
    completed_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class LatestTerminalArchiveRequest:
    pointer: LatestTerminalPointer
    request: bytes


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedLatestTerminalArchive:
    pointer: LatestTerminalPointer
    archive: ArchivedTerminalReview
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False
    remote_cessation_verified: bool = False


def _deny():
    return AutomationPilotDenied('Latest combined terminal review evidence unavailable or unqualified')


def _latest_pointer(*, p, verified_native, clock):
    """Same protected transaction gate; own locks and roll back every read."""
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise _deny()
    try:
        if (
            type(p) is not PrincipalAppointment
            or owner.read_protected_appointment(
                project=p.project,
                cluster=p.cluster,
                connection_id=p.connection_id,
                verified_native=verified_native,
            )
            != p
        ):
            raise _deny()
        now = clock()
        if type(now) is not datetime or now.utcoffset() != timedelta(0):
            raise _deny()
        owner.begin_security_review_transaction()
        connection = session.execute(
            select(IntegrationInstance)
            .where(IntegrationInstance.id == p.connection_id)
            .with_for_update(of=IntegrationInstance)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if (
            connection is None
            or connection.environment != 'development'
            or connection.enabled is not False
            or connection.lifecycle_status != 'active'
        ):
            raise _deny()
        job = session.execute(
            select(JobExecution)
            .where(
                JobExecution.integration_instance_id == p.connection_id,
                JobExecution.operation == COMBINED_TECHNICAL_RESULT_OPERATION,
            )
            .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
            .limit(1)
            .with_for_update(of=JobExecution)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if (
            job is None
            or review_combined_technical_posture(connection, job, now=now).state != 'partial'
            or job.result_reference is not None
            or job.active_deduplication_key is not None
            or not job.completed_at <= now < job.completed_at + PLAN_FRESHNESS
        ):
            raise _deny()
        parameters = _bound_parameters(job)
        binding = CombinedTechnicalResultBinding(
            job_public_id=job.public_id,
            ee_digest=parameters['execution_environment_digest'],
            **{
                f.name: parameters[f.name]
                for f in fields(CombinedTechnicalResultBinding)
                if f.name not in ('job_public_id', 'ee_digest')
            },
        )
        result = job.result_summary_json['result_fingerprint']
        if not _digest(result) or binding.connection_id != p.connection_id:
            raise _deny()
        return LatestTerminalPointer(
            appointment_fingerprint(p),
            binding,
            result,
            payload_fingerprint(job.result_summary_json),
            job.completed_at,
            job.completed_at + PLAN_FRESHNESS,
        )
    except Exception:
        raise _deny() from None
    finally:
        session.rollback()


def read_latest_terminal_archive_request(*, p, verified_native, read_pins, clock):
    """Resolve the exact latest attempt then read the protected proof bytes.

    Freshness only bounds eligibility for *review*. It does not renew any
    runtime authority, qualify current target/EE, or certify remote closure.
    """
    scope = dict(p=p, verified_native=verified_native, clock=clock)
    candidate = _latest_pointer(**scope)
    raw = read_protected_terminal_request(
        **scope,
        binding=candidate.binding,
        result_fingerprint=candidate.result_fingerprint,
        read_pins=read_pins,
    )
    if _latest_pointer(**scope) != candidate:
        raise _deny()
    return LatestTerminalArchiveRequest(candidate, raw)


def verify_latest_terminal_archive(selection, *, p, verified_native, reviewer, nonce, read_pins, clock):
    """Only the separated reviewer proof + canonical owner historical read can verify.

    Recheck latest row and exact immutable archive before and after the read;
    any newer or ambiguous attempt, source/pin drift, or missing readback
    remains HOLD. This result is not yet a Full Preflight or Plan.
    """
    try:
        scope = dict(p=p, verified_native=verified_native, read_pins=read_pins, clock=clock)
        if (
            type(selection) is not LatestTerminalArchiveRequest
            or read_latest_terminal_archive_request(**scope) != selection
        ):
            raise _deny()
        pointer = selection.pointer
        archived = verify_protected_terminal_archive(
            **scope,
            binding=pointer.binding,
            result_fingerprint=pointer.result_fingerprint,
            reviewer=reviewer,
            nonce=nonce,
        )
        if (
            type(archived) is not ArchivedTerminalReview
            or archived.job_public_id != pointer.binding.job_public_id
            or archived.result_fingerprint != pointer.result_fingerprint
            or read_latest_terminal_archive_request(**scope) != selection
        ):
            raise _deny()
        return VerifiedLatestTerminalArchive(pointer, archived)
    except Exception:
        raise _deny() from None
