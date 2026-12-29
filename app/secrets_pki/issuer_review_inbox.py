"""Read-only Work Inbox projection for the current managed issuer challenge."""

import re
from datetime import UTC, datetime

from flask import url_for
from sqlalchemy import select

from app.extensions.db import db
from app.models.notification import Notification
from app.models.secrets_pki import SecretCredentialIssuerChallenge, SecretCredentialIssuerRevision
from app.models.user import User
from app.secrets_pki.issuer_authority import possession_delivery_present, resolve_deployment_reference


def project_managed_issuer_notification(notification: Notification) -> dict | None:
    if notification.event_type != 'secrets_pki_issuer_renewal_pending':
        return None
    closed = {
        'title': 'Issuer Renewal Review Closed',
        'message': 'This request is no longer available for review.',
        'action_url': None,
        'status_label': 'Action Closed',
    }
    metadata = notification.metadata_json or {}
    ref, digest = metadata.get('deployment_ref'), metadata.get('issuer_challenge')
    if not all(isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) for value in (ref, digest)):
        return closed
    now = datetime.now(UTC)
    authority = resolve_deployment_reference(ref, now=now)
    actor = db.session.get(User, notification.user_id) if notification.user_id else None
    if (
        authority is None
        or actor is None
        or actor.id != authority.checker_id
        or not actor.account_is_active
        or actor.deleted_at is not None
        or not all(
            actor.has_permission(permission)
            for permission in ('secrets_pki.view', 'secrets_pki.approve_credential_issuer', 'integrations.manage')
        )
    ):
        return closed
    scope = authority.scope
    challenge = db.session.scalar(
        select(SecretCredentialIssuerChallenge).where(
            SecretCredentialIssuerChallenge.challenge_sha256 == digest,
            SecretCredentialIssuerChallenge.integration_instance_id == scope.instance_id,
            SecretCredentialIssuerChallenge.provider_key == scope.provider_key,
            SecretCredentialIssuerChallenge.provider_namespace == scope.provider_namespace,
            SecretCredentialIssuerChallenge.mount == scope.mount,
            SecretCredentialIssuerChallenge.deployment_ref == scope.deployment_ref,
        )
    )
    if (
        challenge is None
        or challenge.lifecycle_status != 'pending'
        or challenge.expires_at <= now
        or challenge.source_owner_id != authority.source_owner_id
    ):
        return closed
    latest = db.session.scalar(
        select(SecretCredentialIssuerRevision)
        .where(
            SecretCredentialIssuerRevision.integration_instance_id == scope.instance_id,
            SecretCredentialIssuerRevision.provider_namespace == scope.provider_namespace,
            SecretCredentialIssuerRevision.mount == scope.mount,
        )
        .order_by(SecretCredentialIssuerRevision.revision_number.desc())
        .limit(1)
    )
    if (
        latest is None
        or latest.lifecycle_status != 'draft'
        or latest.deployment_ref != ref
        or latest.revision_number + 1 != challenge.revision_number
        or latest.effective_until <= now
        or latest.key_sha256 != challenge.key_sha256
    ):
        return closed
    ready = possession_delivery_present(digest)
    return {
        'title': 'Issuer Renewal Review',
        'message': 'Evidence is available. Open the review to verify and approve.'
        if ready
        else 'KAORI is preparing the evidence. Check the review for progress.',
        'status_label': 'Evidence Available' if ready else 'Preparing Evidence',
        'action_url': url_for('platform_operations.infrastructure_automation.issuer_setup', deployment_ref=ref),
    }
