from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from flask import url_for

from app.models import IdentityProvider
from app.models.user import User
from app.platform_operations.notifications.feedback import OperationalActionPresentation, OperationalDeliveryPolicy
from app.platform_operations.notifications.service import record_operational_activity, stage_operational_activity


@dataclass(frozen=True, slots=True)
class IdentityProviderFeedbackSource:
    provider_id: int | None = None
    provider_key: str | None = None


def identity_provider_feedback(
    *,
    actor: User,
    event_type: str,
    status: str,
    title: str,
    message: str,
    source: IdentityProviderFeedbackSource = IdentityProviderFeedbackSource(),
    queue_feedback: bool = True,
    delivery_policy: OperationalDeliveryPolicy | str = OperationalDeliveryPolicy.PERSISTENT,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        'module': 'identity_providers',
        'actor_id': actor.id,
        'actor_username': actor.username,
    }
    if source.provider_id is not None:
        metadata['provider_id'] = source.provider_id
    if source.provider_key:
        metadata['provider_key'] = source.provider_key
    return record_operational_activity(
        user_id=actor.id,
        event_type=event_type,
        status=status,
        title=title,
        message=message,
        action_url=url_for('identity_providers.index'),
        action_label='Open Identity Providers',
        action_icon='fingerprint',
        metadata=metadata,
        queue_feedback=queue_feedback,
        delivery_policy=delivery_policy,
    )


class IdentityProviderEvidenceError(RuntimeError):
    """Mandatory registry mutation evidence could not be staged."""


def stage_identity_provider_mutation(
    *,
    actor: User,
    provider: IdentityProvider,
    created: bool,
    previous_enabled: bool | None,
    revoked_identity_count: int = 0,
) -> dict[str, Any]:
    """Stage exactly one success event; the service owns the commit."""
    title = 'Identity provider created' if created else 'Identity provider updated'
    if created:
        message = f'{provider.display_name} configuration was created.'
    elif not provider.enabled:
        message = (
            f'{provider.display_name} authentication is disabled. '
            f'{revoked_identity_count} linked account session generation(s) invalidated.'
        )
    else:
        message = f'{provider.display_name} configuration was updated.'
    try:
        return stage_operational_activity(
            user_id=actor.id,
            event_type='identity_provider_created' if created else 'identity_provider_updated',
            status='success',
            title=title,
            message=message,
            action_url=url_for('identity_providers.index'),
            action=OperationalActionPresentation(label='Open Identity Providers', icon='fingerprint'),
            metadata={
                'module': 'identity_providers',
                'actor_id': actor.id,
                'actor_user_id': actor.id,
                'provider_id': provider.id,
                'provider_key': provider.provider_key,
                'authentication_revision': provider.authentication_revision,
                'previous_enabled': previous_enabled,
                'enabled': provider.enabled,
                'revoked_identity_count': revoked_identity_count,
            },
        )
    except Exception as exc:
        raise IdentityProviderEvidenceError('Mandatory identity provider audit evidence could not be staged.') from exc
