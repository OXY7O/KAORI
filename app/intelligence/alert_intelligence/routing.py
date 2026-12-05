from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.extensions.db import db
from app.integrations.delivery.notification_channels.catalog import domain_event_allowed
from app.integrations.delivery.notification_channels.providers import get_notification_provider
from app.intelligence.alert_intelligence.routing_mode import (
    CHANNEL_DEFAULTS,
    DELIVERY_DISABLED,
    effective_routing_mode,
)
from app.models.alert_ops import AlertCase, AlertRoutingPolicy
from app.models.integration import IntegrationInstance
from app.models.notification_channel import NotificationChannel

KAORI_ALERT_SOURCE_TYPE = 'recommendation'
_DEFAULT_REPEAT_BY_SEVERITY = {'critical': 5, 'warning': 60, 'info': 240, 'unknown': 60}
_DEFAULT_ACK_TIMEOUT_BY_SEVERITY = {'critical': 15, 'warning': 60, 'info': 240, 'unknown': 60}


@dataclass(frozen=True, slots=True)
class RoutingPolicyConfig:
    name: str
    enabled: bool
    domains: list[str]
    severities: list[str]
    source_types: list[str]
    channel_ids: list[int]
    repeat_interval_minutes: int
    acknowledgement_timeout_minutes: int
    send_resolved: bool
    matchers: dict[str, str]


@dataclass(frozen=True, slots=True)
class FiringRoute:
    policy_id: int | None
    channel_id: int
    repeat_interval_minutes: int
    send_resolved: bool

    @property
    def route_key(self) -> str:
        return f'policy-{self.policy_id}' if self.policy_id is not None else 'default'


def is_provider_origin_policy(policy: AlertRoutingPolicy) -> bool:
    """Provider policies require their own exact-scope authoring contract."""
    return 'provider_alert' in (policy.source_types_json or []) or 'secrets_pki' in (policy.domains_json or [])


def routing_policy_rows() -> list[dict[str, Any]]:
    channels = {row.id: row for row in NotificationChannel.query.all()}
    return [
        {
            'id': policy.id,
            'name': policy.name,
            'enabled': policy.enabled,
            'domains': list(policy.domains_json or []),
            'severities': list(policy.severities_json or []),
            'source_types': list(policy.source_types_json or [KAORI_ALERT_SOURCE_TYPE]),
            'matchers': dict(policy.matchers_json or {}),
            'repeat_interval_minutes': policy.repeat_interval_minutes,
            'acknowledgement_timeout_minutes': policy.acknowledgement_timeout_minutes,
            'send_resolved': policy.send_resolved,
            'channels': [
                {
                    'id': channel_id,
                    'name': channels[channel_id].name,
                    'provider': _provider_label(channels[channel_id].provider_key),
                }
                for channel_id in (policy.channel_ids_json or [])
                if channel_id in channels
            ],
        }
        for policy in AlertRoutingPolicy.query.order_by(AlertRoutingPolicy.name.asc()).all()
        if not is_provider_origin_policy(policy)
    ]


def notification_channel_options() -> list[dict[str, Any]]:
    rows = NotificationChannel.query.order_by(NotificationChannel.name.asc(), NotificationChannel.id.asc()).all()
    result: list[dict[str, Any]] = []
    for channel in rows:
        if 'secrets_pki' in (channel.domains or []):
            continue
        provider = get_notification_provider(channel.provider_key)
        result.append(
            {
                'id': channel.id,
                'name': channel.name,
                'provider_key': channel.provider_key,
                'provider': _provider_label(channel.provider_key),
                'icon': provider.icon if provider is not None else 'send',
                'destination': channel.destination or '-',
                'status': channel.display_status,
                'eligible': bool(channel.enabled and channel.configured and channel.test_status == 'success'),
                'registry_eligible': bool(
                    channel.enabled
                    and channel.configured
                    and channel.test_status == 'success'
                    and 'registry' in (channel.domains or [])
                    and (
                        'alert_ops.firing' in (channel.event_types or [])
                        or 'alert_intelligence.active_alert' in (channel.event_types or [])
                    )
                ),
            }
        )
    return result


def _route_channel_eligible(channel: NotificationChannel, *, registry_scoped: bool) -> bool:
    if 'secrets_pki' in (channel.domains or []):
        return False
    if not (channel.enabled and channel.configured and channel.test_status == 'success'):
        return False
    if registry_scoped:
        event_types = channel.event_types or []
        if 'registry' not in (channel.domains or []) or not (
            'alert_ops.firing' in event_types or 'alert_intelligence.active_alert' in event_types
        ):
            return False
    return True


