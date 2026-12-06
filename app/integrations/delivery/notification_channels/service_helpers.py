from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from flask import url_for
from sqlalchemy import case, func
from sqlalchemy.orm import Query

from app.common.pagination import paginate_query
from app.extensions.db import db
from app.integrations.delivery.notification_channels.catalog import domain_label, event_type_label
from app.integrations.delivery.notification_channels.contracts import NotificationMessage
from app.integrations.delivery.notification_channels.lifecycle import NotificationChannelUsage, channel_usage_map
from app.integrations.delivery.notification_channels.providers import get_notification_provider, provider_labels
from app.models.notification_channel import NotificationChannel, NotificationDelivery
from app.models.report import Report


@dataclass(frozen=True, slots=True)
class DeliveryPagination:
    page: int = 1
    per_page: int = 5


@dataclass(frozen=True, slots=True)
class ChannelRegistryFilters:
    page: int = 1
    per_page: int = 5
    search: str = ''
    provider: str = ''
    state: str = ''
    lifecycle: str = 'active'


@dataclass(frozen=True, slots=True)
class DeliveryRegistryFilters:
    pagination: DeliveryPagination = DeliveryPagination()
    event_key: str = ''
    provider: str = ''
    domain: str = ''
    severity: str = ''
    status: str = ''


_PROVIDER_LABELS = provider_labels()


def _reset_channel_validation(channel: NotificationChannel) -> None:
    channel.test_status = 'not_tested'
    channel.test_message = 'Destination, credentials, or transport configuration changed. Validate the channel again.'
    channel.last_tested_at = None
    channel.last_delivery_status = 'never'
    channel.last_delivery_message = None
    channel.last_delivery_attempt_at = None
    channel.last_delivery_at = None


def _encode_credentials(credentials: dict[str, str]) -> str:
    return json.dumps(credentials, separators=(',', ':'), sort_keys=True)


def _credential_map(channel: NotificationChannel) -> dict[str, str]:
    raw = str(channel.credential_payload or '').strip()
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {str(key): str(value) for key, value in payload.items() if value is not None}


def _normalize_severity(value: Any) -> str:
    normalized = str(value or '').strip().lower()
    if normalized in {'critical', 'error', 'fatal', 'p1'}:
        return 'critical'
    if normalized in {'warning', 'warn', 'p2'}:
        return 'warning'
    return 'info'


def _minimum_severity_label(value: str) -> str:
    return {
        'critical': 'Critical only',
        'warning': 'Warning and Critical',
        'info': 'Info and above',
    }.get(value, 'Warning and Critical')


def _provider_label(provider_key: str) -> str:
    return _PROVIDER_LABELS.get(provider_key, provider_key.replace('_', ' ').title())


def recent_delivery_summary(
    *,
    limit: int = 10,
    event_types: tuple[str, ...] | None = None,
    domain: str | None = None,
    asset_key: str | None = None,
) -> list[dict[str, Any]]:
    query = NotificationDelivery.query
    if event_types:
        query = query.filter(NotificationDelivery.event_type.in_(event_types))
    if domain:
        query = query.filter(NotificationDelivery.domain == domain)
    if asset_key:
        query = query.filter(NotificationDelivery.asset_key == asset_key)
    rows = query.order_by(NotificationDelivery.created_at.desc()).limit(max(limit, 1)).all()
    return [
        {
            'id': row.id,
            'channel_name': row.channel.name,
            'provider': _PROVIDER_LABELS.get(row.channel.provider_key, row.channel.provider_key.title()),
            'event_type': row.event_type,
            'event_label': event_type_label(row.event_type),
            'domain': domain_label(row.domain),
            'asset_key': row.asset_key,
            'severity': row.severity,
            'status': row.status,
            'error_message': row.error_message,
            'created_at': row.created_at,
            'sent_at': row.sent_at,
        }
        for row in rows
    ]


def _delivery_view(delivery: NotificationDelivery) -> dict[str, Any]:
    status_label, status_tone = {
        'sent': ('Delivered', 'normal'),
        'failed': ('Failed', 'warning'),
        'queued': ('Queued', 'info'),
        'skipped': ('Skipped', 'unknown'),
    }.get(delivery.status, (delivery.status.replace('_', ' ').title(), 'unknown'))
    channel = delivery.channel
    adapter = get_notification_provider(channel.provider_key)
    return {
        'id': delivery.id,
        'channel_name': channel.name,
        'provider_label': _provider_label(channel.provider_key),
        'provider_icon': adapter.icon if adapter is not None else 'send',
        'event_type': delivery.event_type,
        'event_label': event_type_label(delivery.event_type),
        'domain': delivery.domain,
        'domain_label': domain_label(delivery.domain),
        'asset_type': delivery.asset_type,
        'asset_key': delivery.asset_key,
        'severity': delivery.severity,
        'severity_label': delivery.severity.replace('_', ' ').title(),
        'status': delivery.status,
        'status_label': status_label,
        'status_tone': status_tone,
        'attempt_count': delivery.attempt_count,
        'error_message': delivery.error_message or '',
        'provider_message_id': delivery.provider_message_id or '',
        'created_at': delivery.created_at,
        'sent_at': delivery.sent_at,
        'updated_at': delivery.updated_at,
    }


