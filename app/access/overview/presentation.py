from __future__ import annotations

from typing import Any

from flask_login import current_user

from app.access.activity_audit.service import get_activity_audit_summary
from app.access.authentication_security.presentation import build_authentication_security_summary
from app.access.permissions.service import build_permission_registry_summary
from app.access.roles.presentation import build_roles_overview_summary
from app.access.users.access_summary import build_identity_provider_summary, build_user_access_summary


def _can(permission: str) -> bool:
    checker = getattr(current_user, 'has_permission', None)
    return bool(callable(checker) and checker(permission))


def _aggregate_access_posture(tones: list[str]) -> tuple[str, str]:
    """Respect KAORI severity precedence without treating optional/unknown scope as healthy."""

    if 'critical' in tones:
        return 'Critical Review', 'critical'
    if 'warning' in tones:
        return 'Review Required', 'warning'
    if 'info' in tones:
        return 'Informational', 'info'
    if not tones or 'unknown' in tones:
        return 'Limited Evidence', 'unknown'
    return 'Current', 'normal'


def _user_supporting_text(summary: dict[str, Any]) -> str:
    if not summary['active']:
        return 'No active user account is available; review account lifecycle before relying on Access controls.'
    if not summary['active_super_admins']:
        return 'No active break-glass super admin is available; restore protected administrative authority.'
    if summary['access_review']:
        return (
            f'{summary["access_review"]} account admission issue(s) require review across RBAC, '
            'external identity, or emergency-access state.'
        )
    total = summary['total']
    admin_count = summary['active_super_admins']
    account_suffix = '' if total == 1 else 's'
    admin_suffix = '' if admin_count == 1 else 's'
    return f'{total} account{account_suffix} · {admin_count} active Local DB break-glass admin{admin_suffix}.'


def _identity_provider_supporting_text(summary: dict[str, Any]) -> str:
    if not summary['total']:
        return 'External providers are optional while local authentication remains sufficient.'
    if summary['enabled_incomplete']:
        return f'{summary["enabled_incomplete"]} enabled provider(s) have incomplete connection configuration.'
    if summary['jit_policy_review']:
        return f'{summary["jit_policy_review"]} enabled JIT provider(s) need default-role or admission-policy review.'
    if summary['enabled']:
        return 'Enabled: stored setup and admission complete.'
    return 'Providers are stored but disabled; enable them only after configuration and admission policy are ready.'


def _role_supporting_text(summary: dict[str, Any]) -> str:
    if not summary['active_roles']:
        return 'No active role is available; role-based authorization cannot grant access.'
    if summary['baseline_drift_count']:
        return f'{summary["baseline_drift_count"]} protected role baseline finding(s) require explicit RBAC convergence review.'
    if summary['inactive_assigned_users']:
        return (
            f'{summary["inactive_assigned_users"]} user assignment(s) point to inactive roles '
            'and therefore fail closed.'
        )
    return 'Protected defaults aligned; delegation capped.'


def _permission_supporting_text(summary: dict[str, Any]) -> str:
    if summary['drift_count']:
        return (
            f'{summary["drift_count"]} permission contract(s) differ from the code-owned registry; '
            'run the explicit RBAC convergence workflow after review.'
        )
    return (
        f'{summary["role_mappings"]} role-permission mapping(s); '
        f'{summary["unused_contracts"]} canonical permission contract(s) currently unassigned.'
    )


def _activity_supporting_text(summary: dict[str, Any]) -> str:
    if summary['attention_24h']:
        return (
            f'{summary["attention_24h"]} warning/error event(s) in the Notification-backed Activity Register '
            'during the last 24 hours.'
        )
    return (
        'No warning/error events in the Notification-backed Activity Register during the last 24 hours; '
        'other administrative evidence sources remain separate.'
    )


