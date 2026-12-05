"""Read-only effective Account posture and bounded personal evidence (#5323)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.access.authentication.session_lifecycle import SessionDeadlines, SessionPolicy
from app.models import Notification
from app.settings.account import queries


@pytest.mark.parametrize(
    ('mode', 'enrolled', 'privileged', 'label'),
    [
        ('disabled', True, True, 'Disabled by Policy'),
        ('optional', False, False, 'Not Enrolled'),
        ('optional', True, False, 'Challenge Required'),
        ('required_privileged', False, False, 'Not Enrolled'),
        ('required_privileged', False, True, 'Enrollment Required'),
        ('required_all', False, False, 'Enrollment Required'),
        ('required_all', True, True, 'Challenge Required'),
    ],
)
def test_personal_posture_uses_effective_policy(mode: str, enrolled: bool, privileged: bool, label: str) -> None:
    policy = SessionPolicy(
        privileged_idle_minutes=10,
        privileged_absolute_hours=3,
        regular_idle_minutes=25,
        regular_absolute_hours=6,
    )
    result = queries.build_personal_security_posture(
        mode=mode, enrolled=enrolled, privileged=privileged, session_policy=policy
    )
    assert result.mfa_label == label
    assert result.mfa_policy == mode
    assert result.idle_minutes == (10 if privileged else 25)
    assert result.absolute_hours == (3 if privileged else 6)
    assert result.remember_label == ('Not Permitted' if privileged else 'Permitted by Policy')


def test_regular_remember_policy_disabled() -> None:
    result = queries.build_personal_security_posture(
        mode='optional',
        enrolled=False,
        privileged=False,
        session_policy=SessionPolicy(regular_remember=False),
    )
    assert result.remember_label == 'Disabled by Policy'


def test_profile_selects_only_policy_and_enabled_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Mock()
    store.execute.return_value.scalar_one_or_none.side_effect = ['required_all', True]
    monkeypatch.setattr(queries, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(queries, 'read_session_policy', lambda: SessionPolicy())
    result = queries.read_personal_security_posture(SimpleNamespace(id=42, is_admin_level=False))
    assert result.mfa_label == 'Challenge Required'
    first, second = [call.args[0] for call in store.execute.call_args_list]
    assert 'mfa_mode' in str(first) and 'bot_secret_key' not in str(first)
    assert 'enabled' in str(second) and 'totp_secret' not in str(second) and 'recovery_hashes' not in str(second)
    assert 42 in second.compile().params.values()
    store.commit.assert_not_called()


@pytest.mark.parametrize(
    ('event_type', 'metadata', 'label'),
    [
        ('account_security', {'security_action': 'password_change'}, 'Password Change Recorded'),
        (
            'authentication',
            {
                'audit_schema': 'authentication.security.v1',
                'access_action': 'mfa_recovery_regenerated',
                'target_user_id': 42,
            },
            'Recovery Codes Regenerated',
        ),
        (
            'authentication',
            {
                'audit_schema': 'authentication.security.v1',
                'access_action': 'mfa_recovery_regenerated',
                'target_user_id': 43,
            },
            None,
        ),
        (
            'authentication',
            {'audit_schema': 'authentication.security.v1', 'access_action': 'mfa_policy_changed', 'target_user_id': 42},
            None,
        ),
    ],
)
def test_personal_history_label_allowlist(event_type: str, metadata: dict[str, object], label: str | None) -> None:
    event = Notification()
    event.user_id = 42
    event.event_type = event_type
    event.metadata_json = metadata
    event.title = 'Recorded Event'
    event.status = 'success'
    assert queries.personal_security_event_label(event) == label
    assert queries.authentication_event_kind(event) == 'unknown'
    summary = queries.authentication_activity_summary([event])
    assert summary['security'] == int(label is not None)
    assert summary['unknown'] == int(label is None)
    assert summary['total'] == 1
    assert summary['success'] == summary['failed'] == 0


def test_personal_query_fences_user_and_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    query = Mock()
    query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = []
    monkeypatch.setattr(
        queries,
        'Notification',
        SimpleNamespace(
            query=query,
            user_id=Notification.user_id,
            event_type=Notification.event_type,
            metadata_json=Notification.metadata_json,
            created_at=Notification.created_at,
            id=Notification.id,
        ),
    )
    assert queries.recent_authentication_events(42, limit=100) == []
    conditions = query.filter.call_args.args
    assert 42 in conditions[0].compile().params.values()
    assert 'password_change' in conditions[1].compile().params.values()
    query.filter.return_value.order_by.return_value.limit.assert_called_once_with(5)


def test_account_tab_scopes_reads_and_retains_shared_layout() -> None:
    root = Path(__file__).resolve().parents[3]
    route = (root / 'app/settings/routes.py').read_text(encoding='utf-8')
    profile = (root / 'app/templates/settings/account/partials/_profile_cards.html').read_text(encoding='utf-8')
    assert "if active_tab == 'mfa':\n        mfa_factor = account_mfa_factor(user.id)" in route
    assert "read_personal_security_posture(user) if active_tab == 'profile' else None" in route
    import ast

    assignments = [
        node
        for node in ast.walk(ast.parse(route))
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == 'activity_page' for target in node.targets)
    ]
    assert len(assignments) == 1

    activity = assignments[0].value
    assert isinstance(activity, ast.IfExp)
    assert ast.unparse(activity.test) == "active_tab == 'activity'"
    assert isinstance(activity.orelse, ast.Constant)
    assert activity.orelse.value is None

    history_call = activity.body
    assert isinstance(history_call, ast.Call)
    assert ast.unparse(history_call.func) == 'personal_authentication_history'
    assert history_call.args
    assert ast.unparse(history_call.args[0]) == 'user.id'
    assert {keyword.arg for keyword in history_call.keywords} >= {'page', 'per_page', 'status', 'time_range'}
    assert 'recent_login_events = activity_page.items if activity_page is not None else []' in route
    assert 'data-account-security-posture="effective"' in profile
    assert 'personal_security_posture.idle_minutes' in profile
    assert 'personal_security_posture.remember_label' in profile
    assert '<form' not in profile


def test_profile_posture_groups_and_general_settings_navigation() -> None:
    root = Path(__file__).resolve().parents[3]
    profile = (root / 'app/templates/settings/account/partials/_profile_cards.html').read_text(encoding='utf-8')
    assert 'data-account-posture-layout="grouped"' in profile
    assert 'grid gap-4 xl:grid-cols-2' in profile
    assert 'aria-labelledby="account-posture-title"' in profile
    assert 'aria-labelledby="personal-security-posture-title"' in profile
    assert profile.count('xl:row-span-4 xl:grid xl:grid-rows-subgrid') == 2
    assert profile.count('first-of-type:border-t-0') == 6
    assert profile.count('data-account-posture-boundary="policy-only"') == 1
    assert 'personal_security_posture.mfa_detail' in profile
    assert 'personal_security_posture.mfa_policy' in profile
    assert "{{ action_button.classes('primary') }}" in profile
    assert "url_for('settings.general', tab='time-locale')" in profile
    assert profile.count('Open General Settings') == 1


def test_current_session_posture_fences_exact_generation_and_request_deadlines() -> None:
    issued = datetime(2026, 11, 29, tzinfo=UTC)
    user = SimpleNamespace(id=42, auth_session_version=7, auth_session_issued_at=issued)
    deadlines = SessionDeadlines(idle=issued + timedelta(hours=5), absolute=issued + timedelta(hours=4))
    result = queries.build_current_session_posture(user, '42:7', deadlines)
    assert result is not None
    assert result.issued_at == issued
    assert result.idle_deadline == result.absolute_deadline
    for identifier in ('42:6', '43:7', '42', 'invalid'):
        assert queries.build_current_session_posture(user, identifier, deadlines) is None
    assert queries.build_current_session_posture(user, '42:7', None) is None


def test_profile_navigation_and_session_snapshot_stay_read_only() -> None:
    root = Path(__file__).resolve().parents[3]
    profile = (root / 'app/templates/settings/account/partials/_profile_cards.html').read_text(encoding='utf-8')
    assert profile.index('id="identity-profile-title"') < profile.index('id="account-posture-title"')
    assert 'data-account-current-session="request-snapshot"' in profile
    assert "url_for('settings.account', tab='mfa')" in profile
    assert "url_for('settings.account', tab='activity')" in profile
    assert '<form' not in profile


def test_personal_history_bounds_filtered_query_and_page(monkeypatch: pytest.MonkeyPatch) -> None:
    base = Mock()
    filtered = base.filter.return_value
    filtered.filter.return_value = filtered
    filtered.limit.return_value.count.return_value = 1001
    rows = filtered.order_by.return_value.offset.return_value.limit.return_value
    rows.all.return_value = []
    monkeypatch.setattr(
        queries,
        'Notification',
        SimpleNamespace(
            query=base,
            user_id=Notification.user_id,
            event_type=Notification.event_type,
            metadata_json=Notification.metadata_json,
            created_at=Notification.created_at,
            id=Notification.id,
            status=Notification.status,
        ),
    )
    now = datetime(2026, 11, 29, tzinfo=UTC)
    result = queries.personal_authentication_history(42, page=999999, status='error', time_range='7d', now=now)
    assert result.page == 200 and result.total_pages == 200
    assert result.total == 1000 and result.capped
    assert result.status == 'error' and result.time_range == '7d'
    assert 42 in base.filter.call_args.args[0].compile().params.values()
    assert 'password_change' in base.filter.call_args.args[1].compile().params.values()
    assert 'error' in filtered.filter.call_args_list[0].args[0].compile().params.values()
    assert now - timedelta(days=7) in filtered.filter.call_args_list[1].args[0].compile().params.values()
    filtered.limit.assert_called_once_with(1001)
    filtered.order_by.return_value.offset.assert_called_once_with(995)
    filtered.order_by.return_value.offset.return_value.limit.assert_called_once_with(5)


def test_personal_history_normalizes_invalid_filters_and_empty_page(monkeypatch: pytest.MonkeyPatch) -> None:
    query = Mock()
    query.limit.return_value.count.return_value = 0
    query.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
    monkeypatch.setattr(queries, '_personal_authentication_query', lambda user_id: query)
    result = queries.personal_authentication_history(42, page=-2, status='invalid', time_range='invalid')
    assert (result.page, result.total_pages, result.total) == (1, 1, 0)
    assert result.status == result.time_range == 'all'
    assert not result.capped
    query.filter.assert_not_called()
    query.order_by.return_value.offset.assert_called_once_with(0)


@pytest.mark.parametrize(('requested', 'normalized'), [(5, 5), (10, 10), (25, 25), (50, 50), (1000, 5), (-1, 5)])
def test_personal_history_standard_rows_preserve_record_cap(
    requested: int,
    normalized: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    query = Mock()
    query.limit.return_value.count.return_value = 1001
    query.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
    monkeypatch.setattr(queries, '_personal_authentication_query', lambda user_id: query)
    result = queries.personal_authentication_history(42, page=9999, per_page=requested)
    assert result.per_page == normalized
    assert result.total == 1000 and result.capped
    assert result.per_page_options == (5, 10, 25, 50)
    assert result.pagination.end_item == 1000
    assert result.pagination.start_item == 1001 - normalized
    assert result.page == result.total_pages == 1000 // normalized
    query.limit.assert_called_once_with(1001)
    query.order_by.return_value.offset.assert_called_once_with(1000 - normalized)
    query.order_by.return_value.offset.return_value.limit.assert_called_once_with(normalized)