def _channel_event_type_groups(labels: list[str]) -> list[dict[str, Any]]:
    """Group committed allowed-use labels for display without altering policy."""
    grouped: dict[str, list[str]] = {}
    for label in labels:
        category, separator, event = label.partition(' · ')
        key = category if separator and category else 'Other'
        grouped.setdefault(key, []).append(event if separator and event else label)
    return [{'label': key, 'events': values} for key, values in grouped.items()]


def _channel_view(
    channel: NotificationChannel,
    *,
    usage: NotificationChannelUsage | None = None,
) -> dict[str, Any]:
    usage = usage or NotificationChannelUsage(0, 0, ())
    status = channel.display_status
    if status == 'Operational':
        tone = 'normal'
    elif status == 'Ready':
        tone = 'info'
    elif status in {
        'Validation Required',
        'Configuration Required',
        'Validation Failed',
        'Delivery Failed',
    }:
        tone = 'warning'
    else:
        tone = 'unknown'
    adapter = get_notification_provider(channel.provider_key)
    event_type_labels = [event_type_label(value) for value in (channel.event_types or [])]
    last_delivery_label, last_delivery_tone = {
        'success': ('Delivered', 'normal'),
        'failed': ('Failed', 'warning'),
        'never': ('Not Delivered', 'unknown'),
    }.get(channel.last_delivery_status, ('Unknown', 'unknown'))
    return {
        'id': channel.id,
        'name': channel.name,
        'provider_key': channel.provider_key,
        'provider_label': _provider_label(channel.provider_key),
        'provider_icon': adapter.icon if adapter is not None else 'send',
        'enabled': channel.enabled,
        'lifecycle_state': channel.lifecycle_state,
        'retired_at': channel.retired_at,
        'retired_by_user_id': channel.retired_by_user_id,
        'retirement_reason': channel.retirement_reason or '',
        'configured': channel.configured,
        'destination': channel.destination or '-',
        'destination_label': channel.destination or '-',
        'minimum_severity': channel.minimum_severity,
        'minimum_severity_label': _minimum_severity_label(channel.minimum_severity),
        'domains': list(channel.domains or []),
        'domain_labels': [domain_label(value) for value in (channel.domains or [])],
        'event_types': list(channel.event_types or []),
        'event_type_labels': event_type_labels,
        'event_type_groups': _channel_event_type_groups(event_type_labels),
        'status': status,
        'tone': tone,
        'test_status': channel.test_status,
        'test_message': channel.test_message or '',
        'last_tested_at': channel.last_tested_at,
        'last_delivery_status': channel.last_delivery_status,
        'last_delivery_label': last_delivery_label,
        'last_delivery_tone': last_delivery_tone,
        'last_delivery_message': channel.last_delivery_message or '',
        'last_delivery_attempt_at': channel.last_delivery_attempt_at,
        'last_delivery_at': channel.last_delivery_at,
        'credential_configured': bool(channel.credential_payload),
        'delete_blocked': usage.blocked,
        'delete_reason': usage.message,
        'delivery_record_count': usage.delivery_records,
        'report_schedule_count': usage.report_schedules,
        'report_schedule_names': list(usage.report_schedule_names),
    }


def _event_key(*, domain: str, asset_key: str, alert: dict[str, Any]) -> str:
    fingerprint = str(alert.get('fingerprint') or '').strip()
    starts_at = str(alert.get('starts_at') or '').strip()
    if fingerprint:
        identity = '|'.join(value for value in (fingerprint, starts_at) if value)
    else:
        identity = '|'.join(
            [
                str(alert.get('source') or ''),
                str(alert.get('name') or ''),
                str(alert.get('target') or ''),
                str(alert.get('state') or alert.get('status') or ''),
            ]
        )
    import hashlib

    digest = hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]
    return f'alert:{domain}:{asset_key}:{digest}'


