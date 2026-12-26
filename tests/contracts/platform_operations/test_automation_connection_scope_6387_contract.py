"""#6387: explicit same-tab connection selection without execution authority."""

from __future__ import annotations

from html import unescape
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import render_template
from werkzeug.exceptions import NotFound

from app import create_app
from app.common.pagination import build_pagination_window, pagination_payload
from app.infrastructure_automation import routes, workspace
from app.kubernetes.cluster.constants import ENVIRONMENTS

PARTIAL = 'infrastructure_automation/_lifecycle_workspace.html'


def _connection(connection_id, name, environment='development', provider='ansible'):
    return SimpleNamespace(
        id=connection_id,
        name=name,
        environment=environment,
        integration_type='configuration_automation',
        provider_key=provider,
    )


def _query_model(monkeypatch, *, total, rows):
    model = MagicMock()
    query = model.query.filter_by.return_value
    query.count.side_effect = [total, len(rows)]
    query.filter.return_value = query
    query.order_by.return_value = query
    query.offset.return_value = query
    query.limit.return_value = query
    query.all.return_value = rows
    monkeypatch.setattr(workspace, 'IntegrationInstance', model)
    preflight = MagicMock(side_effect=AssertionError('Selection must not read target evidence'))
    monkeypatch.setattr(workspace, 'committed_kubespray_preflight', preflight)
    return model, query, preflight


def test_filtered_single_result_in_large_estate_never_implicitly_selects(monkeypatch):
    row = _connection(21, 'Staging source', 'staging')
    model, query, preflight = _query_model(monkeypatch, total=100, rows=[row])
    result = workspace.build_automation_workspace(query='Staging', environment_filter='staging')
    assert result['total_connections'] == 100
    assert result['pagination']['total_items'] == 1
    assert result['pagination']['per_page'] == 5
    assert result['selected_connection_id'] is None
    assert result['details'] is None
    assert result['execution_authorized'] is False
    assert result['selected_environment'] == 'staging'
    model.query.filter_by.assert_called_once_with(integration_type='configuration_automation', provider_key='ansible')
    assert query.filter.call_count == 2
    model.name.ilike.assert_called_once_with('%Staging%', escape='\\')
    query.limit.assert_called_once_with(5)
    preflight.assert_not_called()


@pytest.mark.parametrize('explicit', [False, True])
def test_selected_scope_reads_only_the_requested_connection(monkeypatch, explicit):
    current = _connection(11, 'Selected source')
    current.metadata_json = {}
    other = _connection(21, 'Other source', 'staging')
    model, _, _ = _query_model(monkeypatch, total=30 if explicit else 1, rows=[other if explicit else current])
    session = MagicMock()
    session.get.return_value = current
    monkeypatch.setattr(workspace, 'db', SimpleNamespace(session=session))
    preflight = MagicMock()
    plan = MagicMock()
    jobs = MagicMock()
    monkeypatch.setattr(workspace, 'committed_kubespray_preflight', preflight)
    monkeypatch.setattr(workspace, 'committed_kubespray_plan_currentness', plan)
    monkeypatch.setattr(workspace, 'JobExecution', jobs)
    result = workspace.build_automation_workspace(connection_id=11 if explicit else None)
    assert result['selected_connection_id'] == 11
    assert result['details']['connection'] is current
    assert result['details']['execution_authorized'] is False
    preflight.assert_called_once_with(current)
    plan.assert_called_once_with(current, preflight=preflight.return_value)
    jobs.query.filter_by.assert_called_once_with(
        integration_type='configuration_automation', integration_instance_id=11
    )
    if explicit:
        session.get.assert_called_once_with(model, 11)
    else:
        session.get.assert_not_called()


def test_current_scope_stays_visible_during_filtered_selection_without_evidence_reads(monkeypatch):
    current = _connection(11, 'Current source')
    other = _connection(21, 'Other source', 'staging')
    model, _, preflight = _query_model(monkeypatch, total=30, rows=[other])
    session = MagicMock()
    session.get.return_value = current
    monkeypatch.setattr(workspace, 'db', SimpleNamespace(session=session))
    result = workspace.build_automation_workspace(connection_id=11, environment_filter='staging', selection_only=True)
    session.get.assert_called_once_with(model, 11)
    assert result['connections'] == [other]
    assert result['selected_connection'] is current
    assert result['selected_connection_id'] == 11
    assert result['details'] is None
    assert result['execution_authorized'] is False
    preflight.assert_not_called()


