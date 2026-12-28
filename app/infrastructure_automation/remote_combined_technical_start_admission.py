"""Canonical queued-job nonce reservation and atomic fresh start audit.

These source-only owner transaction primitives reuse the existing locked
consumed attempt and one-start audit. They never dispatch a worker or enable
material. A protected owner adapter must recheck the fresh deadline immediately
before the outer transaction commit and reconcile uncertain commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select

from app.extensions.db import db
from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation.remote_combined_technical_session import CombinedWorkerAuthority
from app.infrastructure_automation.remote_combined_technical_start_proof import (
    CombinedFreshStartContext,
    CombinedFreshStartProof,
    _context,
    fresh_start_response_statement,
    verify_fresh_start_proof,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint


@dataclass(frozen=True, slots=True, repr=False)
class FreshStartReservation:
    nonce: str
    fingerprint: str
    reserved_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class FreshStartedAttempt:
    attempt: ctl.CombinedStagedAttempt
    task_id: str
    started_at: datetime
    start_fingerprint: str
    verified_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class CombinedFreshWorkerStart:
    context: CombinedFreshStartContext
    proof: CombinedFreshStartProof

    @property
    def authority(self):
        c = self.context
        a = c.authority
        return CombinedWorkerAuthority(
            c.binding.statement()['parameter_fingerprint'],
            c.reservation.task_id,
            a.result_root_key,
            c.receipt_wire,
            a.reviewer_key,
            a.reviewer_authority_ref,
        )

    @property
    def started_at(self):
        # Existing job timestamp remains the bounded offer origin; the new
        # authenticated start time is a separate immutable audit fact.
        return self.context.offer_issued_at


def _deny():
    return ValueError('Combined fresh start owner refused; preserve attempt')


def _utc(value):
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def _reservation_record(context, nonce, reserved_at):
    if not _digest(nonce) or not _utc(reserved_at):
        raise _deny()
    expires = min(context.observation.expires_at, context.attempt.consumed.expires_at)
    if reserved_at >= expires:
        raise _deny()
    return {
        'schema_version': 1,
        'status': 'fresh_start_reserved',
        'context_fingerprint': payload_fingerprint(_context(context, reserved_at)),
        'job_public_id': context.binding.job_public_id,
        'consumption_fingerprint': context.attempt.consumption_fingerprint,
        'task_id': context.reservation.task_id,
        'launch_nonce': context.reservation.nonce,
        'challenge_nonce': nonce,
        'reserved_at': reserved_at.isoformat(),
        'expires_at': expires.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _read_reservation(context, now):
    rows = ctl._fresh_start_reservation_rows(context.binding)
    if len(rows) != 1:
        return None
    row = rows[0]
    raw = row.metadata_json
    if (
        row.actor_user_id != context.binding.actor_id
        or row.action != ctl._FRESH_RESERVATION_ACTION
        or type(raw) is not dict
    ):
        return None
    reserved = _timestamp(raw['reserved_at'])
    record = _reservation_record(context, raw['challenge_nonce'], reserved)
    fingerprint = payload_fingerprint(record)
    if reserved > now or raw != {**record, 'record_fingerprint': fingerprint}:
        return None
    return FreshStartReservation(raw['challenge_nonce'], fingerprint, reserved, _timestamp(record['expires_at']))


def _current_context(binding, targets, read_current, now, context, *, start=None):
    if type(context) is not CombinedFreshStartContext or context.binding != binding:
        return None
    current = ctl._read_attempt(binding=binding, targets=targets, read_current=read_current, now=now, start=start)
    if current is None:
        return None
    attempt, job, authority = current
    if attempt != context.attempt or authority != context.authority or authority.replacement_evidence is not None:
        return None
    return current


def stage_fresh_start_reservation(*, binding, targets, read_current, context, nonce, clock):
    """Reserve one nonce for this locked attempt, before issuing the 5s challenge."""
    try:
        now = clock()
        if _current_context(binding, targets, read_current, now, context) is None:
            return None
        if ctl._start_rows(binding) or ctl._fresh_start_reservation_rows(binding):
            return None
        record = _reservation_record(context, nonce, now)
        fingerprint = payload_fingerprint(record)
        expected = FreshStartReservation(nonce, fingerprint, now, _timestamp(record['expires_at']))
        session = db.session()
        with session.begin_nested():
            session.add(
                AuditEvent(
                    actor_user_id=binding.actor_id,
                    target_type=ctl._FRESH_RESERVATION_TARGET,
                    target_id=binding.job_public_id,
                    action=ctl._FRESH_RESERVATION_ACTION,
                    summary='Fresh start challenge nonce reserved; no worker start or material authority.',
                    metadata_json={**record, 'record_fingerprint': fingerprint},
                )
            )
            session.flush()
            if (
                read_current() != context.authority
                or clock() >= expected.expires_at
                or _read_reservation(context, clock()) != expected
            ):
                raise _deny()
        return expected
    except Exception:
        return None


def _fresh_start_record(start, reservation, verified_at):
    c, proof = start.context, start.proof
    if (
        type(reservation) is not FreshStartReservation
        or type(proof) is not CombinedFreshStartProof
        or reservation.nonce != proof.challenge.nonce
        or not reservation.reserved_at <= proof.challenge.issued_at <= verified_at < proof.challenge.expires_at
        or proof.challenge.expires_at > reservation.expires_at
    ):
        raise _deny()
    statement = fresh_start_response_statement(c, proof.challenge, now=verified_at)
    Ed25519PublicKey.from_public_bytes(c.offer.public_key).verify(proof.signature, statement)
    return {
        'schema_version': 2,
        'operation': ctl.COMBINED_TECHNICAL_RESULT_OPERATION,
        'status': 'combined_worker_started',
        'job_public_id': c.binding.job_public_id,
        'actor_id': c.binding.actor_id,
        'parameter_fingerprint': c.binding.statement()['parameter_fingerprint'],
        'consumption_fingerprint': c.attempt.consumption_fingerprint,
        'task_id': c.reservation.task_id,
        'launch_nonce': c.reservation.nonce,
        'container_id': c.observation.container_id,
        'worker_image_digest': c.observation.worker_image_digest,
        'native_capture_ref': c.observation.native_capture_ref,
        'result_key_receipt_fingerprint': sha256(c.receipt_wire).hexdigest(),
        'worker_key_fingerprint': sha256(c.offer.public_key).hexdigest(),
        'offer_signature_fingerprint': sha256(c.offer.signature).hexdigest(),
        'fresh_reservation_fingerprint': reservation.fingerprint,
        'fresh_challenge_nonce': reservation.nonce,
        'fresh_challenge_issued_at': proof.challenge.issued_at.isoformat(),
        'fresh_challenge_expires_at': proof.challenge.expires_at.isoformat(),
        'fresh_verified_at': verified_at.isoformat(),
        'fresh_proof_fingerprint': sha256(statement + proof.signature).hexdigest(),
        'started_at': c.offer_issued_at.isoformat(),
        'expires_at': c.attempt.consumed.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def current_fresh_worker(*, binding, targets, read_current, start, expected_reservation, now):
    """Recheck actual current owner and historical committed proof, never extend freshness."""
    try:
        if type(start) is not CombinedFreshWorkerStart:
            return None
        c = start.context
        current = _current_context(binding, targets, read_current, now, c, start=start)
        if current is None or _read_reservation(c, now) != expected_reservation:
            return None
        rows = ctl._start_rows(binding)
        if len(rows) != 1:
            return None
        row = rows[0]
        if (
            row.actor_user_id != binding.actor_id
            or row.action != ctl._START_ACTION
            or type(row.metadata_json) is not dict
        ):
            return None
        verified_at = _timestamp(row.metadata_json['fresh_verified_at'])
        if verified_at > now:
            return None
        record = _fresh_start_record(start, expected_reservation, verified_at)
        fingerprint = payload_fingerprint(record)
        if row.metadata_json != {**record, 'record_fingerprint': fingerprint}:
            return None
        return FreshStartedAttempt(c.attempt, c.reservation.task_id, c.offer_issued_at, fingerprint, verified_at)
    except Exception:
        return None


def stage_fresh_worker_start(*, binding, targets, read_current, start, expected_reservation, clock):
    """Consume reserved nonce atomically with the original queued job's one start."""
    try:
        if type(start) is not CombinedFreshWorkerStart or type(expected_reservation) is not FreshStartReservation:
            return None
        now = clock()
        c, proof = start.context, start.proof
        current = _current_context(binding, targets, read_current, now, c)
        if current is None or _read_reservation(c, now) != expected_reservation or ctl._start_rows(binding):
            return None
        attempt, job, authority = current
        if (
            proof.challenge.nonce != expected_reservation.nonce
            or proof.challenge.issued_at < expected_reservation.reserved_at
            or not verify_fresh_start_proof(
                c,
                proof,
                expected_nonce=expected_reservation.nonce,
                clock=clock,
                read_current=lambda: attempt if read_current() == authority else None,
            )
        ):
            return None
        verified_at = clock()
        record = _fresh_start_record(start, expected_reservation, verified_at)
        session = db.session()
        if (
            session.execute(
                select(JobExecution.id).where(JobExecution.celery_task_id == c.reservation.task_id).limit(1)
            ).first()
            is not None
        ):
            return None
        fingerprint = payload_fingerprint(record)
        expected = FreshStartedAttempt(attempt, c.reservation.task_id, c.offer_issued_at, fingerprint, verified_at)
        with session.begin_nested():
            job.status = 'running'
            job.attempt_count = 1
            job.celery_task_id = c.reservation.task_id
            job.started_at = c.offer_issued_at
            job.heartbeat_at = verified_at
            job.progress_message = 'Combined fresh worker start confirmed; awaiting independent material authorization'
            session.add(
                AuditEvent(
                    actor_user_id=binding.actor_id,
                    target_type=ctl._START_TARGET,
                    target_id=binding.job_public_id,
                    action=ctl._START_ACTION,
                    summary='Fresh one-use worker proof committed; material remains unadmitted.',
                    metadata_json={**record, 'record_fingerprint': fingerprint},
                )
            )
            session.flush()
            if (
                current_fresh_worker(
                    binding=binding,
                    targets=targets,
                    read_current=read_current,
                    start=start,
                    expected_reservation=expected_reservation,
                    now=clock(),
                )
                != expected
                or clock() >= proof.challenge.expires_at
            ):
                raise _deny()
        return expected
    except Exception:
        return None
