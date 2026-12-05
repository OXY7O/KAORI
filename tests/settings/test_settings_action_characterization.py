from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from flask import Flask, session

from app.access.authentication.session_lifecycle import SessionPolicy
from app.models import User
from app.settings.account import actions as account_actions
from app.settings.general import actions as general_actions


class Field:
    def __init__(self, data: str) -> None:
        self.data = data
        self.errors: list[str] = []


class TimezoneFormStub:
    def __init__(
        self,
        *,
        timezone_mode: str = 'automatic',
        timezone: str = 'UTC',
        browser_timezone: str = 'Asia/Jakarta',
        valid: bool = True,
    ) -> None:
        self.timezone_mode = Field(timezone_mode)
        self.timezone = Field(timezone)
        self.browser_timezone = Field(browser_timezone)
        self._valid = valid

    def validate_on_submit(self) -> bool:
        return self._valid


class RegionalFormStub:
    def __init__(
        self,
        *,
        locale: str = 'id-ID',
        date_format: str = 'day_month_numeric',
        time_format: str = '24h',
        valid: bool = True,
    ) -> None:
        self.locale = Field(locale)
        self.date_format = Field(date_format)
        self.time_format = Field(time_format)
        self._valid = valid

    def validate_on_submit(self) -> bool:
        return self._valid


class PasswordFormStub:
    def __init__(self, *, current_password: str, new_password: str, valid: bool = True) -> None:
        self.current_password = Field(current_password)
        self.new_password = Field(new_password)
        self._valid = valid

    def validate(self) -> bool:
        return self._valid


class UserStub:
    def __init__(self, *, password: str = 'CurrentPassphrase123!') -> None:
        self.id = 41
        self.password = password
        self.auth_session_version = 7

    def check_password(self, value: str) -> bool:
        return value == self.password

    def set_password(self, value: str) -> None:
        self.password = value
        self.auth_session_version += 1


def _feedback(**_kwargs: Any) -> dict[str, bool]:
    return {'notification_deck_visible': False}