def _alert_message(
    *,
    domain: str,
    asset_key: str,
    asset_name: str,
    alert: dict[str, Any],
    recommendations: list[dict[str, Any]],
    base_url: str,
) -> NotificationMessage:
    name = str(alert.get('name') or 'Unknown Alert')
    severity = _normalize_severity(alert.get('severity'))
    state = str(alert.get('state') or alert.get('status') or 'active').title()
    target = str(alert.get('target') or '-').strip() or '-'
    source = str(alert.get('source') or '-').strip() or '-'
    summary = str(alert.get('summary') or alert.get('description') or '-').strip()
    lines = [
        f'Domain: {domain_label(domain)}',
        f'Asset: {asset_name}',
        f'State: {state}',
        f'Target: {target}',
        f'Source: {source}',
        f'Summary: {summary}',
    ]
    if recommendations:
        lines.append(f'Active KAORI recommendations: {len(recommendations)}')
        top = recommendations[0]
        lines.append(f'Guidance: {str(top.get("title") or top.get("summary") or "Review Alert Intelligence")[:240]}')
    action_url = (
        f'{base_url.rstrip("/")}/intelligence/alert-intelligence?domain={domain}&asset={asset_key}'
        if base_url
        else None
    )
    return NotificationMessage(
        title=name,
        body='\n'.join(lines),
        severity=severity,
        action_url=action_url,
        action_label='Open Alert Intelligence',
    )


def _set_replay_status(delivery: NotificationDelivery, *, status: str, reason: str) -> None:
    """Stage a blocked or exhausted replay outcome; caller owns the commit."""
    delivery.status = status
    delivery.error_message = reason
    delivery.updated_at = datetime.now(UTC)


def notification_channel_summary() -> dict[str, Any]:
    channels = (
        NotificationChannel.query.filter_by(lifecycle_state='active').order_by(NotificationChannel.id.asc()).all()
    )
    enabled = [channel for channel in channels if channel.enabled]
    eligible = [channel for channel in enabled if channel.configured and channel.test_status == 'success']
    operational = [channel for channel in eligible if channel.last_delivery_status == 'success']
    delivery_failed = [channel for channel in eligible if channel.last_delivery_status == 'failed']
    validation_failed = [channel for channel in enabled if channel.test_status == 'failed']
    validation_required = [
        channel for channel in enabled if not channel.configured or channel.test_status not in {'success', 'failed'}
    ]
    # The aggregate must not hide an unhealthy enabled destination behind
    # another channel's successful historical delivery.
    if delivery_failed:
        label, tone = 'Degraded', 'warning'
    elif validation_failed:
        label, tone = 'Validation Failed', 'warning'
    elif validation_required:
        label, tone = 'Validation Required', 'warning'
    elif operational:
        label, tone = 'Operational', 'normal'
    elif eligible:
        label, tone = 'Ready', 'info'
    elif channels:
        label, tone = 'Disabled', 'unknown'
    else:
        label, tone = 'Not Configured', 'unknown'
    return {
        'label': label,
        'tone': tone,
        'total': len(channels),
        'enabled': len(enabled),
        'eligible': len(eligible),
        'operational': len(operational),
        'failed': len(delivery_failed) + len(validation_failed),
        'provider_labels': sorted({_provider_label(channel.provider_key) for channel in channels}),
    }


def notification_overview_metrics() -> dict[str, Any]:
    """Summarize committed channel lifecycle and delivery evidence, never live providers."""
    archived = NotificationChannel.query.filter_by(lifecycle_state='retired').count()
    outcome_rows = (
        db.session.query(NotificationDelivery.status, func.count(NotificationDelivery.id))
        .group_by(NotificationDelivery.status)
        .all()
    )
    outcomes = {str(status): int(count) for status, count in outcome_rows}
    for status in ('sent', 'failed', 'queued', 'skipped'):
        outcomes.setdefault(status, 0)
    recent = (
        NotificationDelivery.query.order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id.desc())
        .limit(5)
        .all()
    )
    return {
        'archived': int(archived),
        'delivery_total': sum(outcomes.values()),
        'outcomes': outcomes,
        'recent': [
            {
                'id': delivery.id,
                'channel_name': delivery.channel.name,
                'event_label': event_type_label(delivery.event_type),
                'status_label': {
                    'sent': 'Delivered',
                    'failed': 'Failed',
                    'queued': 'Queued',
                    'skipped': 'Skipped',
                }.get(delivery.status, 'Unknown'),
                'status_tone': {
                    'sent': 'normal',
                    'failed': 'warning',
                    'queued': 'info',
                    'skipped': 'unknown',
                }.get(delivery.status, 'unknown'),
                'created_at': delivery.created_at,
            }
            for delivery in recent
        ],
    }


