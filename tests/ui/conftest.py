from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from threading import Thread
from unittest.mock import Mock, patch

import pytest
from flask import g
from playwright.sync_api import Page
from werkzeug.serving import make_server

from app import create_app
from app.access.authentication.bot_protection.service import BotPolicyMode, BotPolicyState
from app.access.authentication.lockout_policy import LockoutMode
from app.access.authentication.login_protection import LoginRequestProtection
from app.access.authentication.mfa.policy import MfaGate, MfaPolicyDecision, MfaPolicyMode
from app.access.authentication.readiness import AuthenticationDatabaseReadiness
from app.access.authentication.results import AuthResult, LocalCredentialProof
from app.access.authentication.session_lifecycle import SessionDeadlines, SessionPolicy
from app.common.pagination import build_pagination_window, pagination_payload
from app.extensions import login_manager
from app.models import User
from app.settings.account.queries import PersonalActivityPage, build_personal_security_posture

CANONICAL_VIEWPORTS = {
    'large-desktop': (1440, 900),
    'laptop': (1280, 800),
    'compact-laptop': (1024, 768),
    'tablet': (768, 1024),
    'mobile': (390, 844),
    'small-mobile': (360, 800),
}

EMPTY_NAVIGATION_NOTIFICATIONS = {
    'items': [],
    'history_items': [],
    'attention_items': [],
    'active_jobs': [],
    'active_count': 0,
    'attention_count': 0,
    'unread_count': 0,
    'inbox_unread_count': 0,
    'total_count': 0,
    'display_limit': 8,
    'job_display_limit': 6,
}

EMPTY_NOTIFICATION_CENTER = {
    **EMPTY_NAVIGATION_NOTIFICATIONS,
    'notification_pagination': {
        'page': 1,
        'per_page': 5,
        'total': 0,
        'pages': 1,
        'start_item': 0,
        'end_item': 0,
        'allowed_per_page': (5, 10, 25, 50),
        'has_prev': False,
        'prev_num': None,
        'has_next': False,
        'next_num': None,
    },
    'notification_filters': {
        'search': '',
        'category': 'all',
        'status': 'all',
        'read_state': 'all',
    },
    'notification_category_options': [],
}


def _browser_notification_center_page_context(
    *,
    user_id: int,
    page: int,
    per_page: int,
    job_limit: int,
    include_all_jobs: bool,
    status: str = 'all',
    read_state: str = 'all',
    category: str = 'all',
    search: str = '',
) -> dict[str, object]:
    """Stub committed records, not the request-dependent pagination/filter contract.

    The isolated browser server has no notification database. Returning the
    same five-row fixture for every request hides real HTMX state transitions
    and makes a successful page-size request render the wrong selected value.
    """
    del user_id, job_limit, include_all_jobs
    allowed_per_page = (5, 10, 25, 50)
    return {
        **EMPTY_NOTIFICATION_CENTER,
        'notification_pagination': {
            **EMPTY_NOTIFICATION_CENTER['notification_pagination'],
            'page': max(page, 1),
            'per_page': per_page if per_page in allowed_per_page else allowed_per_page[0],
        },
        'notification_filters': {
            'search': search.strip(),
            'category': category,
            'status': status,
            'read_state': read_state,
        },
    }


HIDDEN_CLUSTER_ONBOARDING = {
    'show_banner': False,
    'is_kubernetes_scope': False,
    'is_blocked': False,
    'has_clusters': False,
    'cluster_count': 0,
    'can_manage_clusters': True,
    'database_ready': True,
}

EMPTY_INVENTORY_FRESHNESS = {
    'latest_collected_at': None,
    'oldest_collected_at': None,
    'cluster_count': 0,
    'committed_count': 0,
    'missing_count': 0,
    'stale_count': 0,
    'collection_exception_count': 0,
    'collection_exceptions': [],
    'freshness_window_hours': 24,
    'scope_label': '0 Clusters',
    'scope_supporting': 'No active scope',
    'latest_supporting': 'No committed timestamp',
    'status': 'Unknown',
    'tone': 'unknown',
    'description': 'No committed inventory snapshot is available for this isolated browser test.',
    'source_label': 'Committed Inventory Snapshot',
    'coverage_label': '0 / 0',
    'coverage_supporting': 'No active scope',
    'coverage_tone': 'unknown',
    'exception_label': 'No Exceptions',
    'exceptions_supporting': 'No issues detected',
    'exceptions_tone': 'normal',
}


