"""Independent committed external origin decisions, separate from CA and provider credentials."""

from __future__ import annotations

import ipaddress
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from flask import has_app_context
from flask_login import current_user
from sqlalchemy import select

from app.common.pagination import paginate_query
from app.extensions.db import db
from app.models.integration import IntegrationOriginApproval
from app.platform_operations.jobs.service import acquire_resource_admission_locks
from app.platform_operations.notifications.service import stage_operational_activity

PROVIDERS = ('harbor', 'vault', 'openbao')


def _require_external_host(host: str, error: str) -> None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if (
            not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.'))
            or re.fullmatch(r'[0-9.]+', host)
            or any(label.startswith('0x') for label in host.split('.'))
        ):
            raise ValueError(error) from None
    else:
        if (
            address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
            or address.is_reserved
        ):
            raise ValueError(error)


def canonical_external_origin(value: str) -> str:
    """Accept exact verified HTTPS origins, not ambiguous or local platform targets."""
    error = 'External integration requires an unambiguous HTTPS origin.'
    if not value or len(value) > 500 or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value):
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (
        parsed.scheme != 'https'
        or not host
        or not host.isascii()
        or host.endswith('.')
        or '%' in host
        or ':' in host
        or '\\' in value
        or '@' in parsed.netloc
        or parsed.path not in ('', '/')
        or parsed.query
        or parsed.fragment
        or port == 0
        or host in ('localhost', 'secret-store', 'host.docker.internal', 'gateway.docker.internal')
        or host.endswith('.localhost')
    ):
        raise ValueError(error)
    _require_external_host(host, error)
    return f'https://{host}' + (f':{port}' if port not in (None, 443) else '')


def require_origin_revision(provider: str, endpoint: str) -> int:
    """Return the committed active revision. No ENV fallback or cross-provider grant."""
    origin = canonical_external_origin(endpoint)
    if provider not in PROVIDERS or not has_app_context():
        raise ValueError('Independent integration origin approval is required.')
    row = db.session.execute(
        select(
            IntegrationOriginApproval.approved,
            IntegrationOriginApproval.revision,
        ).where(
            IntegrationOriginApproval.provider_key == provider,
            IntegrationOriginApproval.origin == origin,
        )
    ).one_or_none()
    if row is None or row.approved is not True:
        raise ValueError('Independent integration origin approval is required.')
    return int(row.revision)


def decide_origin(provider: str, endpoint: str, *, approved: bool, evidence_reference: str) -> None:
    """Administrative transaction: retain the decision, revision and audit together."""
    if not current_user.is_authenticated or not all(
        current_user.has_permission(key) for key in ('integrations.manage', 'system.manage')
    ):
        raise PermissionError('Independent origin decision requires administrative authority.')
    if provider not in PROVIDERS or type(approved) is not bool:
        raise ValueError('Unsupported origin decision.')
    origin = canonical_external_origin(endpoint)
    evidence = evidence_reference.strip()
    if not 1 <= len(evidence) <= 500 or any(ord(ch) < 32 or ord(ch) == 127 for ch in evidence):
        raise ValueError('A bounded network admission evidence reference is required.')
    committed = False
    try:
        acquire_resource_admission_locks(f'integration-origin:{provider}:{origin}')
        row = IntegrationOriginApproval.query.filter_by(provider_key=provider, origin=origin).one_or_none()
        if row is None:
            if not approved:
                raise ValueError('No existing approval to revoke.')
            row = IntegrationOriginApproval(provider_key=provider, origin=origin, revision=1)
            db.session.add(row)
        else:
            row.revision += 1
        row.approved = approved
        row.actor_id = int(current_user.id)
        row.evidence_reference = evidence
        row.updated_at = datetime.now(UTC)
        stage_operational_activity(
            user_id=row.actor_id,
            event_type='integration_origin_decision',
            status='success',
            title='Integration origin decision recorded',
            message='Independent outbound origin approval updated.',
            metadata={'provider': provider, 'origin': origin, 'approved': approved, 'revision': row.revision},
            delivery_policy='audit_only',
        )
        db.session.commit()
        committed = True
    finally:
        if not committed:
            # Release the transaction-scoped lock and discard the staged
            # decision and audit even if the operation was interrupted.
            db.session.rollback()


def list_origin_approvals(*, page: int = 1, per_page: int = 5):
    """Read committed origin decisions using canonical pagination."""
    return paginate_query(
        IntegrationOriginApproval.query.order_by(
            IntegrationOriginApproval.provider_key,
            IntegrationOriginApproval.origin,
        ),
        page=page,
        per_page=per_page,
    )
