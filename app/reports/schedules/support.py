from __future__ import annotations

from calendar import monthrange
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from app.extensions.db import db
from app.models.cluster import Cluster
from app.models.object_storage import ObjectStorageSystem
from app.models.report import ReportSchedule, ReportScheduleRun
from app.reports.catalog import REPORT_TYPE_OPTIONS
from app.reports.scope import (
    ARTIFACT_REGISTRY_INSTANCE_ASSET_TYPE,
    KUBERNETES_CLUSTER_ASSET_TYPE,
    OBJECT_STORAGE_SYSTEM_ASSET_TYPE,
    get_report_namespace_options_by_cluster,
)

DEFAULT_TIMEZONE = 'Asia/Jakarta'


def get_object_storage_system_options() -> list[dict[str, str]]:
    systems = db.session.scalars(select(ObjectStorageSystem).order_by(ObjectStorageSystem.name.asc())).all()
    return [
        {
            'value': item.id,
            'label': f'{item.name} · {item.environment or "Unspecified Environment"}',
        }
        for item in systems
    ]


def get_cluster_options() -> list[dict[str, str]]:
    clusters = db.session.scalars(select(Cluster).order_by(Cluster.name.asc())).all()
    return [{'value': item.id, 'label': item.name} for item in clusters]


def get_namespace_options_by_cluster(cluster_id: str | None = None) -> dict[str, list[str]]:
    return get_report_namespace_options_by_cluster(cluster_id) if cluster_id else {}


def get_cluster_map(cluster_ids: list[str]) -> dict[str, str]:
    if not cluster_ids:
        return {}
    clusters = db.session.scalars(select(Cluster).where(Cluster.id.in_(cluster_ids))).all()
    return {item.id: item.name for item in clusters}


def build_schedule_asset_filter_options(
    schedules: list[dict[str, Any]],
    cluster_options: list[dict[str, str]],
    object_storage_system_options: list[dict[str, str]],
    artifact_registry_options: list[dict[str, str]],
) -> list[dict[str, str]]:
    asset_options: dict[str, str] = {
        f'{KUBERNETES_CLUSTER_ASSET_TYPE}:{item["value"]}': f'Kubernetes · {item["label"]}' for item in cluster_options
    }
    asset_options.update(
        {
            f'{OBJECT_STORAGE_SYSTEM_ASSET_TYPE}:{item["value"]}': f'Object Storage · {item["label"]}'
            for item in object_storage_system_options
        }
    )
    asset_options.update(
        {
            f'{ARTIFACT_REGISTRY_INSTANCE_ASSET_TYPE}:{item["value"]}': f'Artifact Registry · {item["label"]}'
            for item in artifact_registry_options
        }
    )
    for schedule in schedules:
        key = str(schedule.get('scope_asset_filter_key') or '')
        if key and key not in asset_options:
            asset_options[key] = f'{schedule["scope_label"]} · {schedule["scope"]}'
    return [
        {'value': '', 'label': 'All Infrastructure Assets'},
        *[
            {'value': value, 'label': label}
            for value, label in sorted(asset_options.items(), key=lambda item: item[1].casefold())
        ],
    ]


def build_run_filter_options(
    schedules: list[dict[str, Any]],
    run_period_options: list[dict[str, str]],
) -> dict[str, list[dict[str, str]]]:
    return {
        'schedules': [
            {'value': '', 'label': 'All Schedules'},
            *[
                {'value': str(item['id']), 'label': str(item['name'])}
                for item in sorted(schedules, key=lambda row: str(row['name']).casefold())
            ],
        ],
        'triggers': [
            {'value': '', 'label': 'All Triggers'},
            {'value': 'scheduler', 'label': 'Scheduler'},
            {'value': 'manual', 'label': 'Manual'},
        ],
        'statuses': [
            {'value': '', 'label': 'All Results'},
            {'value': 'queued', 'label': 'Queued'},
            {'value': 'started', 'label': 'Started'},
            {'value': 'success', 'label': 'Success'},
            {'value': 'failed', 'label': 'Failed'},
        ],
        'periods': list(run_period_options),
    }


def get_schedule_context_map(schedule_ids: list[int]) -> dict[int, dict[str, str]]:
    if not schedule_ids:
        return {}
    schedules = db.session.scalars(select(ReportSchedule).where(ReportSchedule.id.in_(schedule_ids))).all()
    report_icons = {str(item['value']): str(item.get('icon') or 'calendar-clock') for item in REPORT_TYPE_OPTIONS}
    return {
        item.id: {
            'name': item.name,
            'icon': report_icons.get(str(item.report_type), 'calendar-clock'),
        }
        for item in schedules
    }


def get_default_timezone() -> str:
    from app.reports.domain_policy import get_report_domain_policy

    return get_report_domain_policy()['schedule_timezone']


def is_valid_run_time(value: str) -> bool:
    try:
        parse_run_time(value)
        return True
    except ValueError:
        return False


def parse_run_time(value: str) -> tuple[int, int]:
    hour_raw, minute_raw = value.split(':', maxsplit=1)
    hour = int(hour_raw)
    minute = int(minute_raw)
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise ValueError('Invalid run time')
    return hour, minute