EMPTY_INVENTORY_OVERVIEW = {
    'total_clusters': 0,
    'total_nodes': 0,
    'total_namespaces': 0,
    'total_workloads': 0,
    'total_pods': 0,
    'total_services': 0,
    'total_ingresses': 0,
    'total_storage': 0,
    'total_configuration': 0,
    'inventory_total': 0,
    'asset_catalog': [],
    'active_signal_count': 0,
    'clusters': [],
    'resources_pagination': pagination_payload(build_pagination_window(total_items=0)),
    'inventory_summary': {},
    'health': {
        'connected_clusters': 0,
        'healthy_clusters': 0,
        'never_synced': 0,
        'stale_synced': 0,
        'fresh_synced': 0,
        'synced_clusters': 0,
        'disconnected_clusters': 0,
        'last_sync': None,
    },
    'posture': {
        'status': 'Unknown',
        'tone': 'unknown',
    },
}


EMPTY_INTELLIGENCE_OVERVIEW = {
    'posture': {
        'label': 'No Active Evidence',
        'tone': 'info',
        'helper': 'No committed Intelligence evidence is loaded for this isolated browser test.',
    },
    'summary': {
        'findings': 0,
    },
    'alerts': {
        'active': 0,
    },
    'kpi_cards': [],
    'posture_items': [],
    'workspaces': [],
}


EMPTY_OBJECT_STORAGE_OVERVIEW = {
    'setup': {
        'is_blocked': True,
        'registered_systems': 0,
        'state': 'setup_required',
    },
}


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if 'kaori_viewport' not in metafunc.fixturenames:
        return

    viewports = list(CANONICAL_VIEWPORTS.items())
    metafunc.parametrize('kaori_viewport', viewports, ids=[name for name, _ in viewports])


@pytest.fixture
def kaori_base_url() -> str:
    base_url = os.environ.get('KAORI_UI_BASE_URL', '').strip()
    if not base_url:
        pytest.skip('KAORI_UI_BASE_URL is required for browser-based UI validation')
    return base_url.rstrip('/')


@pytest.fixture
def configured_page(page: Page, kaori_viewport: tuple[str, tuple[int, int]]) -> Page:
    _, (width, height) = kaori_viewport
    page.set_viewport_size({'width': width, 'height': height})
    return page


