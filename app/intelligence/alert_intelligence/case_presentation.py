from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.models.alert_ops import AlertCase, AlertSilence


def _evidence_facts(evidence: dict[str, Any], *, limit: int = 4) -> list[dict[str, str]]:
    preferred = (
        ('accepted_risk_count', 'Accepted Risk Findings', 'shield-check'),
        ('affected_count', 'Affected Assets', 'boxes'),
        ('max_restart_count', 'Highest Restart Count', 'rotate-ccw'),
        ('total_restart_count', 'Total Restarts', 'activity'),
        ('max_restart_pod', 'Highest Impact Pod', 'box'),
        ('threshold_display', 'Rule Threshold', 'gauge'),
        ('observed_total_display', 'Observed Total', 'chart-no-axes-column'),
        ('max_observation_display', 'Peak Observation', 'triangle-alert'),
        ('snapshot_basis', 'Snapshot Basis', 'database'),
        ('evidence_window', 'Evidence Window', 'clock-3'),
        ('usage_percent', 'Usage', 'gauge'),
        ('current_usage_percent', 'Current Usage', 'gauge'),
    )
    rows: list[dict[str, str]] = []
    consumed: set[str] = set()
    for key, label, icon in preferred:
        value = evidence.get(key)
        if value in (None, '', [], {}):
            continue
        rows.append({'label': label, 'value': str(value), 'icon': icon})
        consumed.add(key)
        if len(rows) >= limit:
            return rows

    excluded = {
        'affected_assets',
        'cluster_id',
        'object_storage_system_id',
        'asset_key',
        'promotion_mode',
        'automation_resolution',
        'source',
        'source_type',
        'rule_key',
        'recommendation_key',
        'recommendation_count',
    }
    for key, value in evidence.items():
        if key in consumed or key in excluded or isinstance(value, (dict, list, tuple, set)):
            continue
        rendered = str(value).strip()
        if not rendered or len(rendered) > 96:
            continue
        rows.append(
            {
                'label': key.replace('_', ' ').title(),
                'value': rendered,
                'icon': 'database',
            }
        )
        if len(rows) >= limit:
            break
    return rows


def _timeline_event_icon(event_type: str) -> str:
    normalized = str(event_type or '').strip().lower()
    if 'severity_escalated' in normalized:
        return 'triangle-alert'
    if 'resolved' in normalized or 'closed' in normalized:
        return 'badge-check'
    if 'acknowledged' in normalized or 'assigned' in normalized:
        return 'user-check'
    if 'mitigat' in normalized:
        return 'wrench'
    if 'silence' in normalized:
        return 'bell-off'
    if 'routing' in normalized:
        return 'route'
    if 'notif' in normalized or 'delivery' in normalized:
        return 'send-horizontal'
    if 'source' in normalized and 'unknown' in normalized:
        return 'circle-help'
    if 'recommendation' in normalized or 'promoted' in normalized:
        return 'sparkles'
    return 'activity'


def _timeline_event_tone(event_type: str) -> str:
    normalized = str(event_type or '').strip().lower()
    if 'severity_escalated' in normalized or 'failed' in normalized:
        return 'critical'
    if any(token in normalized for token in ('unknown', 'silence', 'suppress', 'mitigat', 'overdue')):
        return 'warning'
    if any(token in normalized for token in ('resolved', 'closed', 'resumed', 'restored')):
        return 'normal'
    return 'info'


def _severity_tone(severity: str) -> str:
    return {'critical': 'critical', 'warning': 'warning', 'info': 'info'}.get(severity, 'unknown')


def _workflow_tone(state: str) -> str:
    return {
        'open': 'critical',
        'acknowledged': 'info',
        'mitigating': 'warning',
        'verification_pending': 'warning',
        'closed': 'normal',
    }.get(state, 'unknown')


def _source_state_label(case: AlertCase) -> str:
    if case.source_state == 'unknown':
        if case.source_state_reason == 'source_deleted':
            return 'Unknown · Source Deleted'
        return 'Unknown · Source Unavailable'
    return case.source_state.replace('_', ' ').title()


def _source_state_tone(state: str) -> str:
    return {'firing': 'critical', 'resolved': 'normal', 'unknown': 'warning'}.get(state, 'unknown')


def _closure_label(reason: str | None) -> str:
    return {
        'resolved': 'Resolved',
        'manual_withdrawal': 'Withdrawn',
        'source_decommissioned': 'Source Decommissioned',
        'false_positive': 'False Positive',
        'accepted_risk': 'Accepted Risk',
        'superseded': 'Superseded',
    }.get(str(reason or ''), '')


def _delivery_state(case: AlertCase, *, silence: AlertSilence | None) -> str:
    if case.routing_state == 'suppressed':
        return 'suppressed'
    if case.source_state == 'unknown':
        return 'held'
    if silence is not None:
        return 'silenced'
    if case.workflow_state == 'acknowledged' and case.acknowledgement_expires_at:
        if _as_utc(case.acknowledgement_expires_at) > datetime.now(UTC):
            return 'ack_paused'
    return 'routed'


def _delivery_label(case: AlertCase, *, silence: AlertSilence | None) -> str:
    state = _delivery_state(case, silence=silence)
    if state == 'suppressed':
        if case.routing_override_reason == 'policy_ineligible':
            return 'Suppressed · Policy'
        if case.routing_override_reason == 'source_deleted':
            return 'Suppressed · Source Deleted'
        if case.routing_override_reason == 'source_unavailable':
            return 'Held · Source Unavailable'
        if case.routing_override_reason == 'accepted_risk':
            return 'Suppressed · Accepted Risk'
        if case.routing_override_reason == 'grouping_changed':
            return 'Suppressed · Superseded'
        return 'Notifications Suppressed'
    return {
        'held': 'Held · Source Unknown',
        'silenced': 'Silenced',
        'ack_paused': 'Repeat Paused',
        'routed': 'Policy Managed',
    }.get(state, 'Policy Managed')


def _delivery_tone(case: AlertCase, *, silence: AlertSilence | None) -> str:
    state = _delivery_state(case, silence=silence)
    if state == 'suppressed' and case.routing_override_reason == 'accepted_risk':
        return 'info'
    if state == 'suppressed' and case.routing_override_reason == 'grouping_changed':
        return 'unknown'
    return {'suppressed': 'warning', 'held': 'warning', 'silenced': 'warning', 'ack_paused': 'info'}.get(state, 'info')


def _duration_label(seconds: int) -> str:
    minutes = seconds // 60
    if minutes < 60:
        return f'{minutes}m'
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f'{hours}h {minutes}m'
    days, hours = divmod(hours, 24)
    return f'{days}d {hours}h'


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