def parse_optional_int(value: Any) -> int | None:
    if value in [None, '']:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_valid_timezone(value: str) -> bool:
    try:
        ZoneInfo(value)
        return True
    except ZoneInfoNotFoundError:
        return False


def get_timezone(value: str) -> ZoneInfo:
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError:
        return ZoneInfo(DEFAULT_TIMEZONE)


def ensure_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def format_datetime(value: datetime | None, timezone: str) -> str:
    if value is None:
        return 'Never'
    return value.astimezone(get_timezone(timezone)).strftime('%Y-%m-%d %H:%M %Z')


def get_default_sections(report_type: str) -> list[str]:
    for item in REPORT_TYPE_OPTIONS:
        if item['value'] == report_type:
            return list(item['default_sections'])
    return list(REPORT_TYPE_OPTIONS[0]['default_sections'])


def get_default_sections_by_report_type() -> dict[str, list[str]]:
    return {item['value']: list(item['default_sections']) for item in REPORT_TYPE_OPTIONS}


def get_delivery_channel_options() -> list[dict[str, Any]]:
    from app.reports.notifications import get_report_notification_channel_options

    by_channel: dict[int, dict[str, Any]] = {}
    supported_domains = sorted({str(item.get('domain') or 'kubernetes') for item in REPORT_TYPE_OPTIONS})
    for domain in supported_domains:
        for option in get_report_notification_channel_options(domain=domain):
            channel_id = int(option['channel_id'])
            existing = by_channel.setdefault(
                channel_id,
                {**option, 'domains': [], 'selectable': False},
            )
            if bool(option.get('supports_domain')):
                existing['domains'].append(domain)
            existing['selectable'] = bool(existing['selectable'] or option.get('selectable'))
    return list(by_channel.values())


def get_section_options_by_report_type(section_options: list[dict[str, str]]) -> dict[str, list[dict[str, str]]]:
    section_map = {item['value']: item for item in section_options}
    return {
        item['value']: [section_map[section] for section in item['default_sections'] if section in section_map]
        for item in REPORT_TYPE_OPTIONS
    }


def build_schedule_evidence_snapshot(schedule: ReportSchedule) -> dict[str, Any]:
    return {
        'name': schedule.name,
        'report_type': schedule.report_type,
        'report_domain': schedule.report_domain,
        'scope_asset_type': schedule.scope_asset_type,
        'scope_asset_id': schedule.scope_asset_id or schedule.cluster_id,
        'scope_asset_label': schedule.scope_asset_label_snapshot,
        'namespace': schedule.namespace,
        'period': schedule.period,
        'output_format': schedule.output_format,
        'sections': schedule.sections_as_list(),
        'cadence': schedule.cadence,
        'run_time': schedule.run_time,
        'day_of_week': schedule.day_of_week,
        'day_of_month': schedule.day_of_month,
        'timezone': schedule.timezone,
        'notification_channel_ids': schedule.notification_channel_ids_as_list(),
    }


def get_run_delivery_channel_ids(run: ReportScheduleRun, schedule: ReportSchedule | None) -> list[int]:
    """Use accepted per-run delivery intent, not later changes to the schedule."""
    snapshot = run.schedule_snapshot if isinstance(run.schedule_snapshot, dict) else {}
    stored = snapshot.get('notification_channel_ids')
    if isinstance(stored, list):
        return list(dict.fromkeys(int(item) for item in stored if str(item).isdigit() and int(item) > 0))
    return schedule.notification_channel_ids_as_list() if schedule is not None else []


def calculate_next_run_at(
    schedule: ReportSchedule,
    *,
    base: datetime | None = None,
) -> datetime:
    base_utc = ensure_utc(base or datetime.now(UTC))
    tz = get_timezone(schedule.timezone)
    local_base = base_utc.astimezone(tz)
    run_hour, run_minute = parse_run_time(schedule.run_time)
    target_time = time(hour=run_hour, minute=run_minute)

    if schedule.cadence == 'daily':
        candidate = datetime.combine(local_base.date(), target_time, tzinfo=tz)
        if candidate <= local_base:
            candidate += timedelta(days=1)
        return candidate.astimezone(UTC)

    if schedule.cadence == 'weekly':
        target_weekday = schedule.day_of_week if schedule.day_of_week is not None else 0
        days_ahead = (target_weekday - local_base.weekday()) % 7
        candidate = datetime.combine(local_base.date(), target_time, tzinfo=tz) + timedelta(days=days_ahead)
        if candidate <= local_base:
            candidate += timedelta(days=7)
        return candidate.astimezone(UTC)

    target_day = schedule.day_of_month or 1
    year = local_base.year
    month = local_base.month
    day = min(target_day, monthrange(year, month)[1])
    candidate = datetime.combine(local_base.replace(day=day).date(), target_time, tzinfo=tz)
    if candidate <= local_base:
        month += 1
        if month > 12:
            month = 1
            year += 1
        day = min(target_day, monthrange(year, month)[1])
        candidate = datetime(year, month, day, run_hour, run_minute, tzinfo=tz)
    return candidate.astimezone(UTC)