def upsert_routing_policy(
    *,
    policy_id: int | None,
    config: RoutingPolicyConfig,
    actor_user_id: int | None,
) -> AlertRoutingPolicy:
    normalized_name = str(config.name or '').strip()
    if not normalized_name:
        raise ValueError('Routing policy name is required.')
    normalized_domains = sorted(
        {value for value in config.domains if value in {'kubernetes', 'object_storage', 'registry'}}
    )
    if 'registry' in normalized_domains and len(normalized_domains) != 1:
        raise ValueError('Registry AlertCases require a dedicated domain routing policy.')
    normalized_severities = sorted(
        {value for value in config.severities if value in {'critical', 'warning', 'info', 'unknown'}}
    )
    if not normalized_domains:
        raise ValueError('Select at least one Intelligence domain.')
    if not normalized_severities:
        raise ValueError('Select at least one severity.')

    # KAORI Alert Management currently owns recommendation-origin cases only.
    # Keep source_types_json in the schema so external alert ingestion can be enabled later without a migration.
    normalized_source_types = [KAORI_ALERT_SOURCE_TYPE]
    valid_channels = {
        row.id
        for row in NotificationChannel.query.filter(NotificationChannel.id.in_(config.channel_ids)).all()
        if _route_channel_eligible(row, registry_scoped='registry' in normalized_domains)
    }
    if 'registry' in normalized_domains and set(config.channel_ids) != valid_channels:
        raise ValueError('Select only validated Registry-scoped alert channels.')
    if not valid_channels:
        raise ValueError('Select at least one validated Notification Channel.')
    interval = max(5, min(int(config.repeat_interval_minutes or 60), 1440))
    ack_timeout = max(5, min(int(config.acknowledgement_timeout_minutes or 60), 10080))
    row = (
        None
        if policy_id is None
        else db.session.get(AlertRoutingPolicy, policy_id, populate_existing=True, with_for_update=True)
    )
    if row is not None and is_provider_origin_policy(row):
        raise ValueError('Provider routing requires its authorized instance workspace.')
    if row is None:
        row = AlertRoutingPolicy()
        row.created_by_user_id = actor_user_id
    row.name = normalized_name[:160]
    row.enabled = bool(config.enabled)
    row.domains_json = normalized_domains
    row.severities_json = normalized_severities
    row.source_types_json = normalized_source_types
    row.channel_ids_json = sorted(valid_channels)
    row.repeat_interval_minutes = interval
    row.acknowledgement_timeout_minutes = ack_timeout
    row.send_resolved = bool(config.send_resolved)
    row.matchers_json = {
        str(key): str(value) for key, value in config.matchers.items() if str(key).strip() and str(value).strip()
    }
    row.updated_by_user_id = actor_user_id
    return row


def registry_case_route_eligible(case: AlertCase) -> bool:
    """Fail closed for stale/foreign Registry identities before external delivery."""
    if case.domain != 'registry':
        return True
    key = str(getattr(case, 'asset_key', '') or '')
    if len(key) > 18 or not key.isascii() or not key.isdecimal() or int(key) <= 0:
        return False
    integration = db.session.get(IntegrationInstance, int(key))
    return bool(
        integration is not None
        and integration.integration_type == 'registry'
        and integration.enabled
        and integration.lifecycle_status == 'active'
        and integration.readiness_status in {'ready', 'degraded'}
    )


def matching_routing_policies(case: AlertCase) -> list[AlertRoutingPolicy]:
    if case.domain == 'authentication':
        return []
    if case.source_type != KAORI_ALERT_SOURCE_TYPE or not registry_case_route_eligible(case):
        return []
    policies = AlertRoutingPolicy.query.filter_by(enabled=True).order_by(AlertRoutingPolicy.id.asc()).all()
    return [policy for policy in policies if _policy_matches(policy, case)]


