"""Source-only fresh start owner transaction adapter.

The authenticated deployment owner must bind the callbacks to the actual
appointment, exact independent reviewer authorization and immutable source.
No command, wire dispatcher or launcher registers these functions yet.
"""

from app.bootstrap.combined_technical_owner_transaction import VerifiedOwnerOutcome, run_verified_owner_transaction
from app.extensions.db import db
from app.infrastructure_automation.remote_combined_technical_start_admission import (
    CombinedFreshWorkerStart,
    FreshStartReservation,
    _current_context,
    _read_reservation,
    current_fresh_worker,
    stage_fresh_start_reservation,
    stage_fresh_worker_start,
)


def run_fresh_reservation_owner(
    *, binding, targets, read_current, context, nonce, clock, begin, authorize, source_current
):
    args = dict(binding=binding, targets=targets, read_current=read_current, context=context)

    def read():
        now = clock()
        if _current_context(binding, targets, read_current, now, context) is None:
            return None
        observed = _read_reservation(context, now)
        return observed if observed is not None and observed.nonce == nonce and clock() < observed.expires_at else None

    return run_verified_owner_transaction(
        session=db.session(),
        begin=begin,
        authorize=authorize,
        source_current=source_current,
        read=read,
        stage=lambda: stage_fresh_start_reservation(**args, nonce=nonce, clock=clock),
        fingerprint=lambda value: value.fingerprint,
        before_commit=lambda value: clock() < value.expires_at,
    )


def run_fresh_start_owner(
    *, binding, targets, read_current, start, reservation, clock, begin, authorize, source_current
):
    if type(start) is not CombinedFreshWorkerStart or type(reservation) is not FreshStartReservation:
        return VerifiedOwnerOutcome('refused')
    args = dict(
        binding=binding, targets=targets, read_current=read_current, start=start, expected_reservation=reservation
    )
    try:
        deadline = min(start.proof.challenge.expires_at, reservation.expires_at)
        if clock() >= deadline:
            return VerifiedOwnerOutcome('refused')
    except Exception:
        return VerifiedOwnerOutcome('refused')

    def read():
        # This is the INITIAL commit confirmation, not historical audit
        # inspection. If commit/readback takes too long, the shared wrapper
        # returns committed-unverified, never a new eligible start.
        now = clock()
        if now >= deadline:
            return None
        result = current_fresh_worker(**args, now=now)
        return result if clock() < deadline else None

    return run_verified_owner_transaction(
        session=db.session(),
        begin=begin,
        authorize=authorize,
        source_current=source_current,
        read=read,
        stage=lambda: stage_fresh_worker_start(**args, clock=clock),
        fingerprint=lambda value: value.start_fingerprint,
        before_commit=lambda value: clock() < min(deadline, value.attempt.consumed.expires_at),
    )


def run_confirmed_fresh_owner(*, binding, targets, read_current, confirmed, clock, begin, authorize, source_current):
    from app.infrastructure_automation.remote_combined_technical_confirmed_start import (
        ConfirmedFreshWorkerStart,
        current_confirmed_fresh_worker,
        stage_confirmed_fresh_start,
    )

    if type(confirmed) is not ConfirmedFreshWorkerStart:
        return VerifiedOwnerOutcome('refused')
    args = dict(binding=binding, targets=targets, read_current=read_current)

    def read():
        now = clock()
        if now >= confirmed.reservation.expires_at:
            return None
        value = current_confirmed_fresh_worker(**args, start=confirmed, now=now)
        return value if clock() < confirmed.reservation.expires_at else None

    return run_verified_owner_transaction(
        session=db.session(),
        begin=begin,
        authorize=authorize,
        source_current=source_current,
        read=read,
        stage=lambda: stage_confirmed_fresh_start(**args, confirmed=confirmed, clock=clock),
        fingerprint=lambda value: value.start_fingerprint,
        before_commit=lambda value: clock() < min(confirmed.reservation.expires_at, value.attempt.consumed.expires_at),
    )
