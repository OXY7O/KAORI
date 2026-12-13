from __future__ import annotations

from typing import Any

from app.definitions.loader import DefinitionError, load_definition_document
from app.definitions.validation import require_list, require_mapping, require_str, string_tuple

_EVENT_CATEGORY_DEFINITION = load_definition_document(
    'platform_operations/notifications/event_categories.yaml',
    expected_kind='notification_event_categories',
)
_CATEGORY_DEFINITIONS = require_mapping(_EVENT_CATEGORY_DEFINITION.get('categories'), 'categories')
CATEGORY_LABELS = {
    str(key): require_str(require_mapping(value, f'categories.{key}'), 'label', f'categories.{key}')
    for key, value in _CATEGORY_DEFINITIONS.items()
}
CATEGORY_ICONS = {
    str(key): require_str(require_mapping(value, f'categories.{key}'), 'icon', f'categories.{key}')
    for key, value in _CATEGORY_DEFINITIONS.items()
}


_EVENT_TOKEN_OVERRIDES = {
    'api': 'API',
    'configmap': 'ConfigMap',
    'csv': 'CSV',
    'id': 'ID',
    'jit': 'JIT',
    'kaori': 'KAORI',
    'k8s': 'Kubernetes',
    'ldap': 'LDAP',
    'mfa': 'MFA',
    'oidc': 'OIDC',
    'rbac': 'RBAC',
    's3': 'S3',
    'saml': 'SAML',
    'sso': 'SSO',
    'tls': 'TLS',
    'url': 'URL',
}


def _display_event_label(value: str) -> str:
    words = []
    for token in value.replace('-', ' ').split():
        words.append(_EVENT_TOKEN_OVERRIDES.get(token.lower(), token[:1].upper() + token[1:].lower()))
    return ' '.join(words)


def event_label(event_type: str) -> str:
    """Return a human-readable label while keeping the stored event key unchanged."""
    normalized = event_type.strip()
    prefix = 'operational_activity_'
    if normalized.startswith(prefix):
        normalized = normalized[len(prefix) :]
    return _display_event_label(normalized.replace('.', ' ').replace('_', ' ').strip()) or 'Activity'


def event_category_key(event_type: str) -> str:
    """Map persisted event keys through the source-controlled category registry."""

    normalized = (event_type or '').strip().lower()
    routes = require_list(_EVENT_CATEGORY_DEFINITION.get('routes'), 'routes')
    for index, raw_route in enumerate(routes):
        route = require_mapping(raw_route, f'routes[{index}]')
        category = require_str(route, 'category', f'routes[{index}]')
        if category not in CATEGORY_LABELS:
            raise DefinitionError(f'routes[{index}] references unknown category: {category!r}.')
        exact = string_tuple(route.get('exact'), f'routes[{index}].exact')
        prefixes = string_tuple(route.get('prefixes'), f'routes[{index}].prefixes')
        if normalized in exact or any(normalized.startswith(prefix) for prefix in prefixes):
            return category
    default_category = require_str(_EVENT_CATEGORY_DEFINITION, 'default_category', 'document')
    if default_category not in CATEGORY_LABELS:
        raise DefinitionError(f'default_category references unknown category: {default_category!r}.')
    return default_category


def event_category_for_key(category_key: str) -> dict[str, str]:
    key = category_key if category_key in CATEGORY_LABELS else event_category_key('')
    return {
        'key': key,
        'label': CATEGORY_LABELS[key],
        'icon': CATEGORY_ICONS[key],
    }


def event_category(event_type: str) -> dict[str, str]:
    return event_category_for_key(event_category_key(event_type))


def activity_category_keys() -> tuple[str, ...]:
    """Return source-controlled Activity Audit category order."""
    return tuple(CATEGORY_LABELS)


def notification_center_category_keys() -> tuple[str, ...]:
    """Return explicit notification categories; catch-all Operations stays audit-only."""
    return tuple(key for key in CATEGORY_LABELS if key != 'operations')


def _string_metadata(
    metadata: dict[str, Any],
    *keys: str,
) -> str | None:
    for key in keys:
        value = metadata.get(key)
        if value is None:
            continue

        normalized = str(value).strip()
        if normalized:
            return normalized

    return None


