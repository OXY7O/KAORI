"""Review-only Development expiry collection over independently bound deliveries (#5604).

The operator adapter owns current deployment inventory, mount/receipt checks,
registration custody and exclusion of concurrent lifecycle writers. This module
does not admit that adapter, persist evidence, schedule work or issue credentials.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    RuntimeExpiryObservation,
    _printable,
    _REF,
    expiry_state,
    observe_runtime_expiry,
)

_DEVELOPMENT_SCOPES = {
    'registration': ('registration',),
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


def _valid_delivery(delivery: CurrentDelivery, *, scope: str, ref: str) -> bool:
    return (
        delivery.delivery_ref == ref
        and _printable(delivery.secret_id)
        and (
            (scope == 'registration' and delivery.accessor is None)
            or (delivery.accessor is not None and _printable(delivery.accessor))
        )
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
    actual current delivery and validate its private receipt/mount (or the
    committed canonical registration). Call only under operator lifecycle
    exclusion. No caller-selected provider paths or credential digests.
    """
    if (
        str(UUID(cluster_id)) != cluster_id
        or 'registration' not in active_scopes
        or not active_scopes <= _DEVELOPMENT_SCOPES.keys()
    ):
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
            if not _valid_delivery(current, scope=scope, ref=refs[consumer]):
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
    # A duplicate invalidates both affected observations, including registration.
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
            if not _valid_delivery(latest, scope=roster[consumer], ref=refs[consumer]) or not _same_delivery(
                private[consumer], latest
            ):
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
            if expiry_state(
                observation, scope=scope, cluster_id=cluster_id, delivery_ref=refs[consumer], now=now
            ) != 'unknown'
            else None,
        )
        for consumer, scope in roster.items()
        for observation in (observed.get(consumer),)
    )
