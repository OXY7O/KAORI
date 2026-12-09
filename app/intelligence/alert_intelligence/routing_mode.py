"""Canonical committed recommendation routing mode reads."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.extensions.db import db
from app.models.alert_ops import AlertDeliveryMode

CHANNEL_DEFAULTS = 'channel_defaults'

POLICY_REQUIRED = 'policy_required'

DELIVERY_DISABLED = 'delivery_disabled'

MODES = frozenset({CHANNEL_DEFAULTS, POLICY_REQUIRED, DELIVERY_DISABLED})


def routing_mode_view() -> dict[str, Any]:
    # Select columns, not a potentially stale ORM identity-map instance.
    row = db.session.execute(
        select(AlertDeliveryMode.mode, AlertDeliveryMode.revision).where(AlertDeliveryMode.id == 1)
    ).one_or_none()
    if row is None or row.mode not in MODES or row.revision < 1:
        return {'mode': DELIVERY_DISABLED, 'revision': None, 'available': False}
    return {'mode': row.mode, 'revision': row.revision, 'available': True}


def effective_routing_mode() -> str:
    return str(routing_mode_view()['mode'])
