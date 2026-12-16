"""Exercise the registered GET endpoint and real selector queries on a disposable database."""

from html import unescape
from re import findall
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from flask_login import UserMixin
from jinja2 import ChoiceLoader, DictLoader

from app import create_app
from app.config.testing import TestingConfig
from app.extensions.db import db
from app.infrastructure_automation import workspace
from app.models.integration import IntegrationInstance

BASE = '/platform-operations/infrastructure-automation/'
HX = {'HX-Request': 'true', 'HX-Target': 'infrastructure-automation-results'}


class _Operator(UserMixin):
    id = 73
    can_manage = True

    def has_permission(self, code):
        return self.can_manage and code == 'integrations.manage'


@pytest.fixture
def scope_http(monkeypatch):
    monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_DATABASE_URI', 'sqlite://')
    if hasattr(TestingConfig, 'SQLALCHEMY_ENGINE_OPTIONS'):
        monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_ENGINE_OPTIONS', {})
    app = create_app('testing')
    # Keep actual route, workspace and partial rendering. Do not load unrelated dashboard chrome.
    app.jinja_env.loader = ChoiceLoader(
        [DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}), app.jinja_env.loader]
    )
    user = _Operator()
    monkeypatch.setattr(app.login_manager, '_user_callback', lambda _identifier: user)
    monkeypatch.setattr(app.login_manager, 'session_protection', None)
    with app.app_context():
        IntegrationInstance.__table__.create(db.engine)
        for idx in range(1, 13):
            db.session.add(
                IntegrationInstance(
                    id=idx,
                    integration_type='configuration_automation',
                    provider_key='ansible',
                    adapter_key='ansible',
                    name=f'Lab {idx:02d}',
                    environment='staging' if idx <= 11 else 'development',
                )
            )
        db.session.add(
            IntegrationInstance(
                id=99,
                integration_type='configuration_automation',
                provider_key='other',
                adapter_key='other',
                name='Foreign Lab',
                environment='staging',
            )
        )
        db.session.commit()
    evidence = Mock(return_value=SimpleNamespace(presentation=lambda: {'state': 'not_ready', 'gates': []}))
    monkeypatch.setattr(workspace, 'committed_kubespray_preflight', evidence)
    monkeypatch.setattr(
        workspace,
        'committed_kubespray_plan_currentness',
        lambda *_args, **_kwargs: SimpleNamespace(presentation=lambda: {'state': 'not_generated'}),
    )
    with app.test_client() as client:
        with client.session_transaction() as session:
            session['_user_id'] = str(user.id)
            session['_fresh'] = True
        yield client, user, evidence


def _find_link(body, expected):
    return next(
        url
        for candidate in findall(r'href="([^"]+)"', body)
        if parse_qs(urlsplit(url := unescape(candidate)).query) == expected
    )


@pytest.mark.parametrize(
    ('tab', 'active'), [('inventory', 'inventory'), ('plans', 'lifecycle'), ('runs-evidence', 'executions')]
)
def test_selector_http_filters_paginates_and_switches_same_tab(scope_http, tab, active):
    client, _, evidence = scope_http
    response = client.get(
        BASE,
        query_string=dict(
            tab=tab, choose_scope=1, connection_id=12, environment='staging', q='Lab', page=2, per_page=5
        ),
        headers=HX,
    )
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert f'data-kaori-automation-tab="{active}"' in body
    assert 'Lab 12' in body  # current, out of filter
    assert 'Lab 06' in body and 'Lab 10' in body
    assert 'Lab 01' not in body and 'Lab 11' not in body and 'Foreign Lab' not in body
    evidence.assert_not_called()
    select = _find_link(body, {'tab': [tab], 'connection_id': ['6']})
    cancel = _find_link(body, {'tab': [tab], 'connection_id': ['12']})
    assert select != cancel
    next_page = _find_link(
        body,
        {
            'tab': [tab],
            'connection_id': ['12'],
            'choose_scope': ['1'],
            'environment': ['staging'],
            'q': ['Lab'],
            'page': ['3'],
            'per_page': ['5'],
        },
    )
    last_page = client.get(next_page, headers=HX)
    assert last_page.status_code == 200
    assert 'Lab 11' in last_page.get_data(as_text=True)
    assert 'Lab 06' not in last_page.get_data(as_text=True)
    evidence.assert_not_called()
    selected = client.get(select)  # Plain GET fallback from the rendered selector.
    assert selected.status_code == 200
    chosen = selected.get_data(as_text=True)
    assert 'data-kaori-infrastructure-automation-detail' in chosen
    assert 'Run Kubespray' not in chosen
    evidence.assert_called_once()
    assert evidence.call_args.args[0].id == 6


def test_selector_http_rejects_foreign_scope_and_permission(scope_http):
    client, user, evidence = scope_http
    response = client.get(BASE, query_string={'tab': 'plans', 'choose_scope': 1, 'connection_id': 99}, headers=HX)
    assert response.status_code == 404
    user.can_manage = False
    response = client.get(BASE, query_string={'tab': 'plans', 'choose_scope': 1}, headers=HX)
    assert response.status_code == 403
    assert 'Lab 01' not in response.get_data(as_text=True)
    evidence.assert_not_called()


def test_single_filtered_match_does_not_become_selected_scope(scope_http):
    client, _, evidence = scope_http
    response = client.get(BASE, query_string={'tab': 'plans', 'environment': 'development', 'q': 'Lab 12'}, headers=HX)
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'Lab 12' in body
    assert 'data-kaori-automation-current-selection' not in body
    assert 'data-kaori-infrastructure-automation-detail' not in body
    evidence.assert_not_called()
