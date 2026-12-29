"""Canonical start readback gated by a durable worker-signed acceptance.

Fresh proof and confirmation are historical signed evidence after their
five-second window. Current material eligibility still requires the exact
locked consumed attempt and current source/credential context in the owner.
No material route or fresh authority is registered by this module.
"""

from dataclasses import dataclass, replace
from hashlib import sha256

from sqlalchemy import select

from app.extensions.db import db
from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
    FreshWorkerAcceptance,
    FreshWorkerConfirmation,
    fresh_worker_acceptance_wire,
    fresh_worker_confirmation_wire,
    verify_historical_worker_acceptance,
)
from app.infrastructure_automation.remote_combined_technical_start_admission import (
    CombinedFreshWorkerStart,
    FreshStartReservation,
    _fresh_start_record,
    _read_reservation,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.models.audit import AuditEvent
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_TARGET = 'automation_combined_fresh_worker_confirmed'
_ACTION = 'automation.combined.fresh_worker_confirmed'


@dataclass(frozen=True, slots=True, repr=False)
class ConfirmedFreshWorkerStart:
    start: CombinedFreshWorkerStart
    reservation: FreshStartReservation
    confirmation: FreshWorkerConfirmation
    acceptance: FreshWorkerAcceptance

    @property
    def context(self):
        return self.start.context

    @property
    def authority(self):
        return self.start.authority

    @property
    def started_at(self):
        return self.start.started_at

    @property
    def observation(self):
        return self.context.observation

    @property
    def offer(self):
        return self.context.offer

    @property
    def reviewer_signature(self):
        return self.confirmation.reviewer_signature


def _rows(binding):
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == binding.job_public_id)
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def confirmed_start_record(confirmed, now):
    """Reconstruct exact historical start audit, after authenticating acceptance."""
    if type(confirmed) is not ConfirmedFreshWorkerStart or not verify_historical_worker_acceptance(
        confirmed.acceptance,
        start=confirmed.start,
        reservation=confirmed.reservation,
        confirmation=confirmed.confirmation,
        now=now,
    ):
        raise ValueError('Confirmed fresh start refused')
    value = confirmed.confirmation.started
    record = _fresh_start_record(confirmed.start, confirmed.reservation, value.verified_at)
    if payload_fingerprint(record) != value.start_fingerprint or value.attempt != confirmed.context.attempt:
        raise ValueError('Confirmed fresh start refused')
    return record


def _marker(confirmed, recorded_at):
    start = confirmed_start_record(confirmed, recorded_at)
    c = confirmed.context
    if not confirmed.acceptance.accepted_at <= recorded_at < confirmed.reservation.expires_at:
        raise ValueError('Fresh worker confirmation marker refused')
    return {
        'schema_version': 1,
        'status': 'worker_confirmation_recorded',
        'job_public_id': c.binding.job_public_id,
        'consumption_fingerprint': c.attempt.consumption_fingerprint,
        'parameter_fingerprint': c.binding.statement()['parameter_fingerprint'],
        'task_id': c.reservation.task_id,
        'launch_nonce': c.reservation.nonce,
        'start_fingerprint': payload_fingerprint(start),
        'reservation_fingerprint': confirmed.reservation.fingerprint,
        'confirmation_fingerprint': sha256(fresh_worker_confirmation_wire(confirmed.confirmation)).hexdigest(),
        'acceptance_fingerprint': sha256(fresh_worker_acceptance_wire(confirmed.acceptance)).hexdigest(),
        'accepted_at': confirmed.acceptance.accepted_at.isoformat(),
        'recorded_at': recorded_at.isoformat(),
        'expires_at': c.attempt.consumed.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _current_start(binding, targets, read_current, confirmed, now, *, allow_replacement):
    if type(confirmed) is not ConfirmedFreshWorkerStart or confirmed.context.binding != binding:
        return None
    current = ctl._read_attempt(binding=binding, targets=targets, read_current=read_current, now=now, start=confirmed)
    if current is None:
        return None
    attempt, _, authority = current
    if (
        attempt != confirmed.context.attempt
        or (not allow_replacement and authority.replacement_evidence is not None)
        or replace(authority, replacement_evidence=None) != confirmed.context.authority
        or _read_reservation(confirmed.context, now) != confirmed.reservation
    ):
        return None
    rows = ctl._start_rows(binding)
    if len(rows) != 1:
        return None
    event = rows[0]
    record = confirmed_start_record(confirmed, now)
    ref = payload_fingerprint(record)
    if (
        event.actor_user_id != binding.actor_id
        or event.action != ctl._START_ACTION
        or event.metadata_json != {**record, 'record_fingerprint': ref}
    ):
        return None
    return ctl.CombinedStartedAttempt(attempt, confirmed.context.reservation.task_id, confirmed.started_at, ref)


def current_confirmed_fresh_worker(*, binding, targets, read_current, start, now):
    try:
        value = _current_start(binding, targets, read_current, start, now, allow_replacement=True)
        rows = _rows(binding)
        if value is None or len(rows) != 1:
            return None
        event = rows[0]
        if event.actor_user_id != binding.actor_id or event.action != _ACTION or type(event.metadata_json) is not dict:
            return None
        stamp = _timestamp(event.metadata_json['recorded_at'])
        if stamp > now:
            return None
        marker = _marker(start, stamp)
        return value if event.metadata_json == {**marker, 'record_fingerprint': payload_fingerprint(marker)} else None
    except Exception:
        return None


def stage_confirmed_fresh_start(*, binding, targets, read_current, confirmed, clock):
    """Record one exact signed worker acceptance under the existing locked attempt."""
    try:
        now = clock()
        value = _current_start(binding, targets, read_current, confirmed, now, allow_replacement=False)
        if value is None or _rows(binding):
            return None
        marker = _marker(confirmed, now)
        session = db.session()
        with session.begin_nested():
            session.add(
                AuditEvent(
                    actor_user_id=binding.actor_id,
                    target_type=_TARGET,
                    target_id=binding.job_public_id,
                    action=_ACTION,
                    summary='Worker accepted exact committed fresh start; no material dispatch.',
                    metadata_json={**marker, 'record_fingerprint': payload_fingerprint(marker)},
                )
            )
            session.flush()
            if (
                current_confirmed_fresh_worker(
                    binding=binding, targets=targets, read_current=read_current, start=confirmed, now=clock()
                )
                != value
                or clock() >= confirmed.reservation.expires_at
            ):
                raise ValueError('Fresh worker confirmation marker refused')
        return value
    except Exception:
        return None


def historical_confirmation_marker_matches(start, now):
    """Terminal reconciliation verifies the exact stored marker, not running authority."""
    try:
        rows = _rows(start.context.binding)
        if len(rows) != 1:
            return False
        event = rows[0]
        if (
            event.actor_user_id != start.context.binding.actor_id
            or event.action != _ACTION
            or type(event.metadata_json) is not dict
        ):
            return False
        stamp = _timestamp(event.metadata_json['recorded_at'])
        if stamp > now:
            return False
        marker = _marker(start, stamp)
        return event.metadata_json == {**marker, 'record_fingerprint': payload_fingerprint(marker)}
    except Exception:
        return False
