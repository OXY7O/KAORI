"""Shared exact verified owner transaction: no dispatch or retry on uncertainty."""

from __future__ import annotations

from dataclasses import dataclass

from app.infrastructure_automation.remote_runtime_measurement import _digest


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedOwnerOutcome[T]:
    status: str
    fingerprint: str | None = None
    value: T | None = None


def run_verified_owner_transaction[T](
    *, session, begin, authorize, source_current, read, stage, fingerprint, before_commit
):
    """Read twice or stage once, verify, commit, and independently read again.

    Callbacks are fixed private deployment-owned operations, not request input.
    Once commit is attempted any unverified state is never a retryable refusal.
    """
    refused = VerifiedOwnerOutcome('refused')
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return refused
    attempted = committed = False
    ref = None

    def perform():
        nonlocal attempted, committed, ref
        if not authorize() or not source_current():
            return refused
        begin()
        if stage is None:
            first = read()
            if first is None or not authorize() or not source_current():
                return refused
            final = read()
            if final != first or not authorize() or not _digest(fingerprint(first)):
                return refused
            return VerifiedOwnerOutcome('current', fingerprint(first), first)
        value = stage()
        if value is None:
            return refused
        ref = fingerprint(value)
        if not _digest(ref) or read() != value or not authorize() or not source_current() or not before_commit(value):
            return refused
        attempted = True
        session.commit()
        committed = True
        begin()
        observed = read()
        if observed != value or not authorize() or not source_current():
            return VerifiedOwnerOutcome('committed-unverified', ref)
        return VerifiedOwnerOutcome('committed', ref, observed)

    try:
        result = perform()
    except Exception:
        result = (
            VerifiedOwnerOutcome('committed-unverified' if committed else 'commit-unknown', ref)
            if attempted
            else refused
        )
    try:
        session.rollback()
    except Exception:
        # A database isolation/readback failure after commit must not be
        # converted to a refusal by the caller's cleanup exception.
        return (
            VerifiedOwnerOutcome('committed-unverified' if committed else 'commit-unknown', ref)
            if attempted
            else refused
        )
    return result
