"""Metadata-only runtime lifetime readiness; not an activation permit (#5690)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import ExpiryState, expiry_state
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import ConsumerExpiry


@dataclass(frozen=True, slots=True)
class LifetimeReadiness:
    state: ExpiryState
    consumers: tuple[tuple[str, ExpiryState], ...]


def lifetime_readiness(
    rows: Sequence[ConsumerExpiry],
    *,
    cluster_id: str,
    expected: Mapping[str, tuple[str, str]],
    now: datetime,
) -> LifetimeReadiness:
    """Require the complete independently admitted active consumer roster.

    expected maps consumer to exact scope and non-secret current generation
    reference. The caller owns evidence provenance and deployment admission.
    Local/inactive readers are excluded only by that independently qualified
    inventory; missing evidence never silently removes an active consumer.
    """
    if (
        not expected
        or 'registration' not in expected
        or expected['registration'][0] != 'registration'
        or len(rows) != len(expected)
        or {row.consumer for row in rows} != set(expected)
    ):
        return LifetimeReadiness('unknown', ())
    states = []
    for row in rows:
        scope, ref = expected[row.consumer]
        state: ExpiryState = 'unknown'
        if row.scope == scope and row.delivery_ref == ref and row.cluster_id == cluster_id:
            state = expiry_state(
                row.observation, scope=scope, cluster_id=cluster_id, delivery_ref=ref, now=now,
            )
        states.append((row.consumer, state))
    # Any expired reader is actionable even if another is unknown.
    priority: tuple[ExpiryState, ...] = ('expired', 'unknown', 'rotation_due', 'healthy')
    result = next(state for state in priority if any(value == state for _, value in states))
    return LifetimeReadiness(result, tuple(states))
