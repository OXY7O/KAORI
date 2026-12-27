"""Bounded private broker-plan transport budgets; never alter evidence freshness."""

from datetime import datetime, timedelta

PLAN_PROOF_TIMEOUT = 40
PLAN_READ_TIMEOUT = 40
# The consumer must permit both bounded subprocesses and sequential guarded
# Debug binding checks. Signed proof and current plan expiry still fail closed.
PLAN_SOCKET_TIMEOUT = 150


# Reserve time for the private operator plus every mandatory native readback.
# This never changes signed proof, acknowledgement or evidence deadlines.
INITIAL_BROKER_MIN_SECONDS = 720
PRE_QUORUM_BROKER_MIN_SECONDS = 480


def has_broker_budget(expires_at: datetime, *, now: datetime, stage: str) -> bool:
    minimum = {'initial': INITIAL_BROKER_MIN_SECONDS, 'pre-quorum': PRE_QUORUM_BROKER_MIN_SECONDS}.get(stage)
    return (
        minimum is not None
        and isinstance(expires_at, datetime)
        and isinstance(now, datetime)
        and expires_at.utcoffset() is not None
        and now.utcoffset() is not None
        and expires_at - now >= timedelta(seconds=minimum)
    )