def _wire_general_action_dependencies(monkeypatch: pytest.MonkeyPatch, commits: list[str]) -> Mock:
    store = Mock()
    store.commit.side_effect = lambda: commits.append('commit')
    monkeypatch.setattr(general_actions, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(general_actions, 'url_for', lambda *_args, **_kwargs: '/settings/general')
    monkeypatch.setattr(general_actions, 'create_transient_feedback', _feedback)
    monkeypatch.setattr(general_actions, 'record_operational_activity', _feedback)
    return store


def _wire_account_action_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    commits: list[str],
    session_preservations: list[tuple[int, int]],
    activities: list[dict[str, Any]],
) -> Mock:
    store = Mock()
    store.commit.side_effect = lambda: commits.append('commit')
    monkeypatch.setattr(account_actions, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(account_actions, 'read_session_policy', lambda: SessionPolicy())
    monkeypatch.setattr(account_actions, 'queue_operational_feedback', Mock())
    monkeypatch.setattr(account_actions, 'url_for', lambda *_args, **_kwargs: '/settings/account')
    monkeypatch.setattr(account_actions, 'create_transient_feedback', _feedback)

    def preserve_session(*, user_id: int, issued_session_version: int) -> None:
        assert commits == ['commit']
        assert len(activities) == 1
        session_preservations.append((user_id, issued_session_version))

    def record_activity(**kwargs: Any) -> dict[str, bool]:
        activities.append(kwargs)
        return {'notification_deck_visible': False}

    monkeypatch.setattr(account_actions, 'preserve_current_session_after_password_change', preserve_session)
    monkeypatch.setattr(account_actions, 'record_operational_activity', record_activity)

    def stage_activity(**kwargs: Any) -> dict[str, bool]:
        assert commits == []
        return record_activity(**kwargs)

    monkeypatch.setattr(account_actions, 'stage_operational_activity', stage_activity)
    return store


def test_timezone_preference_commits_valid_state_and_records_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    commits: list[str] = []
    store = _wire_general_action_dependencies(monkeypatch, commits)
    user = SimpleNamespace(id=17, timezone_mode='manual', timezone='UTC')
    form = TimezoneFormStub()

    result = general_actions.save_timezone_preference(user=user, form=form, is_htmx=True)

    assert result.saved is True
    assert user.timezone_mode == 'automatic'
    assert user.timezone == 'Asia/Jakarta'
    assert commits == ['commit']
    store.refresh.assert_called_once_with(user, attribute_names=['timezone_mode', 'timezone'], with_for_update=True)
    assert [call[0] for call in store.mock_calls] == ['refresh', 'commit']


def test_timezone_preference_rejects_invalid_zone_without_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    commits: list[str] = []
    _wire_general_action_dependencies(monkeypatch, commits)
    user = SimpleNamespace(id=17, timezone_mode='manual', timezone='UTC')
    form = TimezoneFormStub(browser_timezone='Not/A-Timezone')

    result = general_actions.save_timezone_preference(user=user, form=form, is_htmx=True)

    assert result.saved is False
    assert user.timezone_mode == 'manual'
    assert user.timezone == 'UTC'
    assert form.timezone.errors == ['The selected or detected browser timezone is not a valid IANA timezone.']
    assert commits == []


def test_browser_timezone_sync_commits_only_effective_automatic_change(monkeypatch: pytest.MonkeyPatch) -> None:
    commits: list[str] = []
    store = _wire_general_action_dependencies(monkeypatch, commits)
    user = SimpleNamespace(id=17, timezone_mode='automatic', timezone='UTC')

    updated = general_actions.sync_browser_timezone_preference(user=user, browser_timezone='Asia/Jakarta')
    unchanged = general_actions.sync_browser_timezone_preference(user=user, browser_timezone='Asia/Jakarta')

    assert updated == ('updated', 'Asia/Jakarta')
    assert unchanged == ('unchanged', 'Asia/Jakarta')
    assert user.timezone == 'Asia/Jakarta'
    assert commits == ['commit']
    store.refresh.assert_called_once_with(user, attribute_names=['timezone_mode', 'timezone'], with_for_update=True)
    assert [call[0] for call in store.mock_calls] == ['refresh', 'commit']


def test_browser_timezone_sync_respects_concurrent_manual_save(monkeypatch: pytest.MonkeyPatch) -> None:
    commits: list[str] = []
    store = _wire_general_action_dependencies(monkeypatch, commits)
    user = SimpleNamespace(id=17, timezone_mode='automatic', timezone='UTC')

    def refresh(actor: Any, **_kwargs: Any) -> None:
        actor.timezone_mode = 'manual'
        actor.timezone = 'Asia/Tokyo'

    store.refresh.side_effect = refresh

    assert general_actions.sync_browser_timezone_preference(user=user, browser_timezone='Asia/Jakarta') == (
        'ignored',
        'Asia/Tokyo',
    )
    store.refresh.assert_called_once_with(user, attribute_names=['timezone_mode', 'timezone'], with_for_update=True)
    assert user.timezone_mode == 'manual'
    assert user.timezone == 'Asia/Tokyo'
    store.commit.assert_not_called()


def test_regional_format_preference_commits_normalized_state(monkeypatch: pytest.MonkeyPatch) -> None:
    commits: list[str] = []
    _wire_general_action_dependencies(monkeypatch, commits)
    user = SimpleNamespace(
        id=17,
        locale='en-US',
        date_format='year_month_day',
        time_format='12h',
    )
    form = RegionalFormStub()

    result = general_actions.save_regional_format_preference(user=user, form=form, is_htmx=True)

    assert result.saved is True
    assert user.locale == 'id-ID'
    assert user.date_format == 'day_month_numeric'
    assert user.time_format == '24h'
    assert commits == ['commit']


def test_password_change_commits_then_preserves_current_session_and_audits(monkeypatch: pytest.MonkeyPatch) -> None:
    commits: list[str] = []
    session_preservations: list[tuple[int, int]] = []
    activities: list[dict[str, Any]] = []
    store = _wire_account_action_dependencies(monkeypatch, commits, session_preservations, activities)
    now = datetime.now(UTC)
    user = User(
        id=41,
        auth_source='database',
        must_change_password=True,
        account_is_active=True,
        is_super_admin=True,
        auth_session_version=7,
        auth_session_issued_at=now,
        auth_session_activity_at=now,
    )
    user.set_password('CurrentPassphrase123!')
    store.execute.return_value.scalar_one_or_none.return_value = user
    form = PasswordFormStub(
        current_password='CurrentPassphrase123!',
        new_password='ReplacementPassphrase456!',
    )

    app = Flask(__name__)
    app.secret_key = 'settings-characterization-test'
    with app.test_request_context('/settings/account', method='POST'):
        session['_user_id'] = '41:7'
        result = account_actions.process_password_change(
            user=user,
            form=form,
            auth_source='database',
            is_htmx=False,
        )

    assert result.saved is True
    assert user.check_password('ReplacementPassphrase456!')
    assert not user.check_password('CurrentPassphrase123!')
    assert user.auth_session_version == 8
    assert user.must_change_password is False
    assert commits == ['commit']
    assert session_preservations == [(41, 8)]
    statement = str(store.execute.call_args.args[0]).lower()
    assert 'for update' in statement
    assert 'users.auth_session_version' in statement
    assert 'users.password_hash' in statement
    store.rollback.assert_not_called()
    assert len(activities) == 1
    assert activities[0]['event_type'] == 'account_security'
    assert activities[0]['status'] == 'success'
    assert activities[0]['metadata']['session_effect'] == 'other_sessions_revoked'
    assert activities[0]['metadata']['auth_session_version'] == 8


@pytest.mark.parametrize(
    ('auth_source', 'current_password', 'new_password', 'expected_reason'),
    [
        ('oidc', 'CurrentPassphrase123!', 'ReplacementPassphrase456!', 'external_credential_owner'),
        ('database', 'WrongPassphrase123!', 'ReplacementPassphrase456!', 'current_password_mismatch'),
        ('database', 'CurrentPassphrase123!', 'CurrentPassphrase123!', 'current_password_reuse'),
    ],
)
def test_password_rejections_do_not_commit_or_preserve_session(
    monkeypatch: pytest.MonkeyPatch,
    auth_source: str,
    current_password: str,
    new_password: str,
    expected_reason: str,
) -> None:
    commits: list[str] = []
    session_preservations: list[tuple[int, int]] = []
    activities: list[dict[str, Any]] = []
    _wire_account_action_dependencies(monkeypatch, commits, session_preservations, activities)
    user = UserStub()
    form = PasswordFormStub(current_password=current_password, new_password=new_password)

    result = account_actions.process_password_change(
        user=user,
        form=form,
        auth_source=auth_source,
        is_htmx=True,
    )

    assert result.saved is False
    assert user.password == 'CurrentPassphrase123!'
    assert user.auth_session_version == 7
    assert commits == []
    assert session_preservations == []
    assert len(activities) == 1
    assert activities[0]['metadata']['reason_code'] == expected_reason
