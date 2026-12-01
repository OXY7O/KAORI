"""Review-only committed lifetime evidence and warning projection (#5604).

Only the independently admitted operator may stage a collection. The caller
owns the transaction and deployment lock. No automatic collection or dispatch.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select

from app.extensions.db import db
from app.integrations.delivery.notification_channels.contracts import NotificationEvent, NotificationMessage
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    RuntimeExpiryObservation,
    _REF,
    expiry_state,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import (
    ConsumerExpiry,
    _DEVELOPMENT_SCOPES,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_readiness import lifetime_readiness
from app.models.notification import Notification
from app.platform_operations.notifications.service import stage_operational_activity

_ACTIVITY = 'openbao_runtime_expiry_observed'
_EVENT = 'secrets_pki.runtime_expiry_warning'
_ACTIONS = {
    'rotation_due': 'Arrange an independently authorized replacement before expiry.',
    'expired': 'Recover the affected credential using independent issuer custody.',
    'unknown': 'Restore trusted current lifetime evidence; do not infer validity.',
}


def _require_inventory(cluster_id: str, expected: Mapping[str, tuple[str, str]]) -> None:
    roster = {
        consumer: scope
        for scope, consumers in _DEVELOPMENT_SCOPES.items()
        for consumer in consumers
    }
    if (
        str(UUID(cluster_id)) != cluster_id
        or 'registration' not in expected
        or any(
            roster.get(consumer) != scope or not _REF.fullmatch(ref)
            for consumer, (scope, ref) in expected.items()
        )
        or any(
            not set(consumers) <= expected.keys()
            for consumers in _DEVELOPMENT_SCOPES.values()
            if set(consumers) & expected.keys()
        )
    ):
        raise ValueError('Lifetime evidence inventory is unqualified.')


def stage_lifetime_observation(
    rows: Sequence[ConsumerExpiry],
    *,
    cluster_id: str,
    expected: Mapping[str, tuple[str, str]],
) -> None:
    """Stage metadata only using canonical Activity Audit; caller commits.

    This records observations, not credential authorization. No warning is
    dispatched while the transaction or operator custody remains open.
    """
    _require_inventory(cluster_id, expected)
    now = datetime.now(UTC)
    readiness = lifetime_readiness(rows, cluster_id=cluster_id, expected=expected, now=now)
    by_consumer = {row.consumer: row for row in rows} if readiness.consumers else {}
    states = dict(readiness.consumers)
    evidence = []
    for consumer, (scope, ref) in sorted(expected.items()):
        state = states.get(consumer, 'unknown')
        row = by_consumer.get(consumer)
        observation = row.observation if row is not None and state != 'unknown' else None
        evidence.append({
            'consumer': consumer,
            'scope': scope,
            'delivery_ref': ref,
            'state': state,
            'observed_at': observation.observed_at.isoformat() if observation else None,
            'expires_at': observation.expires_at.isoformat() if observation else None,
        })
    stage_operational_activity(
        user_id=None,
        event_type=_ACTIVITY,
        status='success' if readiness.state == 'healthy' else 'warning',
        title='OpenBao runtime lifetime observation',
        message='Current consumer lifetime evidence recorded for operator review.',
        metadata={
            'cluster_id': cluster_id,
            'observed_at': now.isoformat(),
            'state': readiness.state,
            'consumers': evidence,
        },
        delivery_policy='audit_only',
    )


def build_latest_lifetime_warnings(
    *,
    cluster_id: str,
    expected: Mapping[str, tuple[str, str]],
) -> tuple[NotificationEvent, ...]:
    """Project latest committed evidence from a separate read transaction.

    Run only after operator source admission and commit. Caller must supply
    freshly qualified deployment selectors, never values taken from this
    audit row. Stale/missing/changed evidence becomes unknown, not healthy.
    A newer malformed row never resurrects a previous successful observation.
    """
    _require_inventory(cluster_id, expected)
    now = datetime.now(UTC)
    row = db.session.execute(
        select(Notification)
        .where(
            Notification.event_type == _ACTIVITY,
            Notification.metadata_json['cluster_id'].as_string() == cluster_id,
        )
        .order_by(Notification.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    metadata = row.metadata_json if row is not None else None
    raw = metadata.get('consumers') if isinstance(metadata, dict) else None
    entries = {}
    if isinstance(raw, list) and all(isinstance(item, dict) for item in raw):
        for item in raw:
            name = item.get('consumer')
            if not isinstance(name, str) or name in entries:
                entries = {}
                break
            entries[name] = item
    if set(entries) != set(expected):
        entries = {}

    events = []
    for consumer, (scope, ref) in sorted(expected.items()):
        state = 'unknown'
        item = entries.get(consumer)
        if item is not None and item.get('scope') == scope and item.get('delivery_ref') == ref:
            try:
                observation = RuntimeExpiryObservation(
                    scope,
                    cluster_id,
                    ref,
                    datetime.fromisoformat(item['observed_at']),
                    datetime.fromisoformat(item['expires_at']),
                )
                state = expiry_state(observation, scope=scope, cluster_id=cluster_id, delivery_ref=ref, now=now)
            except (KeyError, TypeError, ValueError):
                pass
        if state == 'healthy':
            continue
        # Stable per cluster/consumer/generation/state, not polling time.
        # A warning and later expiration have distinct delivery identities.
        asset_key = f'{cluster_id}:{consumer}'
        severity = 'critical' if state == 'expired' else 'warning'
        events.append(NotificationEvent(
            event_type=_EVENT,
            domain='secrets_pki',
            asset_type='openbao_runtime_consumer',
            asset_key=asset_key,
            severity=severity,
            event_key=f'{_EVENT}:{asset_key}:{ref}:{state}',
            message=NotificationMessage(
                title='OpenBao runtime credential attention required',
                body=f'Consumer: {consumer}. Lifetime state: {state}. {_ACTIONS[state]}',
                severity=severity,
            ),
            payload={
                'cluster_id': cluster_id,
                'consumer': consumer,
                'scope': scope,
                'delivery_ref': ref,
                'state': state,
            },
        ))
    return tuple(events)
