"""Protected exact post-start owner for the one combined read-only operation.

The same fixed transaction owner reads, stages and independently reads again.
No user action, new attempt, general material access or executable admission.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select

from app.bootstrap.combined_technical_fresh_start_request import decode_fresh_owner_request, fresh_owner_request_wire
from app.bootstrap.combined_technical_owner_operator import CombinedAdmissionRequest
from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome, run_verified_owner_transaction
from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
from app.bootstrap.combined_technical_start_operator import (
    CombinedStartOwnerRequest,
    decode_start_owner_request,
    decode_started_wire,
    start_owner_request_wire,
    started_wire,
)
from app.bootstrap.combined_technical_witness_readback import read_protected_combined_witnesses
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation import remote_combined_technical_material as material
from app.infrastructure_automation import remote_combined_technical_replacement as replacement
from app.infrastructure_automation import remote_combined_technical_stage as stage
from app.infrastructure_automation.remote_combined_technical_confirmed_start import (
    ConfirmedFreshWorkerStart,
    historical_confirmation_marker_matches,
)
from app.infrastructure_automation.remote_combined_technical_controller import (
    _ACTION as ADMISSION_ACTION,
)
from app.infrastructure_automation.remote_combined_technical_controller import (
    _START_ACTION,
    CombinedStartedAttempt,
    _marker_rows,
    _start_record,
    _start_rows,
    current_combined_worker,
)
from app.infrastructure_automation.remote_combined_technical_controller import (
    _record as admission_record,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    lifecycle_statement,
    verify_lifecycle_observation,
)
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_source import review_combined_technical_source_candidate
from app.infrastructure_automation.remote_combined_technical_start_admission import CombinedFreshWorkerStart
from app.infrastructure_automation.remote_combined_technical_transport import (
    MAX_COMBINED_RESULT_WIRE,
    CombinedWorkerIntake,
    _bytes,
    _data,
    _fields,
    _launch_observation,
    _obj,
    _replacement,
    _replacement_review,
    decode_combined_material,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.security_review import begin_security_review_transaction
from app.models.job import JobExecution
from app.models.notification import Notification
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer.worker_authority_principals import (
    appointment_fingerprint,
    read_protected_appointment,
    verify_role_proof,
)

MAX_POST_REQUEST = 950000
POST_ACTIONS = {
    'read-confirmed-start': 'read-combined-start-owner',
    'review-replacement': 'review-combined-replacement',
    'replace': 'authorize-combined-replacement-owner',
    'read-replacement': 'read-combined-replacement-owner',
    'material': 'authorize-combined-material-owner',
    'read-material': 'read-combined-material-owner',
    'result': 'authorize-combined-result-owner',
    'read-result': 'read-combined-result-owner',
}
WRITES = frozenset(('replace', 'material', 'result'))
FLAGS = {'execution_authorized': False, 'mutation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class CombinedPostStartRequest:
    operation: str
    basis: CombinedStartOwnerRequest
    started: CombinedStartedAttempt
    review: object | None = None
    reviewer_signature: bytes | None = None
    replacement: object | None = None
    receipt: object | None = None
    result_wire: bytes | None = None
    removed: object | None = None


@dataclass(frozen=True, slots=True, repr=False)
class CombinedMaterialOwnerReadback:
    plan: material.CombinedMaterialPlan
    receipt: material.CombinedMaterialUseReceipt


@dataclass(frozen=True, slots=True, repr=False)
class CombinedTerminalReadback:
    job_public_id: str
    result_fingerprint: str
    state: str = 'partially_succeeded'
    result_type: str = stage.COMBINED_TECHNICAL_RESULT_TYPE
    execution_authorized: bool = False
    full_preflight_verified: bool = False


def _proof_data(value):
    data = _data(value)
    del data['started']
    return data


def fresh_poststart_basis(confirmed, targets):
    if type(confirmed) is not ConfirmedFreshWorkerStart:
        raise ValueError('Exact confirmed fresh start required')
    c = confirmed.context
    return CombinedStartOwnerRequest(
        'read-start', CombinedAdmissionRequest('read', c.binding, targets, c.authority), c.attempt, confirmed
    )


def _fresh_basis_wire(basis):
    s = basis.start
    return fresh_owner_request_wire(
        'confirm',
        s.context,
        basis.admission.targets,
        nonce=s.reservation.nonce,
        reservation=s.reservation,
        proof=s.start.proof,
        confirmation=s.confirmation,
        acceptance=s.acceptance,
    )


def _decode_fresh_basis(raw, p, *, read_pins, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 230000:
            return None
        row = json.loads(raw)
        accepted_at = _timestamp(row['acceptance']['accepted_at'])
        if accepted_at > now:
            return None
        req = decode_fresh_owner_request(raw, p, read_pins=read_pins, now=accepted_at)
        if req is None or req.operation != 'confirm':
            return None
        confirmed = ConfirmedFreshWorkerStart(
            CombinedFreshWorkerStart(req.context, req.proof), req.reservation, req.confirmation, req.acceptance
        )
        basis = fresh_poststart_basis(confirmed, req.targets)
        return basis if _fresh_basis_wire(basis) == raw else None
    except Exception:
        return None


def poststart_request_wire(
    operation,
    basis,
    started,
    *,
    review=None,
    reviewer_signature=None,
    replacement_proof=None,
    receipt=None,
    result_wire=None,
    removed=None,
):
    if operation not in POST_ACTIONS:
        raise ValueError('Exact post-start owner operation required')
    a = basis.admission
    split = type(basis.start) is ConfirmedFreshWorkerStart
    body = (
        _fresh_basis_wire(basis)
        if split
        else start_owner_request_wire('read-start', a.binding, a.targets, a.authority, basis.attempt, basis.start)
    )
    return canonical_statement(
        {
            'schema': (
                'kaori.automation.combined_fresh_poststart_owner_request.v1'
                if split
                else 'kaori.automation.combined_poststart_owner_request.v1'
            ),
            'operation': operation,
            'basis': body.hex(),
            'started': started_wire(started).hex(),
            'review': _data(review) if review is not None else None,
            'reviewer_signature': reviewer_signature.hex() if reviewer_signature is not None else None,
            'replacement': _proof_data(replacement_proof) if replacement_proof is not None else None,
            'receipt': _data(receipt) if receipt is not None else None,
            'result_wire': result_wire.hex() if result_wire is not None else None,
            'removed': _data(removed) if removed is not None else None,
            **FLAGS,
        }
    )


def _receipt(row):
    return material.CombinedMaterialUseReceipt(
        **{**_fields(row, material.CombinedMaterialUseReceipt), 'expires_at': _timestamp(row['expires_at'])}
    )


def _historical_time(basis):
    # Used only to verify immutable signed start evidence for a terminal read,
    # never to create a new attempt or permit a later material write.
    obj = json.loads(basis)
    start = obj['start']
    receipt = json.loads(_bytes(start['authority']['receipt_wire']))
    return max(_timestamp(start['observation']['observed_at']), _timestamp(receipt['payload']['issued_at']))


def decode_poststart_request(raw, p, *, read_pins, now, require_fresh=False):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_POST_REQUEST:
            return None
        schema = json.loads(raw)['schema']
        if schema not in (
            'kaori.automation.combined_poststart_owner_request.v1',
            'kaori.automation.combined_fresh_poststart_owner_request.v1',
        ):
            return None
        split = schema == 'kaori.automation.combined_fresh_poststart_owner_request.v1'
        row = _obj(
            raw,
            {
                'operation',
                'basis',
                'started',
                'review',
                'reviewer_signature',
                'replacement',
                'receipt',
                'result_wire',
                'removed',
                *FLAGS,
            },
            limit=MAX_POST_REQUEST,
            schema=schema,
        )
        operation = row['operation']
        if (
            operation not in POST_ACTIONS
            or (operation == 'read-confirmed-start' and not split)
            or any(row[k] is not False for k in FLAGS)
        ):
            return None
        # Terminal reconciliation is a historical read, not an active grant.
        basis_raw = _bytes(row['basis'], maximum=230000)
        if split:
            basis = _decode_fresh_basis(basis_raw, p, read_pins=read_pins, now=now)
            if basis is None or operation != 'read-result' and now >= basis.attempt.consumed.expires_at:
                return None
            check_at = basis.start.acceptance.accepted_at if operation == 'read-result' else now
        else:
            check_at = _historical_time(basis_raw) if operation == 'read-result' else now
            if check_at > now:
                return None
            basis = decode_start_owner_request(basis_raw, p, read_pins=read_pins, now=check_at)
        if basis is None or basis.operation != 'read-start':
            return None
        started = decode_started_wire(_bytes(row['started']), basis, now=check_at)
        if started is None:
            return None
        a = basis.admission
        review = sig = proof = receipt = result = removed = None
        active_fields = {
            k
            for k in ('review', 'reviewer_signature', 'replacement', 'receipt', 'result_wire', 'removed')
            if row[k] is not None
        }
        expected = (
            set()
            if operation in ('review-replacement', 'read-confirmed-start')
            else {'review', 'reviewer_signature'}
            if operation == 'replace'
            else {'replacement'}
            if operation in ('read-replacement', 'material', 'read-material')
            else {'replacement', 'receipt', 'result_wire', 'removed'}
        )
        if active_fields != expected:
            return None
        if operation == 'replace':
            review = _replacement_review(row['review'])
            sig = _bytes(row['reviewer_signature'], length=64)
            if not now < review.expires_at:
                return None
            Ed25519PublicKey.from_public_bytes(a.authority.reviewer_key).verify(
                sig, replacement.combined_replacement_statement(a.binding, review, started)
            )
        elif 'replacement' in active_fields:
            proof = _replacement(row['replacement'], started)
            if (
                not _digest(proof.replacement_fingerprint)
                or proof.marker_fingerprint != payload_fingerprint(replacement._record(a.binding, proof))
                or not check_at < proof.review.expires_at
            ):
                return None
            Ed25519PublicKey.from_public_bytes(a.authority.reviewer_key).verify(
                proof.reviewer_signature, replacement.combined_replacement_statement(a.binding, proof.review, started)
            )
        if operation in ('result', 'read-result'):
            receipt = _receipt(row['receipt'])
            result = _bytes(row['result_wire'], maximum=MAX_COMBINED_RESULT_WIRE)
            removed = _launch_observation(row['removed'])
            if (
                receipt.job_public_id != a.binding.job_public_id
                or receipt.start_fingerprint != started.start_fingerprint
                or receipt.replacement_fingerprint != proof.replacement_fingerprint
                or not _digest(receipt.fingerprint)
                or not _digest(receipt.plan_fingerprint)
                or receipt.expires_at > started.attempt.consumed.expires_at
                or removed.observed_at > now
                or not verify_lifecycle_observation(
                    a.binding,
                    started.attempt,
                    removed,
                    basis.start.observation.reservation,
                    a.authority,
                    phase='removed',
                    now=removed.observed_at if operation == 'read-result' else now,
                    original=basis.start.observation,
                )
            ):
                return None
            observed_at = _timestamp(json.loads(result)['payload']['issued_at']) if operation == 'read-result' else now
            if observed_at > now:
                return None
            verify_combined_technical_handoff(
                result,
                binding=a.binding,
                targets=a.targets,
                root_key=Ed25519PublicKey.from_public_bytes(a.authority.result_root_key),
                receipt_wire=basis.start.authority.receipt_wire,
                not_before=basis.start.started_at,
                not_after=started.attempt.consumed.expires_at,
                now=observed_at,
            )
        request = CombinedPostStartRequest(operation, basis, started, review, sig, proof, receipt, result, removed)
        return (
            request
            if poststart_request_wire(
                operation,
                basis,
                started,
                review=review,
                reviewer_signature=sig,
                replacement_proof=proof,
                receipt=receipt,
                result_wire=result,
                removed=removed,
            )
            == raw
            else None
        )
    except Exception:
        return None


def poststart_ref(p, raw, operation):
    if operation not in POST_ACTIONS or type(raw) is not bytes or not 0 < len(raw) <= MAX_POST_REQUEST:
        raise ValueError('Exact post-start owner request required')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_poststart_owner_intent.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'connection_id': p.connection_id,
                'operation': operation,
                'request_sha256': sha256(raw).hexdigest(),
            }
        )
    ).hexdigest()


def _local_closure_ref(request):
    a = request.basis.admission
    created = request.basis.start.observation
    removed = request.removed
    attempt = request.started.attempt
    return sha256(
        canonical_statement(
            {
                'created': sha256(
                    lifecycle_statement(
                        a.binding, attempt, created, observer_ref=a.authority.evidence.observer_authority_ref
                    )
                    + created.signature
                ).hexdigest(),
                'removed': sha256(
                    lifecycle_statement(
                        a.binding, attempt, removed, observer_ref=a.authority.evidence.observer_authority_ref
                    )
                    + removed.signature
                ).hexdigest(),
            }
        )
    ).hexdigest()


def _stage_authority(request):
    a = request.basis.admission
    start = request.basis.start
    if type(request.result_wire) is not bytes:
        raise ValueError('Exact committed result required')
    witness = read_protected_combined_witnesses(
        binding=a.binding,
        result_fingerprint=sha256(request.result_wire).hexdigest(),
    )
    return stage.CombinedTechnicalStageAuthority(
        request.replacement.review.predecessor.context,
        a.binding.attempt_authority_fingerprint,
        start.authority,
        start.reviewer_signature,
        a.authority.source,
        replace(a.authority, replacement_evidence=request.replacement),
        start,
        request.receipt,
        _local_closure_ref(request),
        witness_appointment=witness.appointment if witness is not None else None,
        witness_bundle_wire=witness.bundle_wire if witness is not None else None,
    )


def _terminal_readback(request):
    """Read durable terminal job and exact signed closure/material audit only.

    Does not reopen a running worker/grant, even if called after attempt expiry.
    """
    try:
        a = request.basis.admission
        binding = a.binding
        t = request.started
        receipt = request.receipt
        session = db.session()
        job = session.execute(
            select(JobExecution)
            .where(JobExecution.public_id == binding.job_public_id)
            .with_for_update(of=JobExecution)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if (
            job is None
            or job.status != 'partially_succeeded'
            or job.result_type != stage.COMBINED_TECHNICAL_RESULT_TYPE
            or job.integration_instance_id != binding.connection_id
            or job.requested_by_user_id != binding.actor_id
            or job.integration_type != 'configuration_automation'
            or job.job_type != 'infrastructure_automation'
            or job.queue_name != 'automation'
            or job.workload_class != 'validation'
            or job.scope_type != 'ansible_source_connection'
            or job.scope_key != str(binding.connection_id)
            or job.resource_group != f'kubespray:combined-technical-preflight:{binding.connection_id}'
            or job.operation != stage.COMBINED_TECHNICAL_RESULT_OPERATION
            or job.celery_task_id != t.task_id
            or job.started_at != t.started_at
            or job.queued_at != t.attempt.consumed.consumed_at
            or job.expires_at != t.attempt.consumed.expires_at
            or job.attempt_count != 1
            or job.max_attempts != 1
            or job.completed_at is None
            or job.completed_at > datetime.now(UTC)
            or job.cancel_requested_at is not None
            or job.result_reference is not None
            or not t.started_at <= request.removed.observed_at <= job.completed_at < t.attempt.consumed.expires_at
            or job.completed_at >= request.removed.expires_at
            or job.completed_at >= receipt.expires_at
            or job.active_deduplication_key is not None
            or job.parameter_fingerprint != binding.statement()['parameter_fingerprint']
            or payload_fingerprint({k: v for k, v in job.payload_json.items() if k != '_progress'})
            != job.parameter_fingerprint
        ):
            return None
        # Recompute exact previously signed evidence at its durable completion,
        # and ensure the private marker has the exact current request identity.
        staged_authority = _stage_authority(request)
        summary = stage._summary(staged_authority, job, binding, a.targets, request.result_wire, job.completed_at)
        if (
            job.result_summary_json != summary
            or summary.get('full_preflight_verified') is not False
            or summary.get('remote_cessation_verified') is not False
        ):
            return None
        expected_markers = (
            (
                _marker_rows(binding),
                ADMISSION_ACTION,
                admission_record(binding, t.attempt.consumed, a.authority),
                t.attempt.consumption_fingerprint,
            ),
            (
                _start_rows(binding),
                _START_ACTION,
                _start_record(binding, t.attempt, a.authority, request.basis.start, job.completed_at),
                t.start_fingerprint,
            ),
            (
                replacement._rows(binding),
                replacement._ACTION,
                replacement._record(binding, request.replacement),
                request.replacement.marker_fingerprint,
            ),
        )
        for markers, action, record, marker_ref in expected_markers:
            if (
                len(markers) != 1
                or markers[0].actor_user_id != binding.actor_id
                or markers[0].action != action
                or payload_fingerprint(record) != marker_ref
                or markers[0].metadata_json != {**record, 'record_fingerprint': marker_ref}
            ):
                return None
        if type(request.basis.start) is ConfirmedFreshWorkerStart and not historical_confirmation_marker_matches(
            request.basis.start, job.completed_at
        ):
            return None
        rows = material._rows(binding)
        if len(rows) != 1 or rows[0].actor_user_id != binding.actor_id or rows[0].action != material._ACTION:
            return None
        mr = rows[0].metadata_json
        marker = {k: v for k, v in mr.items() if k != 'record_fingerprint'}
        if (
            payload_fingerprint(marker) != receipt.fingerprint
            or mr.get('record_fingerprint') != receipt.fingerprint
            or mr.get('plan_fingerprint') != receipt.plan_fingerprint
            or mr.get('start_fingerprint') != receipt.start_fingerprint
            or mr.get('replacement_fingerprint') != receipt.replacement_fingerprint
            or mr.get('job_public_id') != receipt.job_public_id
            or mr.get('expires_at') != receipt.expires_at.isoformat()
            or any(mr.get(k) is not False for k in FLAGS)
        ):
            return None
        ref = summary.get('result_fingerprint')
        rows = list(
            session.execute(
                select(Notification)
                .where(
                    Notification.event_type == stage.COMBINED_TECHNICAL_RESULT_EVENT,
                    Notification.user_id == binding.actor_id,
                    Notification.metadata_json['job_execution_id'].as_integer() == job.id,
                )
                .limit(2)
                .with_for_update(of=Notification)
            ).scalars()
        )
        if len(rows) != 1:
            return None
        data = rows[0].metadata_json
        required = {
            'actor_user_id': binding.actor_id,
            'integration_instance_id': binding.connection_id,
            'job_execution_id': job.id,
            'result_fingerprint': ref,
            'start_fingerprint': t.start_fingerprint,
            'material_fingerprint': receipt.fingerprint,
            'replacement_fingerprint': request.replacement.replacement_fingerprint,
            'local_worker_removal_ref': _local_closure_ref(request),
            'execution_authorized': False,
            'full_preflight_verified': False,
        }
        if data.get('independent_witness_readback_ref') != stage.witness_readback_ref(staged_authority):
            return None
        if not _digest(ref) or any(data.get(k) != v for k, v in required.items()):
            return None
        return CombinedTerminalReadback(binding.job_public_id, ref)
    except Exception:
        return None


def run_combined_poststart_owner(p, verified_native, raw, reviewer, *, nonce, read_pins):
    refused = VerifiedOwnerOutcome('refused')
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return refused
    try:
        req = decode_poststart_request(raw, p, read_pins=read_pins, now=datetime.now(UTC), require_fresh=True)
        native = read_pins()
        if req is None or native is None:
            return refused
        a = req.basis.admission
        start = req.basis.start
        operation = req.operation
        proof = req.replacement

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
                    operation=POST_ACTIONS[operation],
                    content_ref=poststart_ref(p, raw, operation),
                    nonce=nonce,
                    now=datetime.now(UTC),
                )
            )

        def source_current():
            return review_combined_technical_source_candidate(SOURCE_PATH) == a.authority.source

        def authority():
            if not authorized() or decode_poststart_request(raw, p, read_pins=read_pins, now=datetime.now(UTC)) != req:
                return None
            return replace(a.authority, replacement_evidence=proof) if proof is not None else a.authority

        args = dict(binding=a.binding, targets=a.targets, read_current=authority, start=start)

        def confirmed_read():
            current = current_combined_worker(**args, now=datetime.now(UTC))
            return current if current == req.started else None

        def review():
            current = current_combined_worker(**args, now=datetime.now(UTC))
            if current != req.started:
                return None
            return replacement.review_combined_credential_replacement(
                binding=a.binding, targets=a.targets, authority=a.authority, started=current, now=datetime.now(UTC)
            )

        def replace_stage():
            nonlocal proof
            value = replacement.stage_combined_credential_replacement(
                **args, review=req.review, reviewer_signature=req.reviewer_signature, now=datetime.now(UTC)
            )
            proof = value
            return value

        def replacement_read():
            if proof is None or current_combined_worker(**args, now=datetime.now(UTC)) != req.started:
                return None
            return (
                proof
                if replacement.current_combined_replacement(
                    binding=a.binding, targets=a.targets, authority=a.authority, proof=proof, now=datetime.now(UTC)
                )
                is not None
                else None
            )

        def material_read():
            value = material.current_combined_material_use(**args, now=datetime.now(UTC))
            return CombinedMaterialOwnerReadback(*value) if value is not None else None

        def material_stage():
            receipt = material.stage_combined_material_use(**args, now=datetime.now(UTC))
            value = material_read()
            return value if receipt is not None and value is not None and value.receipt == receipt else None

        def result_read():
            return _terminal_readback(req)

        def result_stage():
            current = material_read()
            if current is None or current.receipt != req.receipt:
                return None
            job_id = session.execute(
                select(JobExecution.id).where(JobExecution.public_id == a.binding.job_public_id)
            ).scalar_one_or_none()
            if job_id is None:
                return None

            def read_stage_authority():
                return _stage_authority(req) if authority() is not None else None

            ref = stage.stage_closed_combined_technical_result(
                job_id=job_id,
                task_id=req.started.task_id,
                binding=a.binding,
                targets=a.targets,
                wire=req.result_wire,
                created=start.observation,
                removed=req.removed,
                expected_worker_image_digest=start.observation.worker_image_digest,
                read_current_authority=read_stage_authority,
            )
            return CombinedTerminalReadback(a.binding.job_public_id, ref)

        read, write, fingerprint = {
            'read-confirmed-start': (confirmed_read, None, lambda value: value.start_fingerprint),
            'review-replacement': (review, None, lambda value: value.fingerprint),
            'replace': (replacement_read, replace_stage, lambda value: value.marker_fingerprint),
            'read-replacement': (replacement_read, None, lambda value: value.marker_fingerprint),
            'material': (material_read, material_stage, lambda value: value.receipt.fingerprint),
            'read-material': (material_read, None, lambda value: value.receipt.fingerprint),
            'result': (result_read, result_stage, lambda value: value.result_fingerprint),
            'read-result': (result_read, None, lambda value: value.result_fingerprint),
        }[operation]
        return run_verified_owner_transaction(
            session=session,
            begin=begin_security_review_transaction,
            authorize=authorized,
            source_current=source_current,
            read=read,
            stage=write,
            fingerprint=fingerprint,
            before_commit=lambda value: datetime.now(UTC) < req.started.attempt.consumed.expires_at,
        )
    except Exception:
        return refused


def poststart_value_wire(operation, value):
    if operation == 'read-confirmed-start':
        payload = started_wire(value).hex()
    elif operation == 'review-replacement':
        payload = _data(value)
    elif operation in ('replace', 'read-replacement'):
        payload = _proof_data(value)
    elif operation in ('material', 'read-material'):
        payload = {'plan': material.combined_material_plan_wire(value.plan).hex(), 'receipt': _data(value.receipt)}
    else:
        payload = _data(value)
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_poststart_owner_value.v1',
            'operation': operation,
            'value': payload,
            **FLAGS,
        }
    )


def decode_poststart_value(raw, request, *, now):
    try:
        row = _obj(
            raw,
            {'operation', 'value', *FLAGS},
            limit=65000,
            schema='kaori.automation.combined_poststart_owner_value.v1',
        )
        op = request.operation
        if row['operation'] != op or any(row[k] is not False for k in FLAGS):
            return None
        a = request.basis.admission
        v = row['value']
        if op == 'read-confirmed-start':
            value = decode_started_wire(_bytes(v), request.basis, now=now)
            if value is None or value != request.started:
                return None
        elif op == 'review-replacement':
            value = _replacement_review(v)
            replacement.combined_replacement_statement(a.binding, value, request.started)
            if now >= value.expires_at:
                return None
        elif op in ('replace', 'read-replacement'):
            value = _replacement(v, request.started)
            if (
                value.marker_fingerprint != payload_fingerprint(replacement._record(a.binding, value))
                or not _digest(value.replacement_fingerprint)
                or now >= value.review.expires_at
                or (
                    op == 'replace'
                    and (value.review != request.review or value.reviewer_signature != request.reviewer_signature)
                )
                or (op == 'read-replacement' and value != request.replacement)
            ):
                return None
            Ed25519PublicKey.from_public_bytes(a.authority.reviewer_key).verify(
                value.reviewer_signature,
                replacement.combined_replacement_statement(a.binding, value.review, request.started),
            )
        elif op in ('material', 'read-material'):
            if set(v) != {'plan', 'receipt'}:
                return None
            # Rebuild exact native plan from protected public issuer evidence;
            # the worker cannot be handed key material through this wire.
            wire = canonical_statement(
                {
                    'schema': 'kaori.automation.combined_worker_material.v1',
                    'replacement': _proof_data(request.replacement),
                    'plan': v['plan'],
                    'receipt': v['receipt'],
                }
            )
            intake = CombinedWorkerIntake(
                a.binding, a.targets, request.started.attempt, request.started.task_id, request.started.started_at
            )
            actual = decode_combined_material(wire, intake, request.started, a.authority, now=now)
            if actual is None or actual[0] != request.replacement:
                return None
            value = CombinedMaterialOwnerReadback(actual[1], actual[2])
        else:
            value = CombinedTerminalReadback(**_fields(v, CombinedTerminalReadback))
            if (
                value.job_public_id != a.binding.job_public_id
                or value.state != 'partially_succeeded'
                or value.result_type != stage.COMBINED_TECHNICAL_RESULT_TYPE
                or value.execution_authorized is not False
                or value.full_preflight_verified is not False
                or value.result_fingerprint != sha256(request.result_wire).hexdigest()
            ):
                return None
        return value if poststart_value_wire(op, value) == raw else None
    except Exception:
        return None