def _apply_authentication_event_context(
    context: dict[str, Any],
    *,
    access_action: str | None,
    auth_result: str | None,
    username: str | None,
    auth_source: str | None,
) -> None:
    """Preserve Access event presentation for sign-in and security controls."""
    if access_action and access_action.startswith(('mfa_', 'bot_', 'session_', 'lockout_', 'identity_budget_')):
        # Authentication Security settings and factor evidence are not
        # sign-in events. Preserve the KAORI committed security-control
        # authority while retaining the existing Access audit category.
        control = (
            'MFA Policy'
            if access_action.startswith('mfa_policy_')
            else 'MFA Factor'
            if access_action.startswith('mfa_')
            else 'Session Security'
            if access_action.startswith('session_')
            else 'Login Protection'
            if access_action.startswith(('lockout_', 'identity_budget_'))
            else 'Bot Protection'
        )
        context.update(
            module_label='Access',
            target_type='Security Control',
            target_name=control,
            event_icon='shield-check',
            event_tone='violet',
            source_label='Authentication security',
            source_detail='KAORI committed evidence',
        )
    elif access_action in {'login', 'logout'}:
        action_is_logout = access_action == 'logout'
        result_failed = auth_result == 'failed'
        context.update(
            module_label='Access',
            target_type='User Session',
            target_name=username or 'Unauthenticated request',
            event_icon='log-out' if action_is_logout else 'log-in',
            event_tone='rose' if result_failed else 'indigo',
            source_label='Authentication provider',
            source_detail=auth_source or 'Provider not recorded',
        )
    else:
        context.update(
            module_label='Access',
            target_type='Authentication Evidence',
            target_name=username or 'Target not recorded',
            event_icon='history',
            event_tone='slate',
            source_label='Authentication evidence',
            source_detail=auth_source or 'Provider not recorded',
        )


def _append_authentication_context_items(
    context_items: list[dict[str, Any]],
    *,
    access_action: str | None,
    auth_source: str | None,
    browser: str | None,
    operating_system: str | None,
) -> None:
    """Append the existing Access event audit descriptors in order."""
    context_items.append(
        {
            'label': 'Action',
            'value': (
                _display_event_label(access_action.replace('_', ' '))
                if access_action
                and access_action.startswith(('mfa_', 'bot_', 'session_', 'lockout_', 'identity_budget_'))
                else 'Sign out'
                if access_action == 'logout'
                else 'Sign in'
            ),
            'tone': 'indigo',
        }
    )
    if auth_source:
        context_items.append(
            {
                'label': 'Provider',
                'value': auth_source,
                'tone': 'blue',
            }
        )
    client_label = ' on '.join(value for value in (browser, operating_system) if value)
    if client_label:
        context_items.append(
            {
                'label': 'Client',
                'value': client_label,
                'tone': 'amber',
            }
        )


def _apply_event_source_context(
    context: dict[str, Any],
    *,
    event_type: str,
    task_id: str | None,
    access_action: str | None,
    auth_source: str | None,
) -> None:
    """Preserve the source attribution precedence for audit and notification events."""
    if task_id:
        context['source_label'] = 'Background task'
        context['source_detail'] = f'Task {task_id}'
    elif event_type == 'authentication' and access_action in {'login', 'logout'}:
        context['source_label'] = 'Authentication provider'
        context['source_detail'] = auth_source or 'Provider not recorded'
    elif event_type.endswith('_connection_test'):
        context['source_label'] = 'Interactive test'
        context['source_detail'] = 'KAORI web action'
    elif event_type == 'kubernetes_inventory_sync':
        context['source_label'] = 'Inventory worker'
        context['source_detail'] = 'Synchronous inventory action'


