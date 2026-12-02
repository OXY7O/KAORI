"""Read-only presentation of committed Authentication Security policy modes."""

from __future__ import annotations

from app.extensions.db import db
from app.models.authentication_security import AuthenticationSecurityPolicy


def security_tab_badges(mfa_mode: str, bot_mode: str, lockout_mode: str) -> dict[str, str]:
    """Display committed policy modes, not runtime health or qualification."""
    return {
        'mfa': {
            'disabled': 'Disabled',
            'optional': 'Optional',
            'required_privileged': 'Required · Privileged',
            'required_all': 'Required · All Users',
        }.get(mfa_mode, 'Unknown'),
        'bot': {'disabled': 'Disabled', 'always': 'Always'}.get(bot_mode, 'Unknown'),
        'login-protection': {
            'disabled': 'Disabled',
            'monitor_only': 'Monitor Only',
            'enforced': 'Enforced',
        }.get(lockout_mode, 'Unknown'),
    }


def security_policy_summary(mfa_mode: str, bot_mode: str, lockout_mode: str) -> dict[str, str]:
    """Describe policy configuration, not provider health or individual enrollment."""
    badges = security_tab_badges(mfa_mode, bot_mode, lockout_mode)
    if 'Unknown' in badges.values():
        label, tone = 'Unknown Policy', 'unknown'
    elif mfa_mode != 'disabled' or bot_mode == 'always' or lockout_mode == 'enforced':
        label, tone = 'Controls Enabled', 'info'
    elif lockout_mode == 'monitor_only':
        label, tone = 'Monitoring Only', 'info'
    else:
        label, tone = 'Optional Controls Disabled', 'unknown'
    return {
        'mfa': badges['mfa'],
        'bot': badges['bot'],
        'login_protection': badges['login-protection'],
        'posture_label': label,
        'posture_tone': tone,
    }


def build_authentication_security_summary() -> dict[str, str]:
    """Read only policy modes from the existing singleton; never expose credentials."""
    row = db.session.get(AuthenticationSecurityPolicy, 1)
    return security_policy_summary(
        row.mfa_mode if row is not None else 'disabled',
        row.bot_mode if row is not None else 'disabled',
        row.lockout_mode if row is not None else 'disabled',
    )
