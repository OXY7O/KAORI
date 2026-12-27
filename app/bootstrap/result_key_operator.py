"""Protected canonical result-attempt readback (#5557/#5562).

Only the appointed reviewer may request this redacted, current post-transition
context. The protected deployment owner supplies trusted worker identities and
the independently observed isolated launch challenge. No material, signing,
job or credential mutation, or dispatch.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import cast
from uuid import UUID

from sqlalchemy import select

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_attempt_authority import (
    ConsumedAttemptAuthority,
    consumed_attempt_current,
    decode_consumed_attempt,
)
from app.infrastructure_automation.remote_facts_attempt_state import (
    _attempt_from_ledger,
    _BoundOwnerAttempt,
    _lock_job,
    _matches_start_record,
    _start_rows,
)
from app.infrastructure_automation.remote_paired_activation import (
    _TARGET,
    CurrentPairedRemoteActivation,
    _current_paired_remote_activation,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_result_handoff import RemoteResultBinding, _binding
from app.infrastructure_automation.remote_result_key import _read_receipt
from app.infrastructure_automation.remote_runtime_admission import _Scope
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence, _digest, _time
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.models.audit import AuditEvent
from app.platform_operations.jobs.serialization import to_json_compatible
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    appointment_fingerprint,
    read_protected_appointment,
    verify_role_proof,
)


def valid_result_scope(scope: dict) -> bool:
    try:
        return (
            type(scope) is dict
            and set(scope)
            == {
                'job_public_id',
                'task_id',
                'request_fingerprint',
                'worker_identity',
                'runtime_identity',
                'launch_nonce',
            }
            and all(type(scope[k]) is str and str(UUID(scope[k])) == scope[k] for k in ('job_public_id', 'task_id'))
            and all(_digest(scope[k]) for k in ('request_fingerprint', 'runtime_identity', 'launch_nonce'))
            and type(scope['worker_identity']) is str
            and re.fullmatch(r'automation@[A-Za-z0-9_.-]{1,64}', scope['worker_identity']) is not None
        )
    except (ValueError, TypeError, KeyError):
        return False


def result_read_ref(p: PrincipalAppointment, scope: dict) -> str:
    if not valid_result_scope(scope):
        raise ValueError('Protected result context refused')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.result_context_read.v1',
                'appointment': appointment_fingerprint(p),
                'scope': scope,
            }
        )
    ).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class ResultKeyContext:
    appointment: str
    project: str
    connection_id: int
    scope: dict[str, str]
    binding: RemoteResultBinding
    checkpoint_fingerprint: str
    measurement: RuntimeMeasurementEvidence
    targets: tuple[RemoteFactsTarget, ...]
    expires_at: datetime
    started_at: datetime | None
    start_fingerprint: str | None
    attempt_authority: ConsumedAttemptAuthority | None = None


def valid_result_context(p: PrincipalAppointment, context: ResultKeyContext, *, now: datetime) -> bool:
    try:
        return (
            type(context) is ResultKeyContext
            and context.appointment == appointment_fingerprint(p)
            and context.project == p.project
            and context.connection_id == p.connection_id
            and valid_result_scope(context.scope)
            and _binding(context.binding)['job_public_id'] == context.scope['job_public_id']
            and _digest(context.checkpoint_fingerprint)
            and type(context.measurement) is RuntimeMeasurementEvidence
            and context.measurement.fingerprint == context.binding.runtime_evidence_fingerprint
            and all(
                getattr(context.measurement, k) is False
                for k in ('runtime_activation_authorized', 'execution_authorized', 'mutation_authorized')
            )
            and context.measurement.measured_at <= now < context.expires_at
            and context.measurement.expires_at <= context.measurement.measured_at + timedelta(seconds=60)
            and (
                context.expires_at <= context.measurement.expires_at
                if context.attempt_authority is None
                else (
                    consumed_attempt_current(context.attempt_authority, now=now)
                    and context.attempt_authority.measurement_fingerprint == context.measurement.fingerprint
                    and context.measurement.measured_at
                    <= context.attempt_authority.consumed_at
                    < context.measurement.expires_at
                    and context.attempt_authority.freshness_expires_at <= context.measurement.expires_at
                    and context.expires_at == context.attempt_authority.expires_at
                )
            )
            and len(_qualified_targets(context.targets)) == 3
            and (
                (context.started_at is None and context.start_fingerprint is None)
                or (
                    context.started_at is not None
                    and _digest(context.start_fingerprint)
                    and context.measurement.measured_at <= context.started_at <= now < context.expires_at
                )
            )
        )
    except Exception:
        return False


def context_wire(context: ResultKeyContext) -> bytes:
    data = to_json_compatible(context)
    if context.attempt_authority is None:
        data.pop('attempt_authority', None)
    return canonical_statement(data)


def decode_result_context(
    raw: bytes, p: PrincipalAppointment, scope: dict, *, now: datetime
) -> ResultKeyContext | None:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 16384:
            return None
        obj = json.loads(raw)
        m = obj['measurement']
        measured, expires = _time(m['measured_at']), _time(m['expires_at'])
        deadline = _time(obj['expires_at'])
        if measured is None or expires is None or deadline is None:
            return None
        started = _time(obj['started_at']) if obj['started_at'] is not None else None
        if obj['started_at'] is not None and started is None:
            return None
        value = ResultKeyContext(
            obj['appointment'],
            obj['project'],
            obj['connection_id'],
            obj['scope'],
            RemoteResultBinding(**obj['binding']),
            obj['checkpoint_fingerprint'],
            RuntimeMeasurementEvidence(m['fingerprint'], measured, expires),
            tuple(RemoteFactsTarget(**t) for t in obj['targets']),
            deadline,
            started,
            obj['start_fingerprint'],
            decode_consumed_attempt(canonical_statement(obj['attempt_authority']))
            if obj.get('attempt_authority') is not None
            else None,
        )
        return (
            value
            if value.scope == scope and context_wire(value) == raw and valid_result_context(p, value, now=now)
            else None
        )
    except Exception:
        return None


def _project(
    p: PrincipalAppointment,
    scope: dict,
    source_path: str,
    *,
    _authorize: Callable[[], bool] | None = None,
    _capture_owner: Callable[[_BoundOwnerAttempt], None] | None = None,
    _validate_context: Callable[[ResultKeyContext, CurrentPairedRemoteActivation], bool] | None = None,
) -> ResultKeyContext | None:
    # Actor scope is derived from the durable, independently verified paired
    # checkpoint, never selected by the transport caller.
    rows = (
        db.session.execute(
            select(AuditEvent.metadata_json)
            .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == scope['request_fingerprint'])
            .limit(2)
        )
        .scalars()
        .all()
    )
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    args = {
        'connection_id': p.connection_id,
        'maker_id': rows[0].get('maker_id'),
        'checker_id': rows[0].get('checker_id'),
        **{k: scope[k] for k in ('request_fingerprint', 'worker_identity', 'runtime_identity')},
    }
    if any(type(args[k]) is not int or args[k] <= 0 for k in ('maker_id', 'checker_id')):
        return None
    initial: ResultKeyContext | None = None

    def validate(candidate: CurrentPairedRemoteActivation) -> bool:
        nonlocal initial
        initial = _project_locked_context(p, scope, cast(_Scope, args), candidate)
        return (
            initial is not None
            and (_validate_context is None or _validate_context(initial, candidate))
            and (_authorize is None or _authorize())
        )

    current = _current_paired_remote_activation(
        job_public_id=scope['job_public_id'],
        source_path=source_path,
        _validate_current=validate if _authorize is not None or _validate_context is not None else None,
        **args,
    )
    if current is None:
        return None
    final = _project_locked_context(p, scope, cast(_Scope, args), current)
    if (_authorize is not None or _validate_context is not None) and (initial is None or final != initial):
        return None
    if _authorize is not None and not _authorize():
        return None
    if final is not None and _capture_owner is not None:
        _capture_owner(
            _BoundOwnerAttempt._from_locked(cast(_Scope, args), source_path, scope['job_public_id'], current.authority)
        )
    return final


def _project_locked_context(
    p: PrincipalAppointment, scope: dict, args: _Scope, current: CurrentPairedRemoteActivation
) -> ResultKeyContext | None:
    # A redacted view inside the same locked read; this cannot acquire
    # authority and is never accepted from a transport request.
    job = _lock_job(scope['job_public_id'])
    if job is None or job.status not in ('queued', 'running'):
        return None
    running = job.status == 'running'
    attempt = _attempt_from_ledger(job, cast(_Scope, args), current.authority, started=running)
    if attempt is None:
        return None
    binding = attempt.binding(job.public_id)
    start_ref = None
    if running:
        if job.celery_task_id != scope['task_id']:
            return None
        receipt = _read_receipt(
            binding,
            current.authority.preparation.measurement,
            now=datetime.now(UTC),
            _attempt_authority=current.authority.evidence.attempt_authority,
        )
        if not _matches_start_record(job, scope['task_id'], receipt.fingerprint):
            return None
        start_rows = _start_rows(job.public_id)
        if len(start_rows) != 1 or not isinstance(start_rows[0].metadata_json, dict):
            return None
        start_ref = start_rows[0].metadata_json.get('record_fingerprint')
    elif job.celery_task_id is not None or job.started_at is not None:
        return None
    projected = ResultKeyContext(
        appointment_fingerprint(p),
        p.project,
        p.connection_id,
        scope,
        binding,
        current.checkpoint.fingerprint,
        current.authority.preparation.measurement,
        current.authority.preparation.targets,
        current.checkpoint.expires_at,
        job.started_at,
        start_ref,
        current.authority.evidence.attempt_authority,
    )
    return decode_result_context(context_wire(projected), p, scope, now=datetime.now(UTC))


def read_bound_result_context(
    *,
    p: PrincipalAppointment,
    verified_native: tuple[str, str, bytes, bytes],
    scope: dict,
    nonce: str,
    statement: bytes,
    signature: bytes,
    source_path: str = '/run/kaori/remote-preflight-source',
) -> bytes | None:
    try:

        def authorized():
            return read_protected_appointment(
                project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=verified_native
            ) == p and verify_role_proof(
                p,
                statement,
                signature,
                role='reviewer',
                operation='read-result-key',
                content_ref=result_read_ref(p, scope),
                nonce=nonce,
                now=datetime.now(UTC),
            )

        if not authorized():
            return None
        session = db.session()
        if session.in_transaction() or session.new or session.dirty or session.deleted:
            return None
        try:
            begin_security_review_transaction()
            value = _project(p, scope, source_path, _authorize=authorized)
            if value is None:
                return None
            return context_wire(value)
        finally:
            session.rollback()
    except Exception:
        return None