def _build_event_context_items(
    context: dict[str, Any],
    *,
    event_type: str,
    access_action: str | None,
    auth_source: str | None,
    browser: str | None,
    operating_system: str | None,
    environment: str | None,
    cluster_name: str | None,
) -> list[dict[str, Any]]:
    """Project the existing ordered context descriptors for event detail surfaces."""
    context_items = [
        {
            'label': 'Module',
            'value': context['module_label'],
            'tone': 'blue',
        }
    ]

    if event_type == 'authentication':
        _append_authentication_context_items(
            context_items,
            access_action=access_action,
            auth_source=auth_source,
            browser=browser,
            operating_system=operating_system,
        )

    if environment:
        context_items.append(
            {
                'label': 'Environment',
                'value': environment,
                'tone': 'emerald' if environment.lower() == 'production' else 'amber',
            }
        )

    if cluster_name and context['target_type'] not in {'Cluster', 'Kubernetes Cluster'}:
        context_items.append(
            {
                'label': 'Cluster',
                'value': cluster_name,
                'tone': 'indigo',
            }
        )

    return context_items


def _apply_infrastructure_context(
    context: dict[str, Any],
    event_type: str,
    metadata: dict[str, Any],
    cluster_name: str | None,
    endpoint: str | None,
    instance_name: str | None,
) -> bool:
    if event_type.startswith('kubernetes_configmap_'):
        context.update(
            target_type='ConfigMap',
            target_name=_string_metadata(metadata, 'configmap_name') or 'ConfigMap',
            event_icon='file-cog',
            event_tone='violet',
        )
    elif event_type.startswith('cluster_'):
        context.update(
            module_label='Integrations',
            target_type='Cluster',
            target_name=cluster_name or 'Cluster registration',
            event_icon='server',
            event_tone='blue',
        )
    elif event_type.startswith('metrics_source_'):
        context.update(
            module_label='Integrations',
            target_type='Metrics Source',
            target_name=cluster_name or endpoint or 'Metrics Source integration',
            event_icon='activity',
            event_tone='cyan',
        )
    elif event_type.startswith('alertmanager_'):
        context.update(
            module_label='Integrations',
            target_type='Alertmanager',
            target_name=instance_name or cluster_name or endpoint or 'Alertmanager integration',
            event_icon='siren',
            event_tone='rose',
        )
    elif event_type == 'kubernetes_inventory_sync':
        context.update(
            module_label='Integrations',
            target_type='Inventory',
            target_name=cluster_name or 'All connected clusters',
            event_icon='database',
            event_tone='indigo',
        )
    elif event_type.startswith('governance_tls_secret_') or event_type.startswith('kubernetes_tls_secret_'):
        context.update(
            module_label='TLS Certificate',
            target_type='TLS Secret',
            target_name=cluster_name or _string_metadata(metadata, 'secret_name') or 'Kubernetes TLS Secret',
            event_icon='shield-check',
            event_tone='cyan',
        )
    elif event_type.startswith('kubernetes_secret_'):
        context.update(
            target_type='Kubernetes Secret',
            target_name=_string_metadata(metadata, 'secret_name', 'namespace') or 'Protected Secret',
            event_icon='key-round',
            event_tone='violet',
        )
    else:
        return False
    return True