def firing_routes(case: AlertCase) -> list[FiringRoute]:
    """Return independent route/channel schedules; never collapse cadence across channels."""
    if case.domain == 'authentication' or case.source_type != KAORI_ALERT_SOURCE_TYPE:
        return []
    if case.source_state != 'firing' or case.routing_state != 'enabled':
        return []
    if case.domain == 'registry' and not registry_case_route_eligible(case):
        return []
    mode = effective_routing_mode()
    if mode == DELIVERY_DISABLED:
        return []
    policies = matching_routing_policies(case)
    if policies:
        routes: list[FiringRoute] = []
        for policy in policies:
            repeat = max(int(policy.repeat_interval_minutes or 60), 5)
            routes.extend(
                FiringRoute(
                    policy_id=policy.id,
                    channel_id=int(channel_id),
                    repeat_interval_minutes=repeat,
                    send_resolved=bool(policy.send_resolved),
                )
                for channel_id in (policy.channel_ids_json or [])
                if case.domain != 'registry' or _registry_policy_channel_eligible(channel_id)
            )
        return routes

    if case.domain == 'registry' or mode != CHANNEL_DEFAULTS:
        return []  # Explicit-policy-only scopes never default-broadcast.

    # Channel defaults apply only when no explicit governed policy owns this
    # domain. A configured rule that does not match severity/matchers must not
    # silently widen to an ungoverned broadcast.
    governed = AlertRoutingPolicy.query.filter(AlertRoutingPolicy.domains_json.is_not(None)).all()
    if any(case.domain in (policy.domains_json or []) for policy in governed):
        return []

    repeat = _DEFAULT_REPEAT_BY_SEVERITY.get(case.severity, 60)
    channels = NotificationChannel.query.filter_by(enabled=True).order_by(NotificationChannel.id.asc()).all()
    return [
        FiringRoute(policy_id=None, channel_id=row.id, repeat_interval_minutes=repeat, send_resolved=True)
        for row in channels
        if row.configured
        and row.test_status == 'success'
        and case.domain in (row.domains or [])
        and (
            'alert_ops.firing' in (row.event_types or [])
            or 'alert_intelligence.active_alert' in (row.event_types or [])
        )
    ]


def _registry_policy_channel_eligible(channel_id: int) -> bool:
    channel = db.session.get(NotificationChannel, channel_id)
    return bool(
        channel is not None
        and channel.enabled
        and channel.configured
        and channel.test_status == 'success'
        and 'registry' in (channel.domains or [])
        and (
            'alert_ops.firing' in (channel.event_types or [])
            or 'alert_intelligence.active_alert' in (channel.event_types or [])
        )
    )


def acknowledgement_timeout_for_case(case: AlertCase) -> int:
    policies = matching_routing_policies(case)
    if policies:
        return min(max(int(policy.acknowledgement_timeout_minutes or 60), 5) for policy in policies)
    return _DEFAULT_ACK_TIMEOUT_BY_SEVERITY.get(case.severity, 60)


def policy_allows_resolved(case: AlertCase, channel_id: int) -> bool:
    if case.domain == 'authentication' or case.source_type != KAORI_ALERT_SOURCE_TYPE:
        return False
    if case.domain == 'registry' and not registry_case_route_eligible(case):
        return False
    mode = effective_routing_mode()
    if mode == DELIVERY_DISABLED:
        return False
    policies = matching_routing_policies(case)
    if case.domain == 'registry' or mode != CHANNEL_DEFAULTS:
        return any(
            policy.send_resolved and channel_id in (policy.channel_ids_json or []) for policy in policies
        )  # No legacy default for Registry.
    if not policies:
        # Default delivery is valid only where no matching domain policy was
        # ever configured; do not retroactively authorize resolved delivery.
        governed = AlertRoutingPolicy.query.all()
        return not any(case.domain in (policy.domains_json or []) for policy in governed)
    return any(policy.send_resolved and channel_id in (policy.channel_ids_json or []) for policy in policies)


def _policy_matches(policy: AlertRoutingPolicy, case: AlertCase) -> bool:
    if case.domain not in (policy.domains_json or []):
        return False
    if case.severity not in (policy.severities_json or []):
        return False
    source_types = policy.source_types_json or [KAORI_ALERT_SOURCE_TYPE]
    if case.source_type not in source_types:
        return False
    if case.domain == 'registry' and (
        not domain_event_allowed('registry', 'alert_ops.firing')
        or not any(_registry_policy_channel_eligible(channel_id) for channel_id in (policy.channel_ids_json or []))
    ):
        return False
    labels = case.labels_json or {}
    for key, expected in (policy.matchers_json or {}).items():
        if str(labels.get(key) or '') != str(expected):
            return False
    return True


def _provider_label(provider_key: str) -> str:
    return {
        'telegram': 'Telegram',
        'email': 'Email',
        'microsoft_teams': 'Microsoft Teams',
    }.get(provider_key, provider_key.replace('_', ' ').title())
