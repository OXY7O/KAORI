from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from flask import current_app, url_for
from sqlalchemy.exc import SQLAlchemyError

from app.common.timezone import (
    is_valid_timezone_name,
    normalize_date_format,
    normalize_locale,
    normalize_time_format,
    normalize_timezone_mode,
    normalize_timezone_name,
)
from app.extensions.db import db
from app.models import User
from app.platform_operations.notifications.feedback import OperationalDeliveryPolicy
from app.platform_operations.notifications.service import create_transient_feedback, record_operational_activity
from app.settings.general.forms import RegionalFormatForm, TimezonePreferenceForm


@dataclass(slots=True)
class GeneralSettingsActionResult:
    feedback: dict[str, Any] | None = None
    saved: bool = False
    notification_changed: bool = False


def _preference_storage_failure(
    *, tab: str, preference: str, is_htmx: bool, error: SQLAlchemyError
) -> GeneralSettingsActionResult:
    db.session.rollback()
    current_app.logger.warning('Could not confirm %s preference save (%s).', tab, type(error).__name__)
    return GeneralSettingsActionResult(
        feedback=create_transient_feedback(
            status='error',
            title=f'{preference} save not confirmed',
            message='KAORI could not confirm the save. Check the current preference before trying again.',
            action_url=url_for('settings.general', tab=tab),
            action_label='Review General Settings',
            action_icon='settings-2',
            queue_feedback=not is_htmx,
        )
    )


def save_timezone_preference(
    *,
    user: User,
    form: TimezonePreferenceForm,
    is_htmx: bool,
) -> GeneralSettingsActionResult:
    if not form.validate_on_submit():
        return GeneralSettingsActionResult(
            feedback=create_transient_feedback(
                status='error',
                title='Time zone preference not saved',
                message='Review the highlighted preference fields before saving again.',
                action_url=url_for('settings.general', tab='time-locale'),
                action_label='Review Time Zone',
                action_icon='map-pinned',
                queue_feedback=not is_htmx,
            )
        )

    timezone_mode = normalize_timezone_mode(form.timezone_mode.data)
    requested_timezone = form.browser_timezone.data if timezone_mode == 'automatic' else form.timezone.data
    if not is_valid_timezone_name(requested_timezone):
        form.timezone.errors = ['The selected or detected browser timezone is not a valid IANA timezone.']
        return GeneralSettingsActionResult(
            feedback=create_transient_feedback(
                status='error',
                title='Time zone preference not saved',
                message='Choose a valid IANA timezone before saving this preference.',
                action_url=url_for('settings.general', tab='time-locale'),
                action_label='Review Time Zone',
                action_icon='map-pinned',
                queue_feedback=not is_htmx,
            )
        )

    # Refresh under the same row lock used by automatic sync. This also makes
    # an explicit timezone assignment dirty if a concurrent sync changed it.
    try:
        db.session.refresh(user, attribute_names=['timezone_mode', 'timezone'], with_for_update=True)
        user.timezone_mode = timezone_mode
        user.timezone = normalize_timezone_name(requested_timezone)
        db.session.commit()
    except SQLAlchemyError as error:
        return _preference_storage_failure(tab='time-locale', preference='Time zone', is_htmx=is_htmx, error=error)
    feedback = record_operational_activity(
        user_id=user.id,
        event_type='user_preference',
        status='success',
        title='Time Zone Preference Saved',
        message=f'KAORI now renders time-related information for this account using {user.timezone}.',
        action_url=url_for('settings.general', tab='time-locale'),
        action_label='Open General Settings',
        action_icon='settings-2',
        metadata={
            'preference': 'timezone',
            'timezone_mode': user.timezone_mode,
            'timezone': user.timezone,
        },
        queue_feedback=not is_htmx,
        delivery_policy=OperationalDeliveryPolicy.AUDIT_ONLY,
    )
    return GeneralSettingsActionResult(
        feedback=feedback,
        saved=True,
        notification_changed=bool(feedback.get('notification_deck_visible')),
    )


def save_regional_format_preference(
    *,
    user: User,
    form: RegionalFormatForm,
    is_htmx: bool,
) -> GeneralSettingsActionResult:
    if not form.validate_on_submit():
        return GeneralSettingsActionResult(
            feedback=create_transient_feedback(
                status='error',
                title='Regional format preference not saved',
                message='Review the highlighted regional format fields before saving again.',
                action_url=url_for('settings.general', tab='regional-format'),
                action_label='Review Regional Format',
                action_icon='calendar-range',
                queue_feedback=not is_htmx,
            )
        )

    try:
        user.locale = normalize_locale(form.locale.data)
        user.date_format = normalize_date_format(form.date_format.data)
        user.time_format = normalize_time_format(form.time_format.data)
        db.session.commit()
    except SQLAlchemyError as error:
        return _preference_storage_failure(
            tab='regional-format', preference='Regional format', is_htmx=is_htmx, error=error
        )
    feedback = record_operational_activity(
        user_id=user.id,
        event_type='user_preference',
        status='success',
        title='Regional Format Preference Saved',
        message='Date, time, and locale presentation preferences are now active for this account.',
        action_url=url_for('settings.general', tab='regional-format'),
        action_label='Open General Settings',
        action_icon='settings-2',
        metadata={
            'preference': 'regional_format',
            'locale': user.locale,
            'date_format': user.date_format,
            'time_format': user.time_format,
        },
        queue_feedback=not is_htmx,
        delivery_policy=OperationalDeliveryPolicy.AUDIT_ONLY,
    )
    return GeneralSettingsActionResult(
        feedback=feedback,
        saved=True,
        notification_changed=bool(feedback.get('notification_deck_visible')),
    )


def sync_browser_timezone_preference(*, user: User, browser_timezone: str) -> tuple[str, str]:
    """Synchronize automatic browser timezone state without creating operator feedback noise."""

    if normalize_timezone_mode(user.timezone_mode) != 'automatic':
        return 'ignored', normalize_timezone_name(user.timezone)
    if not is_valid_timezone_name(browser_timezone):
        return 'invalid_timezone', normalize_timezone_name(user.timezone)
    normalized_timezone = normalize_timezone_name(browser_timezone)
    if normalized_timezone == normalize_timezone_name(user.timezone):
        return 'unchanged', normalized_timezone
    # The principal may have been loaded before a concurrent manual save.
    # Re-read persisted mode and value while holding the account row lock.
    db.session.refresh(user, attribute_names=['timezone_mode', 'timezone'], with_for_update=True)
    if normalize_timezone_mode(user.timezone_mode) != 'automatic':
        return 'ignored', normalize_timezone_name(user.timezone)
    if normalized_timezone == normalize_timezone_name(user.timezone):
        return 'unchanged', normalized_timezone
    user.timezone = normalized_timezone
    db.session.commit()
    return 'updated', normalized_timezone
