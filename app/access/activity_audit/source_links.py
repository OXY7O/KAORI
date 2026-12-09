from __future__ import annotations

from typing import Any

from flask import url_for

from app.models.job import JobExecution
from app.models.notification import Notification
from app.models.notification_channel import NotificationDelivery
from app.models.tenant import Tenant
from app.models.tenant_audit import TenantAuditEvidence
from app.platform_operations.notifications.metadata import project_operational_metadata


def _source_identifier(value: object) -> str | None:
    """Only bounded identifiers; never accept an arbitrary URL from metadata."""
    if not isinstance(value, str):
        return None
    if not value or len(value) > 64:
        return None
    if not all(char.isascii() and (char.isalnum() or char == '-') for char in value):
        return None
    return value


def _exact_source_reference(
    raw: dict[str, Any],
    sanitized: dict[str, Any],
    key: str,
    *,
    limit: int,
) -> str | None:
    """Redaction may withhold a reference, but must never create a new identity."""
    value = raw.get(key)
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= limit
        or not value.isprintable()
        or value != value.strip()
        or sanitized.get(key) != value
    ):
        return None
    return value


def build_related_source_links(
    *, notification_id: int, can_view_jobs: bool, can_view_tenants: bool, can_view_deliveries: bool = False
) -> list[dict[str, str]]:
    """Return only source-permissioned links verified against committed records."""
    if not can_view_jobs and not can_view_tenants and not can_view_deliveries:
        return []
    notification = Notification.query.filter_by(id=notification_id).first()
    if notification is None:
        return []
    raw = notification.metadata_json
    if not isinstance(raw, dict):
        return []
    metadata, limited = project_operational_metadata(raw)
    if limited:
        return []
    links: list[dict[str, str]] = []
    if can_view_jobs:
        job_id = _source_identifier(_exact_source_reference(raw, metadata, 'job_public_id', limit=64))
        if job_id and JobExecution.query.filter_by(public_id=job_id).first() is not None:
            links.append(
                {
                    'label': 'Job Execution',
                    'note': 'Execution state is owned by Jobs; this is not another audit record.',
                    'url': url_for('jobs.executions', execution_tab='registry', search=job_id),
                }
            )
    if can_view_tenants:
        evidence_id = _source_identifier(_exact_source_reference(raw, metadata, 'tenant_audit_evidence_id', limit=64))
        if evidence_id:
            evidence = TenantAuditEvidence.query.filter_by(public_id=evidence_id).first()
            if evidence is not None and evidence.tenant_id:
                tenant = Tenant.query.filter_by(id=evidence.tenant_id).first()
                if tenant is not None:
                    links.append(
                        {
                            'label': 'Tenant Governance',
                            'note': 'Related tenant workspace; Kubernetes audit evidence remains source-owned.',
                            'url': url_for('tenant.tenant_detail', tenant_id=evidence.tenant_id),
                        }
                    )
    if can_view_deliveries:
        # Only an explicit persisted event key can establish delivery linkage.
        # Never infer delivery from a shared domain or from an event type alone.
        reference_key = 'delivery_event_key' if 'delivery_event_key' in raw else 'event_key'
        delivery_key = _exact_source_reference(raw, metadata, reference_key, limit=255)
        if delivery_key is not None:
            if NotificationDelivery.query.filter_by(event_key=delivery_key).first() is not None:
                links.append(
                    {
                        'label': 'Channel Delivery Activity',
                        'note': 'Matched provider-delivery journal; channel attempts are not business-action audit.',
                        'url': url_for('notification_channels.index', tab='delivery', delivery_event_key=delivery_key),
                    }
                )
    return links
