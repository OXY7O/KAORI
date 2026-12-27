"""Protected DB-only owner for a single remote-facts launch (#5562).

No routes, general SQL, provider material, signing identity, worker dispatch,
or live invocation. Only a bounded appointed-reviewer request is accepted.
Activation additionally needs separate observer proof of the exact closed
worker namespace. The fixed launcher owns that observation; this module
owns clean PostgreSQL transactions and durable readbacks, never retries.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import cast
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from app.bootstrap.remote_ssh_material_operator import (
    MaterialReadPlan,
    MaterialUseReceipt,
    _encoded,
    current_material_use,
    stage_material_use,
)
from app.bootstrap.result_failure_operator import ResultClosure, closure_ref, stage_result_failure
from app.bootstrap.result_key_operator import (
    ResultKeyContext,
    _project,
    _project_locked_context,
    context_wire,
    decode_result_context,
    valid_result_scope,
)
from app.bootstrap.runtime_decision_operator import (
    DecisionProjection,
    decode_projection,
    project_current_decisions,
    valid_scope,
)
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_facts_attempt_state import (
    _BoundOwnerAttempt,
    _lock_job,
    _stage_claimed_remote_facts_result,
    _stage_remote_facts_started,
)
from app.infrastructure_automation.remote_paired_activation import (
    _ACTION,
    _TARGET,
    CurrentPairedRemoteActivation,
    _current_paired_remote_activation,
    _PairedPredecessors,
    _stage_paired_runtime_activation,
)
from app.infrastructure_automation.remote_runtime_admission import _Scope
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_runtime_preparation import _discover_runtime_ledger_scope
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.models.audit import AuditEvent
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    Role,
    RoleProof,
    appointment_fingerprint,
    read_protected_appointment,
    role_statement,
    verify_role_proof,
)

_SOURCE = '/run/kaori/remote-preflight-source'
_LAUNCH_TARGET = 'automation_remote_result_launch'
_LAUNCH_ACTION = 'automation.remote.result_launch_bound'
_OPERATIONS = ('activate', 'start', 'material', 'read-material', 'result')
_MAX = 65536
_NATIVE = tuple[str, str, bytes, bytes]


@dataclass(frozen=True, slots=True, repr=False)
class LaunchIdentity:
    task_id: str
    launch_nonce: str
    container_id: str


@dataclass(frozen=True, slots=True, repr=False)
class OwnerRequest:
    operation: str
    launch: LaunchIdentity
    scope: dict[str, str]
    evidence: bytes
    payload: bytes = b''


@dataclass(frozen=True, slots=True, repr=False)
class OwnerOutcome:
    # Once commit was attempted, never report a retryable refusal. The caller
    # must preserve the exact launch and reconcile if readback is unavailable.
    status: str
    fingerprint: str | None = None
    private_wire: bytes | None = None


def _valid_launch(launch: LaunchIdentity) -> bool:
    try:
        return (
            type(launch) is LaunchIdentity
            and str(UUID(launch.task_id)) == launch.task_id
            and _digest(launch.launch_nonce)
            and _digest(launch.container_id)
        )
    except (TypeError, ValueError, AttributeError):
        return False


def request_wire(request: OwnerRequest) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_owner_request.v1',
            'operation': request.operation,
            'launch': asdict(request.launch),
            'scope': request.scope,
            'evidence': request.evidence.hex(),
            'payload': request.payload.hex(),
        }
    )


def _evidence(
    request: OwnerRequest, p: PrincipalAppointment, now: datetime
) -> DecisionProjection | ResultKeyContext | None:
    try:
        if (
            type(request) is not OwnerRequest
            or request.operation not in _OPERATIONS
            or not _valid_launch(request.launch)
            or type(request.evidence) is not bytes
            or not 0 < len(request.evidence) <= 16384
            or type(request.payload) is not bytes
            or len(request.payload) > 16384
        ):
            return None
        if request.operation == 'activate':
            if request.payload or not valid_scope(request.scope):
                return None
            nonce = json.loads(request.evidence)['nonce']
            return decode_projection(request.evidence, p, request.scope, nonce=nonce, now=now)
        if (
            not valid_result_scope(request.scope)
            or request.scope['task_id'] != request.launch.task_id
            or request.scope['launch_nonce'] != request.launch.launch_nonce
        ):
            return None
        context = decode_result_context(request.evidence, p, request.scope, now=now)
        if context is None:
            return None
        if request.operation == 'start':
            return context if context.started_at is None and len(request.payload) == 64 else None
        if context.started_at is None:
            return None
        if request.operation in ('material', 'read-material'):
            return context if not request.payload else None
        return context if request.payload else None
    except Exception:
        return None


def decode_request(raw: bytes, p: PrincipalAppointment, *, now: datetime) -> OwnerRequest | None:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= _MAX:
            return None
        obj = json.loads(raw)
        request = OwnerRequest(
            obj['operation'],
            LaunchIdentity(**obj['launch']),
            obj['scope'],
            bytes.fromhex(obj['evidence']),
            bytes.fromhex(obj['payload']),
        )
        return request if request_wire(request) == raw and _evidence(request, p, now) is not None else None
    except Exception:
        return None


def request_ref(p: PrincipalAppointment, request: OwnerRequest) -> str:
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.result_owner_authorization.v1',
                'appointment': appointment_fingerprint(p),
                'request_sha256': sha256(request_wire(request)).hexdigest(),
            }
        )
    ).hexdigest()


def authorize_request(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    request: OwnerRequest,
    *,
    nonce: str,
    now: datetime,
    role: Role = 'reviewer',
) -> RoleProof | None:
    """Only fixed typed requests, not arbitrary statements or general signing."""
    try:
        decoded = _evidence(request, p, now)
        if decoded is None:
            return None
        if role == 'reviewer':
            expected = p.reviewer_key
            operation = 'authorize-result-transaction'
        elif role == 'observer' and request.operation == 'activate':
            expected = p.observer_key
            operation = 'observe-result-launch'
        else:
            return None
        if key.public_key().public_bytes_raw() != expected:
            return None
        statement = role_statement(
            p,
            role=role,
            operation=operation,
            content_ref=request_ref(p, request),
            nonce=nonce,
            issued_at=now,
            expires_at=min(now + timedelta(seconds=60), decoded.expires_at),
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def _appointment(p: PrincipalAppointment, native: _NATIVE) -> bool:
    return (
        read_protected_appointment(
            project=p.project,
            cluster=p.cluster,
            connection_id=p.connection_id,
            verified_native=native,
        )
        == p
    )


def _authorized(
    p: PrincipalAppointment, native: _NATIVE, req: OwnerRequest, reviewer: RoleProof, observer: RoleProof | None
) -> bool:
    now = datetime.now(UTC)
    if not _appointment(p, native) or _evidence(req, p, now) is None:
        return False
    ref = request_ref(p, req)
    if not verify_role_proof(
        p,
        reviewer.statement,
        reviewer.signature,
        role='reviewer',
        operation='authorize-result-transaction',
        content_ref=ref,
        nonce=reviewer.nonce,
        now=now,
    ):
        return False
    if req.operation != 'activate':
        return observer is None
    return (
        observer is not None
        and observer.nonce != reviewer.nonce
        and verify_role_proof(
            p,
            observer.statement,
            observer.signature,
            role='observer',
            operation='observe-result-launch',
            content_ref=ref,
            nonce=observer.nonce,
            now=now,
        )
    )


def _paired_scope(p: PrincipalAppointment, context: ResultKeyContext) -> _Scope | None:
    rows = (
        db.session.execute(
            select(AuditEvent)
            .where(
                AuditEvent.target_type == _TARGET,
                AuditEvent.target_id == context.scope['request_fingerprint'],
            )
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    if len(rows) != 1 or rows[0].action != _ACTION or not isinstance(rows[0].metadata_json, dict):
        return None
    record = rows[0].metadata_json
    maker, checker = record.get('maker_id'), record.get('checker_id')
    if (
        type(maker) is not int
        or type(checker) is not int
        or maker <= 0
        or checker <= 0
        or maker == checker
        or record.get('record_fingerprint') != context.checkpoint_fingerprint
        or record.get('record_fingerprint')
        != payload_fingerprint({k: v for k, v in record.items() if k != 'record_fingerprint'})
        or record.get('job_public_id') != context.binding.job_public_id
        or rows[0].actor_user_id != record.get('checker_id')
        or record.get('connection_id') != p.connection_id
        or any(
            record.get(k) is not False
            for k in ('execution_authorized', 'mutation_authorized', 'runtime_activation_authorized')
        )
    ):
        return None
    return {
        'connection_id': p.connection_id,
        'maker_id': maker,
        'checker_id': checker,
        'request_fingerprint': context.scope['request_fingerprint'],
        'worker_identity': context.scope['worker_identity'],
        'runtime_identity': context.scope['runtime_identity'],
    }


def _launch_record(context: ResultKeyContext, launch: LaunchIdentity) -> dict:
    queued = replace(context, started_at=None, start_fingerprint=None)
    material = {
        'schema_version': 1,
        'job_public_id': context.binding.job_public_id,
        'checkpoint_fingerprint': context.checkpoint_fingerprint,
        'context_sha256': sha256(context_wire(queued)).hexdigest(),
        'task_id': launch.task_id,
        'launch_nonce_sha256': sha256(launch.launch_nonce.encode('ascii')).hexdigest(),
        'container_id_sha256': sha256(launch.container_id.encode('ascii')).hexdigest(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    return {**material, 'record_fingerprint': payload_fingerprint(material)}


def _launch_current(p: PrincipalAppointment, context: ResultKeyContext, launch: LaunchIdentity) -> bool:
    if (
        not _valid_launch(launch)
        or context.scope['task_id'] != launch.task_id
        or context.scope['launch_nonce'] != launch.launch_nonce
    ):
        return False
    args = _paired_scope(p, context)
    if args is None:
        return False
    rows = (
        db.session.execute(
            select(AuditEvent)
            .where(
                AuditEvent.target_type == _LAUNCH_TARGET,
                AuditEvent.target_id == context.binding.job_public_id,
            )
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    return (
        len(rows) == 1
        and rows[0].action == _LAUNCH_ACTION
        and rows[0].actor_user_id == args['checker_id']
        and rows[0].metadata_json == _launch_record(context, launch)
    )


def _activate(
    p: PrincipalAppointment, request: OwnerRequest, projection: DecisionProjection, source_path: str
) -> ResultKeyContext | None:
    selectors = _discover_runtime_ledger_scope(connection_id=p.connection_id)
    if selectors is None or selectors['request_fingerprint'] != request.scope['request_fingerprint']:
        return None
    scope: _Scope = {
        **selectors,
        'worker_identity': request.scope['worker_identity'],
        'runtime_identity': request.scope['runtime_identity'],
    }

    def validate(predecessors: _PairedPredecessors) -> bool:
        # This callback can only reject a fully qualified owner-local read.
        # It never supplies preparation, receipt or transition authority.
        return (
            predecessors.admission.target_authority_ref == projection.target_authority_ref
            and project_current_decisions(
                p,
                predecessors.ledger,
                predecessors.preparation,
                predecessors.review,
                request.scope,
                nonce=projection.nonce,
                now=datetime.now(UTC),
            )
            == projection
        )

    staged: CurrentPairedRemoteActivation | None = None

    def capture(value: CurrentPairedRemoteActivation):
        nonlocal staged
        staged = value

    checkpoint = _stage_paired_runtime_activation(
        source_path=source_path, _validate_predecessors=validate, _capture_staged=capture, **scope
    )
    if checkpoint is None or staged is None or staged.checkpoint != checkpoint:
        return None
    result_scope = {
        'job_public_id': checkpoint.job_public_id,
        'task_id': request.launch.task_id,
        'launch_nonce': request.launch.launch_nonce,
        'request_fingerprint': scope['request_fingerprint'],
        'worker_identity': scope['worker_identity'],
        'runtime_identity': scope['runtime_identity'],
    }
    # Build the exact worker context from the final staged view under the
    # same locked transaction. This cannot escape through the input wire;
    # run_owner_request still independently reads all durable scope and
    # receipts both before and after commit.
    context = _project_locked_context(p, result_scope, scope, staged)
    if context is None or context.checkpoint_fingerprint != checkpoint.fingerprint or context.started_at is not None:
        return None
    db.session.add(
        AuditEvent(
            actor_user_id=scope['checker_id'],
            target_type=_LAUNCH_TARGET,
            target_id=context.binding.job_public_id,
            action=_LAUNCH_ACTION,
            summary='Exact isolated result worker bound; no mutation or execution authority.',
            metadata_json=_launch_record(context, request.launch),
        )
    )
    db.session.flush()
    return context if _launch_current(p, context, request.launch) else None


def _material_wire(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    source_path: str,
    *,
    _capture_owner: Callable[[_BoundOwnerAttempt], None] | None = None,
) -> tuple[str, bytes] | None:
    owner_kwargs = {'_capture_owner': _capture_owner} if _capture_owner is not None else {}
    result = current_material_use(p, context, source_path=source_path, **owner_kwargs)
    if result is None:
        return None
    return _encode_material_readback(*result)


def _encode_material_readback(plan: MaterialReadPlan, receipt: MaterialUseReceipt) -> tuple[str, bytes]:
    return receipt.fingerprint, canonical_statement(
        {
            'schema': 'kaori.automation.committed_material_use.v1',
            'plan': _encoded(plan).hex(),
            'receipt': {**asdict(receipt), 'expires_at': receipt.expires_at.isoformat()},
        }
    )


def _readback(
    p: PrincipalAppointment,
    request: OwnerRequest,
    context: ResultKeyContext,
    fingerprint: str,
    source_path: str,
) -> bytes | None:
    if not _launch_current(p, context, request.launch):
        return None
    if request.operation == 'result':
        scope = _paired_scope(p, context)
        if scope is None:
            return None
        current = _current_paired_remote_activation(
            job_public_id=context.binding.job_public_id,
            source_path=source_path,
            expected_terminal_result=fingerprint,
            **scope,
        )
        return b'' if current is not None and current.checkpoint.fingerprint == context.checkpoint_fingerprint else None
    if request.operation in ('activate', 'start'):
        if _project(p, context.scope, source_path) != context:
            return None
        return context_wire(context)
    # The canonical material reader already validates the exact context in
    # its two complete independently locked authority passes.
    result = _material_wire(p, context, source_path)
    return result[1] if result is not None and result[0] == fingerprint else None


def run_owner_request(
    p: PrincipalAppointment,
    request: OwnerRequest,
    reviewer: RoleProof,
    *,
    verified_native: _NATIVE,
    observer: RoleProof | None = None,
    source_path: str = _SOURCE,
) -> OwnerOutcome:
    """Own one clean transaction; return only verified fresh committed readback."""
    refused = OwnerOutcome('refused')
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return refused
    attempted = False
    committed = False
    fingerprint = None
    precommit_readback = None
    try:
        if not _authorized(p, verified_native, request, reviewer, observer):
            return refused
        evidence = _evidence(request, p, datetime.now(UTC))
        begin_security_review_transaction()
        if type(evidence) is DecisionProjection:
            context = _activate(p, request, evidence, source_path)
            fingerprint = context.checkpoint_fingerprint if context else None
        elif type(evidence) is ResultKeyContext:
            context = evidence
            bound_owner: _BoundOwnerAttempt | None = None

            def capture(value: _BoundOwnerAttempt):
                nonlocal bound_owner
                bound_owner = value

            if (
                request.operation == 'start'
                and _project(p, context.scope, source_path, _capture_owner=capture) != context
            ) or not _launch_current(p, context, request.launch):
                return refused
            scope = _paired_scope(p, context)
            if scope is None:
                return refused
            if request.operation == 'start':
                fingerprint = _stage_remote_facts_started(
                    job_public_id=context.binding.job_public_id,
                    task_id=request.launch.task_id,
                    source_path=source_path,
                    proof=request.payload,
                    require_paired=True,
                    _bound_owner=bound_owner,
                    **scope,
                )
                if not _launch_current(p, context, request.launch):
                    return refused
                started = _project(p, context.scope, source_path)
                if (
                    fingerprint is None
                    or started is None
                    or started.started_at is None
                    or started.start_fingerprint != fingerprint
                    or replace(started, started_at=None, start_fingerprint=None) != context
                ):
                    return refused
                context = started
                precommit_readback = context_wire(started)
            elif request.operation == 'material':

                def capture_material(plan: MaterialReadPlan, receipt: MaterialUseReceipt) -> bool:
                    nonlocal precommit_readback
                    if not _launch_current(p, context, request.launch):
                        return False
                    precommit_readback = _encode_material_readback(plan, receipt)[1]
                    return True

                receipt = stage_material_use(p, context, source_path=source_path, _capture_current=capture_material)
                fingerprint = receipt.fingerprint if receipt else None
            elif request.operation == 'read-material':
                current = _material_wire(p, context, source_path)
                if current is None or not _authorized(p, verified_native, request, reviewer, observer):
                    return refused
                return OwnerOutcome('current', current[0], current[1])
            elif request.operation == 'result':
                # A worker signature alone is insufficient: the exact material
                # use must have been committed and remain independently current.
                # This exact material read already runs two independent locked
                # paired projections and validates the committed marker. Capture
                # its single-use owner context only after successful final readback.
                if _material_wire(p, context, source_path, _capture_owner=capture) is None or bound_owner is None:
                    return refused
                fingerprint = _stage_claimed_remote_facts_result(
                    job_public_id=context.binding.job_public_id,
                    task_id=request.launch.task_id,
                    source_path=source_path,
                    wire=request.payload,
                    require_paired=True,
                    _bound_owner=bound_owner,
                    **scope,
                )
        else:
            return refused
        if context is None or not _digest(fingerprint):
            return refused
        ref = cast(str, fingerprint)
        expected = (
            precommit_readback if precommit_readback is not None else _readback(p, request, context, ref, source_path)
        )
        if expected is None or not _authorized(p, verified_native, request, reviewer, observer):
            return refused
        attempted = True
        session.commit()
        committed = True
        begin_security_review_transaction()
        observed = _readback(p, request, context, ref, source_path)
        if observed != expected or not _authorized(p, verified_native, request, reviewer, observer):
            return OwnerOutcome('committed-unverified', ref)
        return OwnerOutcome('committed', ref, observed)
    except Exception:
        return (
            OwnerOutcome('committed-unverified' if committed else 'commit-unknown', fingerprint)
            if attempted
            else refused
        )
    finally:
        session.rollback()


def failure_identity_matches(context: ResultKeyContext, launch: LaunchIdentity, closure: ResultClosure) -> bool:
    try:
        return (
            _valid_launch(launch)
            and context.scope['task_id'] == launch.task_id
            and context.scope['launch_nonce'] == launch.launch_nonce
            and closure.container_id == launch.container_id
            and closure_ref(context, closure) is not None
        )
    except Exception:
        return False


def commit_failure(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    launch: LaunchIdentity,
    closure: ResultClosure,
    observer: RoleProof,
    reviewer: RoleProof,
    *,
    verified_native: _NATIVE,
) -> OwnerOutcome:
    """Historical exact local removal, even after expiry; never claim remote stop."""
    refused = OwnerOutcome('refused')
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return refused
    attempted = committed = False
    fingerprint = None
    try:
        if not failure_identity_matches(context, launch, closure) or not _appointment(p, verified_native):
            return refused
        begin_security_review_transaction()
        if not _launch_current(p, context, launch):
            return refused
        fingerprint = stage_result_failure(p, context, closure, observer, reviewer, verified_native=verified_native)
        if fingerprint is None:
            return refused
        attempted = True
        session.commit()
        committed = True
        begin_security_review_transaction()
        job = _lock_job(context.binding.job_public_id)
        rows = (
            db.session.execute(
                select(AuditEvent)
                .where(
                    AuditEvent.target_type == 'automation_remote_facts_failure',
                    AuditEvent.target_id == context.binding.job_public_id,
                )
                .limit(2)
                .with_for_update(of=AuditEvent)
            )
            .scalars()
            .all()
        )
        data = rows[0].metadata_json if len(rows) == 1 else None
        scope = _paired_scope(p, context)
        if (
            scope is None
            or len(rows) != 1
            or rows[0].actor_user_id != scope['checker_id']
            or rows[0].action != 'automation.remote.facts_failure_recorded'
            or not _appointment(p, verified_native)
            or not _launch_current(p, context, launch)
            or job is None
            or job.status not in ('failed', 'expired')
            or not isinstance(data, dict)
            or data.get('record_fingerprint') != fingerprint
            or data.get('record_fingerprint')
            != payload_fingerprint({k: v for k, v in data.items() if k != 'record_fingerprint'})
            or data.get('local_namespace_removed') is not True
            or data.get('remote_cessation_verified') is not False
            or data.get('execution_authorized') is not False
            or data.get('mutation_authorized') is not False
            or data.get('retry_authorized') is not False
            or data.get('closure_fingerprint') != closure_ref(context, closure)
            or job.result_summary_json
            != {**{k: v for k, v in data.items() if k != 'record_fingerprint'}, 'full_preflight_verified': False}
        ):
            return OwnerOutcome('committed-unverified', fingerprint)
        return OwnerOutcome('committed', fingerprint)
    except Exception:
        return (
            OwnerOutcome('committed-unverified' if committed else 'commit-unknown', fingerprint)
            if attempted
            else refused
        )
    finally:
        session.rollback()


def failure_wire(context: ResultKeyContext, launch: LaunchIdentity, closure: ResultClosure) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_owner_failure.v1',
            'context': context_wire(context).hex(),
            'scope': context.scope,
            'launch': asdict(launch),
            'closure': {**asdict(closure), 'observed_at': closure.observed_at.isoformat()},
        }
    )


def decode_failure_wire(
    raw: bytes, p: PrincipalAppointment, *, now: datetime
) -> tuple[ResultKeyContext, LaunchIdentity, ResultClosure] | None:
    """Recover only the exact historical context; no expiry extension."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= _MAX:
            return None
        obj = json.loads(raw)
        context_raw = bytes.fromhex(obj['context'])
        context_obj = json.loads(context_raw)
        expires = datetime.fromisoformat(context_obj['expires_at'])
        observed = datetime.fromisoformat(obj['closure']['observed_at'])
        if not now - timedelta(seconds=60) <= observed <= now:
            return None
        historical = min(observed, expires - timedelta(microseconds=1))
        context = decode_result_context(context_raw, p, obj['scope'], now=historical)
        launch = LaunchIdentity(**obj['launch'])
        closure = ResultClosure(**{**obj['closure'], 'observed_at': observed})
        if (
            context is None
            or not failure_identity_matches(context, launch, closure)
            or failure_wire(context, launch, closure) != raw
        ):
            return None
        return context, launch, closure
    except Exception:
        return None