def build_access_overview() -> dict[str, Any]:
    """Compose read-only Access posture from domain-owned summary contracts.

    User, identity-provider, authentication-security, RBAC, permission-registry, and Activity Audit
    workspaces remain authoritative for both detailed evidence and mutations.
    This page only projects their permission-scoped summaries.
    """

    workspaces: list[dict[str, Any]] = []
    boundaries: list[dict[str, Any]] = []

    if _can('users.view'):
        users = build_user_access_summary()
        workspaces.append(
            {
                'key': 'users',
                'label': 'Users',
                'description': 'User lifecycle, source, activation, and roles.',
                'icon': 'users-round',
                'status_label': users['posture_label'],
                'status_tone': users['posture_tone'],
                'metrics': (
                    ('users-round', 'Active Users', users['active'], 'Active Users'),
                    ('contact-round', 'External Users', users['external'], 'External Users'),
                    ('shield-check', 'Super Admins', users['active_super_admins'], 'Local Super Admins'),
                ),
                'supporting_text': _user_supporting_text(users),
                'boundary_label': 'Account lifecycle authority',
                'action_endpoint': 'users.index',
                'action_label': 'Open Users',
            }
        )
        boundaries.append(
            {
                'title': 'Identity Lifecycle',
                'icon': 'users-round',
                'description': 'Users owns state, roles and break-glass authority.',
                'status_label': users['posture_label'],
                'status_tone': users['posture_tone'],
            }
        )

    if _can('identity_providers.view'):
        providers = build_identity_provider_summary()
        workspaces.append(
            {
                'key': 'identity-providers',
                'label': 'Identity Providers',
                'description': 'LDAP and SSO configuration with external identity projection.',
                'icon': 'fingerprint',
                'status_label': providers['posture_label'],
                'status_tone': providers['posture_tone'],
                'metrics': (
                    ('badge-check', 'Enabled', providers['enabled'], 'Enabled'),
                    ('settings-2', 'Configured', providers['configured'], 'Configured'),
                    ('link', 'Identity Links', providers['identity_links'], 'Identity Links'),
                ),
                'supporting_text': _identity_provider_supporting_text(providers),
                'boundary_label': 'Authentication source authority',
                'action_endpoint': 'identity_providers.index',
                'action_label': 'Open Identity Providers',
            }
        )
        boundaries.append(
            {
                'title': 'Authentication Sources',
                'icon': 'fingerprint',
                'description': ('Identity Providers governs external sign-in and admission.'),
                'status_label': providers['posture_label'],
                'status_tone': providers['posture_tone'],
            }
        )

        security = build_authentication_security_summary()
        workspaces.append(
            {
                'key': 'authentication-security',
                'label': 'Authentication Security',
                'description': 'Authentication, session, and access protection policies.',
                'icon': 'shield-check',
                'status_label': security['posture_label'],
                'status_tone': security['posture_tone'],
                'metrics': (
                    ('shield-check', 'MFA', security['mfa'], 'Multi-Factor Authentication'),
                    ('bot', 'Bot Protection', security['bot'], 'Bot Protection'),
                    ('shield-alert', 'Login Protection', security['login_protection'], 'Login Protection'),
                ),
                'supporting_text': 'Committed policy modes; session admission remains server-owned.',
                'boundary_label': 'Authentication policy authority',
                'action_endpoint': 'access.authentication_security.index',
                'action_label': 'Open Authentication Security',
            }
        )

    if _can('roles.view'):
        role_summary = build_roles_overview_summary()
        permission_summary = build_permission_registry_summary()
        workspaces.extend(
            [
                {
                    'key': 'roles',
                    'label': 'Roles',
                    'description': 'Protected defaults and custom authorization role management.',
                    'icon': 'badge-check',
                    'status_label': role_summary['posture_label'],
                    'status_tone': role_summary['posture_tone'],
                    'metrics': (
                        ('badge-check', 'Active Roles', role_summary['active_roles'], 'Active Roles'),
                        ('shield', 'System Roles', role_summary['system_roles'], 'System Roles'),
                        ('badge-plus', 'Custom Roles', role_summary['custom_roles'], 'Custom Roles'),
                    ),
                    'supporting_text': _role_supporting_text(role_summary),
                    'boundary_label': 'Authorization role authority',
                    'action_endpoint': 'access.roles.index',
                    'action_label': 'Open Roles',
                },
                {
                    'key': 'permissions',
                    'label': 'Permissions',
                    'description': 'Code-owned permission contracts, registry alignment, and role coverage.',
                    'icon': 'key-round',
                    'status_label': permission_summary['posture_label'],
                    'status_tone': permission_summary['posture_tone'],
                    'metrics': (
                        ('key-round', 'Permissions', permission_summary['canonical_permissions'], 'Permissions'),
                        ('blocks', 'Modules', permission_summary['control_modules'], 'Modules'),
                        ('triangle-alert', 'Drift', permission_summary['drift_count'], 'Drift'),
                    ),
                    'supporting_text': _permission_supporting_text(permission_summary),
                    'boundary_label': 'Code-owned permission registry',
                    'action_endpoint': 'access.permissions.index',
                    'action_label': 'Open Permissions',
                },
            ]
        )
        authorization_review = bool(
            role_summary['posture_tone'] == 'warning' or permission_summary['posture_tone'] == 'warning'
        )
        boundaries.append(
            {
                'title': 'Authorization Policy',
                'icon': 'key-round',
                'description': ('Code RBAC; inactive roles deny access.'),
                'status_label': 'Review Required' if authorization_review else 'Current',
                'status_tone': 'warning' if authorization_review else 'normal',
            }
        )

    if _can('activity_audit.view'):
        activity = get_activity_audit_summary()
        workspaces.append(
            {
                'key': 'activity-audit',
                'label': 'Activity Audit',
                'description': (
                    'Notification-backed administrative and authentication activity; other sources remain separate.'
                ),
                'icon': 'history',
                'status_label': activity['posture_label'],
                'status_tone': activity['posture_tone'],
                'metrics': (
                    ('history', 'Events · 24H', activity['events_24h'], 'Events · 24H'),
                    ('triangle-alert', 'Attention · 24H', activity['attention_24h'], 'Attention · 24H'),
                    ('users-round', 'Actors · 24H', activity['actors_24h'], 'Actors · 24H'),
                ),
                'supporting_text': _activity_supporting_text(activity),
                'boundary_label': 'Administrative evidence',
                'action_endpoint': 'access.activity_audit.index',
                'action_label': 'Open Activity Audit',
            }
        )
        boundaries.append(
            {
                'title': 'Audit Evidence',
                'icon': 'history',
                'description': ('Audit actor snapshots; other sources stay gated.'),
                'status_label': activity['posture_label'],
                'status_tone': activity['posture_tone'],
            }
        )

    workspace_count = len(workspaces)
    critical_workspace_count = sum(1 for workspace in workspaces if workspace['status_tone'] == 'critical')
    warning_workspace_count = sum(1 for workspace in workspaces if workspace['status_tone'] == 'warning')
    unknown_workspace_count = sum(1 for workspace in workspaces if workspace['status_tone'] == 'unknown')
    attention_workspace_count = warning_workspace_count + critical_workspace_count

    overall_status_label, overall_status_tone = _aggregate_access_posture(
        [workspace['status_tone'] for workspace in workspaces]
    )

    return {
        'workspace_count': workspace_count,
        'attention_workspace_count': attention_workspace_count,
        'unknown_workspace_count': unknown_workspace_count,
        'overall_status_label': overall_status_label,
        'overall_status_tone': overall_status_tone,
        'hero_metrics': (
            {
                'icon': 'blocks',
                'label': 'Workspaces',
                'value': workspace_count,
                'description': 'Visible access domains',
            },
            {
                'icon': 'triangle-alert',
                'label': 'Review',
                'value': attention_workspace_count,
                'description': 'Domains needing review',
            },
        ),
        'workspaces': workspaces,
        'boundaries': boundaries,
    }
