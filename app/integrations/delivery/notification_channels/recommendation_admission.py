"""Transport-side admission for recommendation delivery; policy remains Intelligence-owned."""

from __future__ import annotations

from typing import Any

from flask import current_app, has_app_context

from app.integrations.delivery.notification_channels.contracts import (
    RECOMMENDATION_ADMISSION_EXTENSION,
    RECOMMENDATION_DOMAINS,
    RECOMMENDATION_EVENTS,
)


def recommendation_event_allowed(
    *,
    domain: str,
    event_type: str,
    asset_type: str,
    asset_key: str,
    event_key: str,
    channel_id: int,
    payload: dict[str, Any],
) -> bool:
    """Fail closed for recommendation events without the composed policy."""
    if domain not in RECOMMENDATION_DOMAINS or event_type not in RECOMMENDATION_EVENTS:
        return True
    if not has_app_context():
        return False
    provider = current_app.extensions.get(RECOMMENDATION_ADMISSION_EXTENSION)
    if not callable(provider):
        return False
    return (
        provider(
            domain=domain,
            event_type=event_type,
            asset_type=asset_type,
            asset_key=asset_key,
            event_key=event_key,
            channel_id=channel_id,
            payload=payload,
        )
        is True
    )