@pytest.mark.parametrize('selected', [None, _connection(11, 'Foreign source', provider='other')])
def test_invalid_or_foreign_scope_is_rejected_even_when_selecting(monkeypatch, selected):
    _query_model(monkeypatch, total=20, rows=[])
    session = MagicMock()
    session.get.return_value = selected
    monkeypatch.setattr(workspace, 'db', SimpleNamespace(session=session))
    with pytest.raises(ValueError, match='outside the permitted provider scope'):
        workspace.build_automation_workspace(connection_id=11, selection_only=True)


def test_unknown_environment_is_rejected(monkeypatch):
    _query_model(monkeypatch, total=20, rows=[])
    with pytest.raises(ValueError, match='Unsupported automation environment filter'):
        workspace.build_automation_workspace(environment_filter='unrecognized', selection_only=True)


@pytest.mark.parametrize(
    ('total', 'selecting', 'expected'), [(0, False, False), (1, False, True), (1, True, False), (2, False, False)]
)
def test_single_connection_convenience_is_not_based_on_filtered_count(total, selecting, expected):
    assert workspace._implicit_scope_allowed(total, selection_only=selecting) is expected


@pytest.mark.parametrize(
    ('public_tab', 'internal_tab'),
    [('inventory', 'inventory'), ('plans', 'lifecycle'), ('runs-evidence', 'executions')],
)
def test_selector_route_preserves_tab_and_scopes_queries(monkeypatch, public_tab, internal_tab):
    app = create_app('testing')
    captured = {}
    monkeypatch.setattr(
        routes, 'current_user', SimpleNamespace(has_permission=lambda permission: permission == 'inventory.view')
    )

    def build(**kwargs):
        captured.update(kwargs)
        return {'details': None, 'selected_connection_id': 11}

    monkeypatch.setattr(routes, 'build_automation_workspace', build)
    monkeypatch.setattr(routes, 'render_template', lambda template, **kwargs: kwargs)
    with app.test_request_context(
        f'/platform-operations/infrastructure-automation/?tab={public_tab}&choose_scope=1'
        '&connection_id=11&environment=staging&q=Lab&page=2&per_page=10'
    ):
        result = unwrap(routes.index)()
    assert result['active_tab'] == internal_tab
    assert result['selecting_scope'] is True
    assert captured['connection_id'] == 11
    assert captured['environment_filter'] == 'staging'
    assert captured['query'] == 'Lab'
    assert captured['page'] == 2
    assert captured['per_page'] == 10
    assert captured['selection_only'] is True
    assert captured['can_inventory'] is True
    assert captured['can_jobs'] is False


@pytest.mark.parametrize(
    'query',
    [
        'tab=inventory&connection_id=invalid',
        'tab=plans&connection_id=0',
        'tab=overview&choose_scope=1',
        'tab=runs-evidence&choose_scope=invalid',
    ],
)
def test_malformed_scope_request_fails_closed(query):
    app = create_app('testing')
    with app.test_request_context('/platform-operations/infrastructure-automation/?' + query), pytest.raises(NotFound):
        unwrap(routes.index)()


