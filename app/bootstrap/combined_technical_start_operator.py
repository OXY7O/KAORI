"""Protected DB owner for exact combined start and independent current readback."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.bootstrap.combined_technical_owner_operator import (
    CombinedAdmissionRequest,
    admission_request_wire,
    attempt_wire,
    decode_admission_request,
    decode_attempt_wire,
)
from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome, run_verified_owner_transaction
from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedStagedAttempt,
    CombinedStartedAttempt,
    CombinedWorkerStartEvidence,
    _start_record,
    current_combined_worker,
    stage_combined_worker_start,
)
from app.infrastructure_automation.remote_combined_technical_source import review_combined_technical_source_candidate
from app.infrastructure_automation.remote_combined_technical_transport import (
    _attempt,
    _bytes,
    _data,
    _fields,
    _obj,
    _worker_start,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer.worker_authority_principals import (
    appointment_fingerprint,
    read_protected_appointment,
    verify_role_proof,
)

MAX_START_REQUEST = 230000
START_ACTIONS = {'start': 'authorize-combined-start-owner', 'read-start': 'read-combined-start-owner'}
FLAGS = {'execution_authorized': False, 'mutation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class CombinedStartOwnerRequest:
    operation: str
    admission: CombinedAdmissionRequest
    attempt: CombinedStagedAttempt
    start: CombinedWorkerStartEvidence


def start_owner_request_wire(operation, binding, targets, authority, attempt, start):
    if operation not in START_ACTIONS:
        raise ValueError('Exact combined start operation required')
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_start_owner_request.v1',
            'operation': operation,
            'admission': admission_request_wire('read', binding, targets, authority).hex(),
            'attempt': _data(attempt),
            'start': _data(start),
            **FLAGS,
        }
    )


def decode_start_owner_request(raw, p, *, read_pins, now, require_fresh=False):
    try:
        row = _obj(
            raw,
            {'operation', 'admission', 'attempt', 'start', *FLAGS},
            limit=MAX_START_REQUEST,
            schema='kaori.automation.combined_start_owner_request.v1',
        )
        operation = row['operation']
        if operation not in START_ACTIONS or any(row[k] is not False for k in FLAGS):
            return None
        body = _bytes(row['admission'], maximum=80000)
        admission = decode_admission_request(body, p, read_pins=read_pins, now=now)
        if admission is None or admission.operation != 'read':
            return None
        attempt = _attempt(row['attempt'])
        if decode_attempt_wire(attempt_wire(attempt), admission, now=now) != attempt:
            return None
        start = _worker_start(row['start'])
        record = _start_record(admission.binding, attempt, admission.authority, start, now)
        if (
            require_fresh
            and operation == 'start'
            and (now - start.started_at > timedelta(seconds=5) or now >= start.observation.expires_at)
        ):
            return None
        expected = start_owner_request_wire(
            operation, admission.binding, admission.targets, admission.authority, attempt, start
        )
        return CombinedStartOwnerRequest(operation, admission, attempt, start) if expected == raw and record else None
    except Exception:
        return None


def start_owner_ref(p, raw, operation):
    if operation not in START_ACTIONS or type(raw) is not bytes or not 0 < len(raw) <= MAX_START_REQUEST:
        raise ValueError('Exact combined start owner intent required')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_start_owner_intent.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'connection_id': p.connection_id,
                'operation': operation,
                'request_sha256': sha256(raw).hexdigest(),
            }
        )
    ).hexdigest()


def run_combined_start_owner(p, verified_native, raw, reviewer, *, nonce, read_pins):
    refused = VerifiedOwnerOutcome('refused')
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return refused
    try:
        initial = decode_start_owner_request(raw, p, read_pins=read_pins, now=datetime.now(UTC), require_fresh=True)
        if initial is None:
            return refused
        native = read_pins()
        if native is None:
            return refused
        a = initial.admission

        def authorized():
            return (
                read_protected_appointment(
                    project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=verified_native
                )
                == p
                and read_pins() == native
                and reviewer.nonce == nonce
                and verify_role_proof(
                    p,
                    reviewer.statement,
                    reviewer.signature,
                    role='reviewer',
                    operation=START_ACTIONS[initial.operation],
                    content_ref=start_owner_ref(p, raw, initial.operation),
                    nonce=nonce,
                    now=datetime.now(UTC),
                )
            )

        def source_current():
            return review_combined_technical_source_candidate(SOURCE_PATH) == a.authority.source

        def read_current():
            if not authorized():
                return None
            return (
                a.authority
                if decode_start_owner_request(raw, p, read_pins=read_pins, now=datetime.now(UTC)) == initial
                else None
            )

        args = dict(binding=a.binding, targets=a.targets, read_current=read_current)

        def stage():
            return stage_combined_worker_start(
                **args, start=initial.start, now=datetime.now(UTC), expected_attempt=initial.attempt
            )

        def read():
            return current_combined_worker(**args, start=initial.start, now=datetime.now(UTC))

        return run_verified_owner_transaction(
            session=session,
            begin=begin_security_review_transaction,
            authorize=authorized,
            source_current=source_current,
            read=read,
            stage=stage if initial.operation == 'start' else None,
            fingerprint=lambda value: value.start_fingerprint,
            before_commit=lambda value: (
                datetime.now(UTC) < min(initial.start.observation.expires_at, value.attempt.consumed.expires_at)
            ),
        )
    except Exception:
        return refused


def started_wire(value):
    return canonical_statement(
        {'schema': 'kaori.automation.combined_started_owner_readback.v1', 'started': _data(value), **FLAGS}
    )


def decode_started_wire(raw, request, *, now):
    try:
        row = _obj(raw, {'started', *FLAGS}, limit=16384, schema='kaori.automation.combined_started_owner_readback.v1')
        v = _fields(row['started'], CombinedStartedAttempt)
        result = CombinedStartedAttempt(
            **{**v, 'attempt': _attempt(v['attempt']), 'started_at': _timestamp(v['started_at'])}
        )
        a = request.admission
        if (
            any(row[k] is not False for k in FLAGS)
            or result.execution_authorized is not False
            or result.mutation_authorized is not False
            or result.attempt != request.attempt
            or result.task_id != request.start.authority.task_id
            or result.started_at != request.start.started_at
            or result.start_fingerprint
            != payload_fingerprint(_start_record(a.binding, result.attempt, a.authority, request.start, now))
            or started_wire(result) != raw
        ):
            return None
        return result
    except Exception:
        return None
