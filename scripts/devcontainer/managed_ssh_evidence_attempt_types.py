"""Immutable attempt identity shared with the standard-library host ledger."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedManagedAttempt:
    evidence_ref: str
    install_ref: str
    plan_ref: str
    cohort_ref: str
    issuer_ref: str
    nonce: str
    issued_at: datetime
    expires_at: datetime
