"""Exact redacted envelope for the non-authorizing stage-only Run (#5481)."""

from __future__ import annotations

import re
from uuid import UUID

_HEX = re.compile(r'[a-f0-9]{64}')


def _uuid(value: object) -> bool:
    if type(value) is not str or len(value) != 36:
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def matches_review_run_envelope(
    payload: object, *, reservation_id: str, plan_job_public_id: str, plan_fingerprint: str
) -> bool:
    """Recognize exactly the stage-only correlation schema, never a Run permit."""
    if (
        not _uuid(reservation_id)
        or not _uuid(plan_job_public_id)
        or type(plan_fingerprint) is not str
        or _HEX.fullmatch(plan_fingerprint) is None
        or type(payload) is not dict
    ):
        return False
    expected = {
        'reservation_id': reservation_id,
        'plan_job_public_id': plan_job_public_id,
        'plan_fingerprint': plan_fingerprint,
    }
    return set(payload) == set(expected) and all(
        type(payload[key]) is str and payload[key] == value for key, value in expected.items()
    )
