"""Local-only transaction boundary for candidate automation security writers.

No public route or default enablement. Official admission and independent
Access review remain separate; do not reuse this gate for worker execution.
"""

from __future__ import annotations

from sqlalchemy import text

from app.extensions.db import db
from app.security.local_automation_review import local_security_review_enabled as local_security_review_enabled


class AutomationSecurityReviewDenied(ValueError):
    """Candidate local security write is not available."""


def begin_security_review_transaction() -> None:
    session = db.session()
    if (
        not local_security_review_enabled()
        or session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or db.engine.dialect.name != 'postgresql'
    ):
        raise AutomationSecurityReviewDenied('Local automation security review is unavailable.')
    if session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed':
        raise AutomationSecurityReviewDenied('Local automation security review is unavailable.')
    session.execute(text("SET LOCAL lock_timeout = '5s'"))
    session.execute(text("SET LOCAL statement_timeout = '10s'"))
    # Serialize the rare local grant/trust activation writers. Existing
    # revocation writers coordinate through policy/assignment row locks.
    session.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': 0x4B414F5249415554})


def rollback_security_review_transaction() -> None:
    """Release review locks before governed writers or discard a failed review action."""
    db.session.rollback()