@pytest.mark.parametrize(
    ('internal_tab', 'public_tab'),
    [('inventory', 'inventory'), ('lifecycle', 'plans'), ('executions', 'runs-evidence')],
)
def test_selector_renders_same_tab_links_cancel_and_paginated_filters(internal_tab, public_tab):
    app = create_app('testing')
    current = _connection(11, 'Current source')
    other = _connection(21, 'Other source', 'staging')
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        rendered = render_template(
            PARTIAL,
            active_tab=internal_tab,
            selecting_scope=True,
            total_connections=30,
            connections=[other],
            selected_connection=current,
            selected_connection_id=11,
            selected_query='Other',
            selected_environment='staging',
            environment_options=ENVIRONMENTS,
            pagination=pagination_payload(build_pagination_window(total_items=15, page=2)),
            details=None,
        )
    assert 'Current source' in rendered
    assert 'Other source' in rendered
    assert 'Current Selection' in rendered
    assert 'Select a connection to review' in rendered
    assert 'Ansible Connections' in rendered
    assert '15 Results' in rendered
    assert 'data-kaori-table-header-actions' in rendered
    assert 'data-kaori-automation-current-selection' in rendered
    assert 'Separate worker admission' in rendered
    hero_back = rendered.split('data-kaori-automation-scope-back', 1)
    assert len(hero_back) == 2
    assert hero_back[0].rfind('<aside') > hero_back[0].rfind('<h1')
    assert 'aria-label="Infrastructure automation context"' in hero_back[0].rsplit('<aside', 1)[1]
    assert 'Open Ansible Integrations' not in hero_back[1].split('</aside>', 1)[0]
    assert hero_back[1].index('</a>') < hero_back[1].index('data-kaori-automation-selector-summary')
    label = {'inventory': 'Hosts &amp; Inventories', 'plans': 'Plans', 'runs-evidence': 'Runs &amp; Evidence'}[
        public_tab
    ]
    assert f'Back to {label}' in hero_back[1].split('</a>', 1)[0]
    assert 'Cancel' not in rendered
    back_link = hero_back[0].rsplit('href="', 1)[1].split('"', 1)[0]
    assert parse_qs(urlsplit(unescape(back_link)).query) == {'tab': [public_tab], 'connection_id': ['11']}
    assert 'Add Connection' in rendered
    assert 'automation-select-connection-heading' in rendered
    assert 'Choose the automation scope for' in rendered
    summary = rendered.index('data-kaori-automation-selector-summary')
    heading = rendered.index('automation-select-connection-heading')
    registry = rendered.index('data-kaori-automation-connection-registry')
    assert summary < heading < registry
    assert summary < rendered.index('data-kaori-automation-current-selection') < registry
    assert summary < rendered.index('data-kaori-automation-selector-posture') < registry
    assert 'Registered Connections' in rendered[summary:registry]
    assert 'Matching Connections' in rendered[summary:registry]
    assert 'Current Environment' in rendered[summary:registry]
    assert 'Selection does not authorize execution' in rendered[summary:registry]
    assert 'Clear Filters' in rendered
    assert 'name="environment"' in rendered
    assert 'name="choose_scope" value="1"' in rendered
    assert 'data-kaori-canonical-registry-footer' in rendered
    assert 'data-kaori-infrastructure-automation-detail' not in rendered
    assert 'Run Kubespray' not in rendered
    links = [parse_qs(urlsplit(unescape(fragment.split('"', 1)[0])).query) for fragment in rendered.split('href="')[1:]]
    assert {'tab': [public_tab], 'connection_id': ['21']} in links
    assert {'tab': [public_tab], 'connection_id': ['11']} in links
    assert any(
        link.get('choose_scope') == ['1']
        and link.get('tab') == [public_tab]
        and link.get('connection_id') == ['11']
        and link.get('environment') == ['staging']
        and link.get('q') == ['Other']
        and link.get('page') == ['3']
        for link in links
    )


def test_multi_connection_entry_requires_explicit_selection(monkeypatch):
    app = create_app('testing')
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(has_permission=lambda permission: False))
    monkeypatch.setattr(
        routes,
        'build_automation_workspace',
        lambda **kwargs: {'details': None, 'selected_connection_id': None, 'total_connections': 30},
    )
    monkeypatch.setattr(routes, 'render_template', lambda template, **kwargs: kwargs)
    with app.test_request_context('/platform-operations/infrastructure-automation/?tab=plans'):
        result = unwrap(routes.index)()
    assert result['selecting_scope'] is True
    assert result['selected_connection_id'] is None


@pytest.mark.parametrize(
    ('internal_tab', 'selected_id', 'expected_action'),
    [
        ('inventory', 11, 'Back to Hosts &amp; Inventories'),
        ('lifecycle', 11, 'Back to Plans'),
        ('executions', 11, 'Back to Runs &amp; Evidence'),
        ('connections', None, 'All Profiles'),
        ('inventory', None, None),
    ],
)
def test_unfiltered_registry_header_actions_render_with_public_component_api(
    internal_tab, selected_id, expected_action
):
    app = create_app('testing')
    current = _connection(11, 'Current source')
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        rendered = render_template(
            PARTIAL,
            active_tab=internal_tab,
            selecting_scope=internal_tab != 'connections',
            total_connections=1,
            connections=[current],
            selected_connection=current if selected_id else None,
            selected_connection_id=selected_id,
            selected_query='',
            selected_environment='',
            environment_options=ENVIRONMENTS,
            pagination=pagination_payload(build_pagination_window(total_items=1)),
            details=None,
        )
    assert 'data-kaori-table-header-actions' in rendered
    assert '1 Result' in rendered
    assert 'Add Connection' in rendered
    assert 'Clear Filters' not in rendered
    if expected_action:
        assert expected_action in rendered
    else:
        assert 'data-kaori-automation-scope-back' not in rendered
        assert 'All Profiles' not in rendered
    assert ('data-kaori-automation-current-selection' in rendered) is (selected_id is not None)
    selecting = internal_tab != 'connections'
    assert ('data-kaori-automation-selector-summary' in rendered) is selecting
    assert ('automation-select-connection-heading' in rendered) is selecting
    assert ('No Connection Selected' in rendered) is (selecting and selected_id is None)
    assert 'data-kaori-infrastructure-automation-detail' not in rendered