@pytest.fixture(scope='module', params=('setup_required', 'database_unavailable'))
def kaori_unready_base_url(request: pytest.FixtureRequest) -> Iterator[tuple[str, str]]:
    state = str(request.param)
    if state == 'setup_required':
        readiness = AuthenticationDatabaseReadiness(
            ready=False,
            database_reachable=True,
            missing_tables=('roles', 'users'),
            detail='Authentication schema is incomplete for browser readiness testing.',
        )
    else:
        readiness = AuthenticationDatabaseReadiness(
            ready=False,
            database_reachable=False,
            detail='Authentication database is unavailable for browser readiness testing.',
        )

    app = create_app('testing')
    with patch(
        'app.access.authentication.routes.check_authentication_database_readiness',
        return_value=readiness,
    ):
        server = make_server('127.0.0.1', 0, app, threaded=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield state, f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture(scope='module')
def kaori_authenticated_base_url() -> Iterator[str]:
    readiness = AuthenticationDatabaseReadiness(ready=True, database_reachable=True)
    user = User(
        id=1,
        username='browser-admin',
        email='browser-admin@example.invalid',
        display_name='Browser Admin',
        timezone='UTC',
        timezone_mode='manual',
        locale='en-US',
        date_format='day_month_year',
        time_format='24h',
        password_hash='',
        auth_session_version=1,
        auth_source='database',
        account_is_active=True,
        is_super_admin=True,
        last_auth_source='database',
        deleted_at=None,
    )
    app = create_app('testing')
    app.config['AUTH_LOGIN_RATE_LIMIT'] = '1000 per minute'
    auth_result = AuthResult(
        True,
        'success',
        source='database',
        user=user,
        local_credential_proof=LocalCredentialProof('browser-fixture-only', 1),
    )

    def load_browser_user(_user_id: str) -> User:
        # Deterministic read-only browser fixture, not real admission evidence.
        now = datetime.now(UTC)
        g.kaori_session_policy = SessionPolicy()
        g.kaori_session_deadlines = SessionDeadlines(now + timedelta(minutes=15), now + timedelta(hours=4))
        return user

    # This browser-only fixture has no MFA persistence tables. Account GET still
    # runs its real view and templates against deterministic unenrolled state.

    with (
        patch(
            'app.access.authentication.routes.check_authentication_database_readiness',
            return_value=readiness,
        ),
        patch('app.access.authentication.routes.enabled_sso_providers', return_value=[]),
        patch.multiple(
            'app.access.authentication.routes',
            bot_policy_state=Mock(
                return_value=BotPolicyState(BotPolicyMode.DISABLED, 'cloudflare_turnstile', None, None, False),
            ),
            mfa_decision=Mock(return_value=MfaPolicyDecision(MfaPolicyMode.DISABLED, MfaGate.ALLOW, False)),
            check_login_request=Mock(return_value=LoginRequestProtection(LockoutMode.DISABLED, 1)),
            read_session_policy=Mock(return_value=SessionPolicy()),
            refresh_activity=Mock(return_value=True),
            session_deadlines=Mock(side_effect=lambda *_args: g.kaori_session_deadlines),
        ),
        patch('app.access.authentication.routes.authenticate', return_value=auth_result),
        patch('app.access.authentication.routes.record_successful_authentication', return_value=1),
        patch('app.access.authentication.routes._record_result', return_value=None),
        # Deterministic Account view: no live audit/history DB query.
        patch.multiple(
            'app.settings.routes',
            personal_authentication_history=Mock(
                side_effect=lambda user_id, *, page, per_page, status, time_range: PersonalActivityPage(
                    items=[],
                    page=1,
                    total=0,
                    total_pages=1,
                    status=status,
                    time_range=time_range,
                    capped=False,
                    per_page=per_page,
                )
            ),
            account_mfa_factor=Mock(return_value=None),
            mfa_policy_mode=Mock(return_value='disabled'),
            read_personal_security_posture=Mock(
                return_value=build_personal_security_posture(
                    mode='disabled',
                    enrolled=False,
                    privileged=True,
                    session_policy=SessionPolicy(),
                )
            ),
        ),
        patch.object(login_manager, '_user_callback', load_browser_user),
        patch.multiple(
            'app.bootstrap.presentation',
            get_navigation_notification_context=Mock(return_value=EMPTY_NAVIGATION_NOTIFICATIONS),
            pop_operational_feedback=Mock(return_value=None),
            build_cluster_onboarding_context=Mock(return_value=HIDDEN_CLUSTER_ONBOARDING),
        ),
        # Real domain presentation, but isolated committed-state collection seams.
        patch.multiple(
            'app.integrations.domain_service',
            _load_domain_instances=Mock(return_value=[]),
            _load_related_bindings=Mock(return_value=[]),
        ),
        patch(
            'app.platform_operations.notifications.routes.get_navigation_notification_context',
            return_value=EMPTY_NAVIGATION_NOTIFICATIONS,
        ),
        patch(
            'app.platform_operations.notifications.routes.get_notification_center_page_context',
            side_effect=_browser_notification_center_page_context,
        ),
        patch(
            'app.kubernetes.inventory.routes.get_inventory_overview',
            return_value=EMPTY_INVENTORY_OVERVIEW,
        ),
        patch(
            'app.kubernetes.inventory.routes.get_inventory_clusters',
            return_value=[],
        ),
        patch(
            'app.kubernetes.inventory.routes.get_inventory_freshness_context',
            return_value=EMPTY_INVENTORY_FRESHNESS,
        ),
        patch(
            'app.kubernetes.analytics.materialization.requests._list_cluster_references',
            return_value=[],
        ),
        patch(
            'app.intelligence.routes.get_intelligence_overview_payload',
            return_value=EMPTY_INTELLIGENCE_OVERVIEW,
        ),
        patch(
            'app.storage.object_storage.inventory.routes.build_overview',
            return_value=EMPTY_OBJECT_STORAGE_OVERVIEW,
        ),
    ):
        server = make_server('127.0.0.1', 0, app, threaded=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join(timeout=5)
