"""Review-only Development expiry collection over independently bound deliveries (#5604).

The operator adapter owns current deployment inventory, mount/receipt checks,
file custody and exclusion of concurrent lifecycle writers. This module
does not admit that adapter, persist evidence, schedule work or issue credentials.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _REF,
    ExpiryState,
    RuntimeExpiryObservation,
    _printable,
    expiry_state,
    observe_runtime_expiry,
)

_DEVELOPMENT_SCOPES = {
    'report': ('report-workspace', 'report-maintenance', 'report-worker'),
    'archive': ('archive-workspace', 'archive-maintenance'),
    'ldap-1': ('ldap-workspace',),
}


@dataclass(frozen=True, slots=True, repr=False)
class CurrentDelivery:
    """Private adapter result. Never serialize or persist this object."""

    delivery_ref: str
    secret_id: str
    accessor: str | None


@dataclass(frozen=True, slots=True)
class ConsumerExpiry:
    consumer: str
    scope: str
    cluster_id: str
    delivery_ref: str
    observation: RuntimeExpiryObservation | None


def _valid_delivery(delivery: CurrentDelivery, *, ref: str) -> bool:
    return (
        delivery.delivery_ref == ref
        and _printable(delivery.secret_id)
        and delivery.accessor is not None
        and _printable(delivery.accessor)
    )


def _same_delivery(first: CurrentDelivery, second: CurrentDelivery) -> bool:
    return (
        first.delivery_ref == second.delivery_ref
        and hmac.compare_digest(first.secret_id, second.secret_id)
        and hmac.compare_digest(first.accessor or '', second.accessor or '')
    )


def collect_development_runtime_expiry(
    *,
    cluster_id: str,
    active_scopes: frozenset[str],
    delivery_refs: Mapping[str, str],
    read_current: Callable[[str], CurrentDelivery],
    token: str,
) -> tuple[ConsumerExpiry, ...]:
    """Collect the exact admitted Development roster; denied readers stay unknown.

    Both roster and refs must come from independently admitted deployment
    metadata, not from the receipt being checked. read_current must re-read
    actual current file delivery and validate its private receipt/mount. Call only under operator lifecycle
    exclusion. No caller-selected provider paths or credential digests.
    """
    if str(UUID(cluster_id)) != cluster_id or not active_scopes <= _DEVELOPMENT_SCOPES.keys():
        raise ValueError('Development expiry inventory is unqualified.')
    roster = {
        consumer: scope
        for scope, consumers in _DEVELOPMENT_SCOPES.items()
        if scope in active_scopes
        for consumer in consumers
    }
    refs = dict(delivery_refs)
    if set(refs) != set(roster) or any(not _REF.fullmatch(ref) for ref in refs.values()):
        raise ValueError('Development expiry inventory is unqualified.')

    private: dict[str, CurrentDelivery] = {}
    observed: dict[str, RuntimeExpiryObservation] = {}
    for consumer, scope in roster.items():
        try:
            current = read_current(consumer)
            if not _valid_delivery(current, ref=refs[consumer]):
                continue
            private[consumer] = current
            observed[consumer] = observe_runtime_expiry(
                scope=scope,
                cluster_id=cluster_id,
                delivery_ref=refs[consumer],
                secret_id=current.secret_id,
                token=token,
                expected_accessor=current.accessor,
            )
        except Exception:
            # Never export adapter/provider errors, paths or credential material.
            continue

    # Distinct native consumers must not silently share delivered material.
    # A duplicate invalidates both affected observations.
    entries = list(private.items())
    for index, (consumer, current) in enumerate(entries):
        for other, candidate in entries[index + 1 :]:
            if hmac.compare_digest(current.secret_id, candidate.secret_id) or (
                current.accessor is not None
                and candidate.accessor is not None
                and hmac.compare_digest(current.accessor, candidate.accessor)
            ):
                observed.pop(consumer, None)
                observed.pop(other, None)

    # Re-read all observed deliveries after the batch, not just after each lookup.
    # This detects changes during collection, not future replacement; consumers
    # must still requalify the expected generation and observation freshness.
    for consumer in tuple(observed):
        try:
            latest = read_current(consumer)
            if not _valid_delivery(latest, ref=refs[consumer]) or not _same_delivery(private[consumer], latest):
                observed.pop(consumer)
        except Exception:
            observed.pop(consumer, None)

    now = datetime.now(UTC)
    return tuple(
        ConsumerExpiry(
            consumer,
            scope,
            cluster_id,
            refs[consumer],
            observation
            if expiry_state(observation, scope=scope, cluster_id=cluster_id, delivery_ref=refs[consumer], now=now)
            != 'unknown'
            else None,
        )
        for consumer, scope in roster.items()
        for observation in (observed.get(consumer),)
    )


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
    if not expected or len(rows) != len(expected) or {row.consumer for row in rows} != set(expected):
        return LifetimeReadiness('unknown', ())
    roster = {consumer: scope for scope, consumers in _DEVELOPMENT_SCOPES.items() for consumer in consumers}
    if any(roster.get(consumer) != scope for consumer, (scope, _) in expected.items()):
        return LifetimeReadiness('unknown', ())
    if any(
        not set(consumers) <= expected.keys()
        for consumers in _DEVELOPMENT_SCOPES.values()
        if set(consumers) & expected.keys()
    ):
        return LifetimeReadiness('unknown', ())
    states = []
    for row in rows:
        scope, ref = expected[row.consumer]
        state: ExpiryState = 'unknown'
        if row.scope == scope and row.delivery_ref == ref and row.cluster_id == cluster_id:
            state = expiry_state(
                row.observation,
                scope=scope,
                cluster_id=cluster_id,
                delivery_ref=ref,
                now=now,
            )
        states.append((row.consumer, state))
    # Any expired reader is actionable even if another is unknown.
    priority: tuple[ExpiryState, ...] = ('expired', 'unknown', 'rotation_due', 'healthy')
    result: ExpiryState = next(candidate for candidate in priority if any(value == candidate for _, value in states))
    return LifetimeReadiness(result, tuple(states))