def _channel_registry_page(
    *,
    page: int,
    per_page: int,
    search: str = '',
    provider: str = '',
    state: str = '',
    lifecycle: str = 'active',
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    query = NotificationChannel.query.filter_by(lifecycle_state=lifecycle)
    if search:
        query = query.filter(func.lower(NotificationChannel.name).contains(search.lower(), autoescape=True))
    if provider:
        query = query.filter(NotificationChannel.provider_key == provider)
    if state == 'enabled':
        query = query.filter(NotificationChannel.enabled.is_(True))
    elif state == 'disabled':
        query = query.filter(NotificationChannel.enabled.is_(False))
    query = query.order_by(NotificationChannel.name.asc(), NotificationChannel.id.asc())
    rows, pagination = paginate_query(query, page=page, per_page=per_page)
    usage_map = channel_usage_map([channel.id for channel in rows])
    return [_channel_view(channel, usage=usage_map.get(channel.id)) for channel in rows], pagination


def _filter_delivery_query(
    query: Query[NotificationDelivery],
    *,
    event_key: str = '',
    provider: str = '',
    domain: str = '',
    severity: str = '',
    status: str = '',
) -> Query[NotificationDelivery]:
    """Share the exact journal scope between pagination and delivery statistics."""
    if event_key:
        query = query.filter(NotificationDelivery.event_key == event_key)
    if provider:
        query = query.filter(NotificationDelivery.channel.has(NotificationChannel.provider_key == provider))
    if domain:
        query = query.filter(NotificationDelivery.domain == domain)
    if severity:
        query = query.filter(NotificationDelivery.severity == severity)
    if status:
        query = query.filter(NotificationDelivery.status == status)
    return query


def _delivery_statistics(query: Query[NotificationDelivery]) -> dict[str, Any]:
    """Aggregate retained committed records, without loading rows or provider credentials."""
    total, sent, failed, queued, skipped, retried, active_providers = (
        query.join(NotificationDelivery.channel)
        .with_entities(
            func.count(NotificationDelivery.id),
            func.count(case((NotificationDelivery.status == 'sent', 1))),
            func.count(case((NotificationDelivery.status == 'failed', 1))),
            func.count(case((NotificationDelivery.status == 'queued', 1))),
            func.count(case((NotificationDelivery.status == 'skipped', 1))),
            func.count(case((NotificationDelivery.attempt_count > 1, 1))),
            func.count(
                func.distinct(case((NotificationChannel.lifecycle_state == 'active', NotificationChannel.provider_key)))
            ),
        )
        .one()
    )
    resolved = sent + failed
    return {
        'total': total,
        'sent': sent,
        'failed': failed,
        'queued': queued,
        'skipped': skipped,
        'retried': retried,
        'active_providers': active_providers,
        'success_rate': round(sent * 100 / resolved, 1) if resolved else None,
    }


def _delivery_registry_page(
    *,
    page: int,
    per_page: int,
    event_key: str = '',
    provider: str = '',
    domain: str = '',
    severity: str = '',
    status: str = '',
    can_view_reports: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    query = NotificationDelivery.query
    query = _filter_delivery_query(
        query, event_key=event_key, provider=provider, domain=domain, severity=severity, status=status
    )
    query = query.order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id.desc())
    rows, pagination = paginate_query(query, page=page, per_page=per_page)
    # An exact, permissioned page-local read: no per-delivery report query.
    report_ids = (
        {report_id for row in rows if (report_id := _report_id_for_delivery(row)) is not None}
        if can_view_reports
        else set()
    )
    report_lookup = (
        {report.id: report for report in Report.query.filter(Report.id.in_(report_ids)).all()} if report_ids else {}
    )
    return [
        {
            **_delivery_view(row),
            'report_source_url': _report_source_url(row, report_lookup) if can_view_reports else None,
        }
        for row in rows
    ], pagination


def _report_id_for_delivery(delivery: NotificationDelivery) -> int | None:
    """Trust only the exact source-owned report identity from a committed delivery."""
    if delivery.event_type != 'report.generated' or delivery.asset_type != 'report':
        return None
    report_id = str(delivery.asset_key or '')
    if not report_id.isascii() or not report_id.isdecimal() or len(report_id) > 18:
        return None
    if delivery.event_key != f'report.generated:{report_id}':
        return None
    return int(report_id)


def _report_source_url(delivery: NotificationDelivery, report_lookup: dict[int, Report]) -> str | None:
    report_id = _report_id_for_delivery(delivery)
    if report_id is None or report_id not in report_lookup:
        return None
    return url_for('reports.generated_report_detail', report_id=report_id)
