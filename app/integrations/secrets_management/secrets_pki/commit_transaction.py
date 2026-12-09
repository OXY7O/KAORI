"""Rollback-only transaction boundary for Secrets and PKI evidence persistence."""

from collections.abc import Iterator
from contextlib import contextmanager

from app.extensions.db import db


@contextmanager
def rollback_incomplete_evidence_commit() -> Iterator[None]:
    """Release a failed or cancelled transaction without retrying or reclassifying evidence."""
    completed = False
    try:
        yield
        completed = True
    finally:
        if not completed:
            db.session.rollback()
