"""One-way failed read-only attempt reconciliation; never a retry or grant writer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import cast

from sqlalchemy import select

from app.bootstrap.result_key_operator import ResultKeyContext, context_wire
from app.common.credential_version_proof import canonical_statement
from app.common.job_execution_contract import REMOTE_PREFLIGHT_FACTS_OPERATION
from app.extensions.db import db
from app.infrastructure_automation.remote_facts_attempt_state import _lock_job, _start_rows
from app.infrastructure_automation.remote_paired_activation import _ACTION, _TARGET
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_runtime_preparation import _qualified_transaction
from app.models.audit import AuditEvent
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.service import _terminalize
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    Role,
    RoleProof,
    appointment_fingerprint,
    read_protected_appointment,
    verify_role_proof,
)


@dataclass(frozen=True, slots=True, repr=False)
class ResultClosure:
    container_id: str
    launch_nonce: str
    reason: str
    observed_at: datetime
    local_removed: bool
    remote_cessation_verified: bool = False


def closure_ref(context: ResultKeyContext, closure: ResultClosure) -> str:
    if (
        type(closure) is not ResultClosure
        or not _digest(closure.container_id)
        or closure.launch_nonce != context.scope['launch_nonce']
        or closure.reason not in ('denied', 'timeout', 'abnormal_exit', 'invalid_result')
        or closure.observed_at.utcoffset() != timedelta(0)
        or closure.local_removed is not True
        or closure.remote_cessation_verified is not False
    ):
        raise ValueError('Result cessation evidence refused')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.result_local_cessation.v1',
                'context_sha256': sha256(context_wire(context)).hexdigest(),
                'container_id': closure.container_id,
                'launch_nonce': closure.launch_nonce,
                'reason': closure.reason,
                'observed_at': closure.observed_at.isoformat(),
                'local_removed': True,
                'remote_cessation_verified': False,
            }
        )
    ).hexdigest()


def stage_result_failure(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    closure: ResultClosure,
    observer: RoleProof,
    reviewer: RoleProof,
    *,
    verified_native: tuple[str, str, bytes, bytes],
) -> str | None:
    """Called only by protected owner, after exact local namespace removal.

    Historical checkpoint and task lock remain mandatory even after expiry.
    The observer and reviewer independently attest removal, not SSH cessation.
    No grant restoration/revocation, result evidence, retry, or commit here.
    """
    try:
        session = db.session()
        now = datetime.now(UTC)
        ref = closure_ref(context, closure)

        def authorized():
            return (
                read_protected_appointment(
                    project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=verified_native
                )
                == p
                and datetime.now(UTC) - timedelta(seconds=60) <= closure.observed_at <= datetime.now(UTC)
                and observer.nonce != reviewer.nonce
                and all(
                    verify_role_proof(
                        p,
                        proof.statement,
                        proof.signature,
                        role=cast(Role, role),
                        operation=operation,
                        content_ref=ref,
                        nonce=proof.nonce,
                        now=datetime.now(UTC),
                    )
                    for proof, role, operation in (
                        (observer, 'observer', 'observe-result-cessation'),
                        (reviewer, 'reviewer', 'confirm-result-failure'),
                    )
                )
            )

        if (
            not _qualified_transaction()
            or context.appointment != appointment_fingerprint(p)
            or context.project != p.project
            or context.connection_id != p.connection_id
            or not authorized()
        ):
            return None
        rows = (
            session.execute(
                select(AuditEvent)
                .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == context.scope['request_fingerprint'])
                .limit(2)
                .with_for_update(of=AuditEvent)
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        if len(rows) != 1 or rows[0].action != _ACTION:
            return None
        data = rows[0].metadata_json
        if (
            not isinstance(data, dict)
            or data.get('record_fingerprint') != context.checkpoint_fingerprint
            or data.get('record_fingerprint')
            != payload_fingerprint({k: v for k, v in data.items() if k != 'record_fingerprint'})
            or rows[0].actor_user_id != data.get('checker_id')
            or data.get('connection_id') != p.connection_id
            or data.get('job_public_id') != context.binding.job_public_id
            or data.get('attempt_parameter_fingerprint') != context.binding.parameter_fingerprint
            or data.get('measurement_fingerprint') != context.measurement.fingerprint
            or any(
                data.get(k) is not False
                for k in ('runtime_activation_authorized', 'execution_authorized', 'mutation_authorized')
            )
        ):
            return None
        job = _lock_job(context.binding.job_public_id)
        if (
            job is None
            or job.operation != REMOTE_PREFLIGHT_FACTS_OPERATION
            or job.integration_instance_id != p.connection_id
            or job.requested_by_user_id != data.get('maker_id')
            or job.parameter_fingerprint != context.binding.parameter_fingerprint
            or job.max_attempts != 1
            or job.completed_at is not None
            or job.result_summary_json is not None
            or job.result_type is not None
            or job.result_reference is not None
            or job.status not in ('queued', 'running')
            or closure.observed_at < job.queued_at
            or job.started_at is not None
            and closure.observed_at < job.started_at
        ):
            return None
        starts = _start_rows(job.public_id)
        if job.status == 'queued':
            if job.celery_task_id is not None or job.attempt_count != 0 or starts or context.started_at is not None:
                return None
        else:
            if (
                job.celery_task_id != context.scope['task_id']
                or job.attempt_count != 1
                or job.started_at != context.started_at
                or len(starts) != 1
                or not isinstance(starts[0].metadata_json, dict)
                or starts[0].metadata_json.get('record_fingerprint') != context.start_fingerprint
            ):
                return None
            start = starts[0].metadata_json
            if start['record_fingerprint'] != payload_fingerprint(
                {k: v for k, v in start.items() if k != 'record_fingerprint'}
            ):
                return None
        with session.begin_nested():
            if not authorized():
                raise ValueError
            material = {
                'schema_version': 1,
                'job_public_id': job.public_id,
                'checkpoint_fingerprint': context.checkpoint_fingerprint,
                'closure_fingerprint': ref,
                'reason': closure.reason,
                'local_namespace_removed': True,
                'remote_cessation_verified': False,
                'execution_authorized': False,
                'mutation_authorized': False,
                'retry_authorized': False,
            }
            fingerprint = payload_fingerprint(material)
            session.add(
                AuditEvent(
                    actor_user_id=data['checker_id'],
                    target_type='automation_remote_facts_failure',
                    target_id=job.public_id,
                    action='automation.remote.facts_failure_recorded',
                    summary='Isolated local worker removed; remote outcome unverified; no retry.',
                    metadata_json={**material, 'record_fingerprint': fingerprint},
                )
            )
            _terminalize(job, 'expired' if closure.reason == 'timeout' or now >= context.expires_at else 'failed')
            job.error_code = 'REMOTE_FACTS_LOCAL_WORKER_STOPPED'
            job.error_message = 'Local worker stopped; remote cessation and outcome unverified.'
            job.progress_message = 'Worker stopped; no automatic retry'
            job.result_summary_json = {**material, 'full_preflight_verified': False}
            session.flush()
            if not authorized():
                raise ValueError
        return fingerprint
    except Exception:
        return None