def build_event_context(
    event_type: str,
    metadata: dict[str, Any],
    title: str,
    *,
    recorded_message: str = '',
) -> dict[str, Any]:
    cluster_name = _string_metadata(metadata, 'cluster_name', 'submitted_name')
    # Older queue receipts recorded the name in a fixed producer sentence,
    # not structured metadata. Extract only those exact event/sentence pairs.
    if not cluster_name:
        prefix = {
            'kubernetes_capability_validation_queued': 'KAORI queued full capability validation for ',
            'kubernetes_capability_validation_already_running': 'A Kubernetes validation job is already running for ',
            'kubernetes_capability_validation_enqueue_failed': 'KAORI could not queue capability validation for ',
        }.get(event_type)
        if prefix and recorded_message.startswith(prefix) and recorded_message.endswith('.'):
            candidate = recorded_message[len(prefix) : -1].strip()
            if candidate and len(candidate) <= 255 and '[REDACTED]' not in candidate:
                cluster_name = candidate
    environment = _string_metadata(metadata, 'environment', 'submitted_environment')
    endpoint = _string_metadata(metadata, 'endpoint', 'endpoint_host', 'server')
    instance_name = _string_metadata(metadata, 'instance_name', 'submitted_name')
    task_id = _string_metadata(metadata, 'task_id')
    access_action = _string_metadata(metadata, 'access_action')
    if event_type == 'authentication' and not access_action:
        access_action = {
            'User signed in': 'login',
            'Sign-in attempt failed': 'login',
            'User signed out': 'logout',
        }.get(title)
    auth_source = _string_metadata(metadata, 'authentication_provider', 'auth_source')
    auth_result = _string_metadata(metadata, 'result')
    username = _string_metadata(metadata, 'username')
    browser = _string_metadata(metadata, 'browser')
    operating_system = _string_metadata(metadata, 'operating_system')
    category = event_category(event_type)

    context: dict[str, Any] = {
        'module_label': category['label'],
        'category_key': category['key'],
        'category_label': category['label'],
        'category_icon': category['icon'],
        'target_type': 'Activity',
        'target_name': title,
        'event_icon': category['icon'],
        'event_tone': 'slate',
        'source_label': 'Administrative action',
        'source_detail': 'KAORI web runtime',
    }

    if _apply_infrastructure_context(context, event_type, metadata, cluster_name, endpoint, instance_name):
        pass
    elif event_type.startswith(('report_', 'generated_report_', 'generated_reports_')):
        report_name = _string_metadata(metadata, 'report_name')
        report_id = _string_metadata(metadata, 'report_id')
        context.update(
            module_label='Platform Operations',
            target_type='Report',
            target_name=report_name or (f'Report #{report_id}' if report_id else 'Report operation'),
            event_icon='file-text',
            event_tone='violet',
            source_label='Reports operation',
            source_detail='KAORI Reports runtime',
        )
    elif event_type == 'authentication':
        _apply_authentication_event_context(
            context,
            access_action=access_action,
            auth_result=auth_result,
            username=username,
            auth_source=auth_source,
        )
    elif event_type == 'user_preference':
        preference_name = _string_metadata(metadata, 'preference')
        context.update(
            module_label='Settings',
            target_type='User Preference',
            target_name=(preference_name or 'General Settings').replace('_', ' ').title(),
            event_icon='settings-2',
            event_tone='violet',
            source_label='Preference scope',
            source_detail='Authenticated user account',
        )
    elif event_type == 'account_security':
        security_action = _string_metadata(metadata, 'security_action')
        context.update(
            module_label='Settings',
            target_type='Account Security',
            target_name=(security_action or 'Security action').replace('_', ' ').title(),
            event_icon='key-round',
            event_tone='violet',
            source_label='Credential owner',
            source_detail=_string_metadata(metadata, 'credential_owner') or 'KAORI account',
        )
    elif event_type.startswith('kubernetes_capability_validation_'):
        context.update(
            module_label='Integrations',
            target_type='Kubernetes Cluster',
            target_name=cluster_name or 'Cluster name not recorded',
            event_icon='server',
            event_tone='violet',
        )
    elif event_type in {
        'container_orchestrator_full_validation_completed',
        'container_orchestrator_full_validation_failed',
    }:
        context.update(
            module_label='Integrations',
            target_type='Kubernetes Connection',
            target_name=instance_name or cluster_name or 'Connection name not recorded',
            event_icon='server',
            event_tone='violet',
        )
    elif event_type.startswith('automation_host_'):
        context.update(
            module_label='Platform Operations',
            target_type='Linux Host',
            target_name=_string_metadata(metadata, 'host_name') or 'Host name not recorded',
            event_icon='server',
            event_tone='violet',
            source_label='Infrastructure Automation',
            source_detail='KAORI committed inventory',
        )
    elif event_type.startswith('operational_activity_'):
        context.update(
            module_label='Platform Operations',
            target_type='Retention',
            target_name=_string_metadata(metadata, 'archive_id', 'domain') or 'Operational activity archive',
            event_icon='archive',
            event_tone='violet',
        )

    _apply_event_source_context(
        context, event_type=event_type, task_id=task_id, access_action=access_action, auth_source=auth_source
    )
    context['context_items'] = _build_event_context_items(
        context,
        event_type=event_type,
        access_action=access_action,
        auth_source=auth_source,
        browser=browser,
        operating_system=operating_system,
        environment=environment,
        cluster_name=cluster_name,
    )
    return context
