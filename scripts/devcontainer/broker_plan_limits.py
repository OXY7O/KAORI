"""Bounded private broker-plan transport budgets; never alter evidence freshness."""

PLAN_PROOF_TIMEOUT = 40
PLAN_READ_TIMEOUT = 40
# The consumer must permit both bounded subprocesses and sequential guarded
# Debug binding checks. Signed proof and current plan expiry still fail closed.
PLAN_SOCKET_TIMEOUT = 150
