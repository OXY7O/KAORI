"""#5168: host identity enrollment is scoped, CSRF-guarded and non-executable."""

from __future__ import annotations

import ast
import re
from html import escape
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from flask import url_for
from jinja2 import ChoiceLoader, DictLoader
from sqlalchemy.exc import SQLAlchemyError

from app import create_app
from app.common.navigation import build_navigation_breadcrumb
from app.common.workspace_navigation import build_sidebar_navigation
from app.infrastructure_automation import host_routes
from app.infrastructure_automation.host_enrollment import (
    enroll_host_for_connection,
    host_revision,
    retire_host_for_connection,
    update_host_for_connection,
)
from app.infrastructure_automation.host_forms import AutomationHostEditForm, AutomationHostEnrollmentForm
from app.infrastructure_automation.host_registry import AutomationHostIntent, AutomationInventoryDenied
from app.infrastructure_automation.workspace import project_host_assets
from app.platform_operations.notifications import service as notification_service
from app.platform_operations.notifications.actors import system_actor_snapshot
from app.platform_operations.notifications.event_catalog import build_event_context, event_category_key
from app.platform_operations.notifications.feedback import pop_operational_feedback

ROOT = Path(__file__).resolve().parents[3]


def _connection(**changes):
    values = {
        'id': 17,
        'enabled': False,
        'environment': 'laboratory',
        'integration_type': 'configuration_automation',
        'provider_key': 'ansible',
        'lifecycle_status': 'active',
        'name': 'Source-only Ansible',
    }
    values.update(changes)
    return SimpleNamespace(**values)


def _assignment():
    host = SimpleNamespace(
        id='host-17',
        name='control-01',
        address='10.11.12.13',
        ssh_port=22,
        environment='laboratory',
        lifecycle_status='registered',
    )
    return SimpleNamespace(id=23, integration_instance_id=17, host=host, role='control_plane', enabled=True)


def test_source_only_connection_may_review_committed_host_without_execution():
    snapshot = project_host_assets(_connection(), [_assignment()])
    assert snapshot['state'] == 'requires_trust_admission'
    assert snapshot['pagination']['total_items'] == 1
    assert snapshot['rows'][0]['role'] == 'control_plane'
    assert snapshot['execution_authorized'] is False


@pytest.mark.parametrize(
    ('connection', 'role', 'name', 'address'),
    [
        (_connection(environment='production'), 'worker', 'worker-01', '10.1.2.3'),
        (_connection(provider_key='other'), 'worker', 'worker-01', '10.1.2.3'),
        (_connection(), 'etcd', 'worker-01', '10.1.2.3'),
        (_connection(), 'worker', 'node-01', '127.0.0.1'),
    ],
)
def test_invalid_host_scope_role_or_endpoint_denied_before_db_write(connection, role, name, address):
    with pytest.raises(AutomationInventoryDenied):
        enroll_host_for_connection(
            connection,
            AutomationHostIntent(name=name, environment='laboratory', address=address),
            role=role,
        )


def test_host_registration_is_a_separate_guarded_post_not_workspace_get():
    app = create_app('testing')
    endpoints = {rule.endpoint: rule for rule in app.url_map.iter_rules()}
    route = endpoints['platform_operations.infrastructure_automation_hosts.new']
    assert route.rule == '/platform-operations/infrastructure-automation/hosts/<int:connection_id>/new'
    assert 'GET' in route.methods and 'POST' in route.methods
    workspace = endpoints['platform_operations.infrastructure_automation.index']
    assert 'POST' not in workspace.methods
    template = (ROOT / 'app/templates/infrastructure_automation/host_enrollment.html').read_text()
    assert 'form.csrf_token' in template
    assert 'form.name' in template
    assert 'form.role' in template
    assert 'private_key' not in template
    assert 'password' not in template
    source = (ROOT / 'app/infrastructure_automation/host_routes.py').read_text()
    assert "@permission_required('integrations.manage')" in source
    assert "@permission_required('inventory.view')" in source
    for denied in ('ansible_runner.run', 'subprocess.run(', 'requests.post(', 'kubectl '):
        assert denied not in source


def test_revision_changes_when_host_name_role_or_endpoint_changes():
    assignment = _assignment()
    assignment.id = 23
    assignment.updated_at = None
    assignment.host.updated_at = None
    original = host_revision(assignment)
    assignment.host.name = 'control-02'
    renamed = host_revision(assignment)
    assignment.role = 'worker'
    reassigned = host_revision(assignment)
    assignment.host.address = '10.11.12.14'
    assert len(original) == 64
    assert len({original, renamed, reassigned, host_revision(assignment)}) == 4


def test_edit_and_retirement_fail_closed_before_any_db_write_on_cross_connection():
    assignment = _assignment()
    assignment.updated_at = None
    assignment.host.updated_at = None
    for mutation in ('edit', 'retire'):
        with pytest.raises(AutomationInventoryDenied):
            if mutation == 'edit':
                update_host_for_connection(
                    _connection(id=18),
                    assignment,
                    AutomationHostIntent(name='control-01', environment='laboratory', address='10.11.12.13'),
                    role='worker',
                    expected_revision=host_revision(assignment),
                )
            else:
                retire_host_for_connection(
                    _connection(id=18),
                    assignment,
                    expected_revision=host_revision(assignment),
                    confirmation='control-01',
                )


def test_edit_and_retire_http_routes_are_permission_guarded_and_retire_is_post_only():
    app = create_app('testing')
    endpoints = {rule.endpoint: rule for rule in app.url_map.iter_rules()}
    edit = endpoints['platform_operations.infrastructure_automation_hosts.edit']
    retire = endpoints['platform_operations.infrastructure_automation_hosts.retire']
    assert 'GET' in edit.methods and 'POST' in edit.methods
    assert 'GET' not in retire.methods and 'POST' in retire.methods
    source = (ROOT / 'app/infrastructure_automation/host_routes.py').read_text()
    # Assert every actual Blueprint handler has both guards, even when routes are added.
    handlers = {}
    for node in ast.parse(source).body:
        if not isinstance(node, ast.FunctionDef):
            continue
        if not any(
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Attribute)
            and isinstance(d.func.value, ast.Name)
            and d.func.value.id == 'bp'
            for d in node.decorator_list
        ):
            continue
        handlers[node.name] = {
            d.args[0].value
            for d in node.decorator_list
            if isinstance(d, ast.Call)
            and isinstance(d.func, ast.Name)
            and d.func.id == 'permission_required'
            and d.args
            and isinstance(d.args[0], ast.Constant)
        }
    assert {
        'new',
        'edit',
        'retire',
        'access_reference_picker',
        'link_access_reference',
        'credential_draft',
        'access_checker',
        'runtime_preparation',
    } <= handlers.keys()
    assert all({'integrations.manage', 'inventory.view'} <= permissions for permissions in handlers.values())
    preparation = endpoints['platform_operations.infrastructure_automation_hosts.runtime_preparation']
    assert 'GET' in preparation.methods and 'POST' in preparation.methods
    preparation_template = (ROOT / 'app/templates/infrastructure_automation/runtime_preparation.html').read_text()
    assert 'form.csrf_token' in preparation_template
    assert 'name="maker_id"' not in preparation_template
    assert 'name="checker_id"' not in preparation_template
    assert 'name="worker_identity"' not in preparation_template
    checker = endpoints['platform_operations.infrastructure_automation_hosts.access_checker']
    assert 'GET' in checker.methods and 'POST' in checker.methods
    checker_template = (ROOT / 'app/templates/infrastructure_automation/access_checker.html').read_text()
    assert 'form.csrf_token' in checker_template
    assert 'name="requester_id"' not in checker_template
    assert 'name="verifier_id"' not in checker_template
    draft = endpoints['platform_operations.infrastructure_automation_hosts.credential_draft']
    assert 'POST' in draft.methods and 'GET' not in draft.methods
    link = endpoints['platform_operations.infrastructure_automation_hosts.link_access_reference']
    assert 'POST' in link.methods and 'GET' not in link.methods
    decorators = source.split('/access-reference', 1)[1].split('def link_access_reference', 1)[0]
    picker = endpoints['platform_operations.infrastructure_automation_hosts.access_reference_picker']
    assert 'GET' in picker.methods and 'POST' not in picker.methods
    for permission in ('integrations.manage', 'inventory.view', 'secrets_pki.view'):
        assert f"@permission_required('{permission}')" in decorators
    assert "@permission_required('secrets_pki.use_automation_credential')" in source
    assert "@permission_required('roles.manage')" in source
    assert "@permission_required('users.manage')" in source
    edit_template = (ROOT / 'app/templates/infrastructure_automation/host_edit.html').read_text()
    shared = (ROOT / 'app/templates/infrastructure_automation/host_enrollment.html').read_text()
    retirement = (ROOT / 'app/templates/infrastructure_automation/_host_retirement.html').read_text()
    assert 'extends "infrastructure_automation/host_enrollment.html"' in edit_template
    assert 'form.csrf_token' in shared
    assert 'form.expected_revision' in shared
    assert 'csrf_token()' in retirement
    assert 'name="expected_revision"' in retirement
    assert 'name="confirm_name"' in retirement
    assert 'data-kaori-native-dialog' in retirement
    assert 'data-kaori-dialog-close' in retirement
    assert 'pattern="{{ host.name | replace(' in retirement
    assert 'data-kaori-exact-confirmation="{{ host.name }}"' in retirement
    assert "action_button.classes('critical')" in retirement
    assert 'password' not in shared + retirement and 'private_key' not in shared + retirement


@pytest.mark.parametrize('invalid_port', [False, True])
def test_host_registration_form_renders_scoped_context_and_accessible_feedback(invalid_port):
    app = create_app('testing')
    connection = _connection(name='Kubespray <Fixture>', environment='development')
    path = '/platform-operations/infrastructure-automation/hosts/17/new'
    with app.test_request_context(
        path,
        method='POST' if invalid_port else 'GET',
        data={'name': 'control-01', 'address': '10.11.12.13', 'ssh_port': '0', 'role': 'worker'}
        if invalid_port
        else None,
    ):
        form = AutomationHostEnrollmentForm()
        if invalid_port:
            assert not form.validate()
            assert form.ssh_port.errors
        loader = app.jinja_env.loader
        assert loader is not None
        # Exercise the real form and shared macros without loading unrelated shell state.
        environment = app.jinja_env.overlay(
            loader=ChoiceLoader(
                [DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}), loader]
            )
        )
        rendered = environment.get_template('infrastructure_automation/host_enrollment.html').render(
            connection=connection,
            form=form,
            error='Review the required host fields.' if invalid_port else None,
        )
        return_url = url_for(
            'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection.id
        )

    assert 'xl:col-span-8' in rendered and 'xl:col-span-4' in rendered
    assert 'Kubespray &lt;Fixture&gt;' in rendered and 'Development' in rendered
    assert 'Host Configuration' in rendered
    assert 'automation-host-identity-guide' in rendered
    assert 'automation-host-role-guide' in rendered
    assert 'automation-host-configuration-guide' not in rendered
    assert 'Host Registration Scope' in rendered
    assert 'Host Registration Flow' in rendered
    assert 'Open Ansible Connection' in rendered
    assert 'Host Configuration' in rendered
    assert 'Back to Inventory' in rendered
    assert 'data-kaori-related-workspace-card' in rendered
    assert 'aria-label="Host Registration Actions"' in rendered
    assert 'does not establish SSH trust or enable Provision/Run' in rendered
    assert 'data-operation-submit' in rendered
    assert 'data-loading-label="Registering Host"' in rendered
    assert f'href="{escape(return_url)}"' in rendered
    assert ('aria-describedby="ssh_port-help"' in rendered) is invalid_port
    assert 'Registration Boundary' in rendered
    assert rendered.count('type="submit"') == 1
    form_tag = rendered.split('<form ', 1)[1].split('>', 1)[0]
    rail_match = re.search(r'<aside\s+class="([^"]*)"\s+aria-label="Host Registration Guidance"', rendered)
    assert rail_match is not None
    rail_tag = rail_match.group(1)
    assert ('xl:items-stretch' in form_tag) is not invalid_port
    assert ('xl:items-start' in form_tag) is invalid_port
    assert ('xl:justify-between' in rail_tag) is not invalid_port
    assert ('xl:sticky' in rail_tag) is invalid_port
    assert (
        '<span class="block">Only approved non-production connections and Control Plane or Worker roles are accepted.</span>'
        in rendered
    )
    assert (
        '<span class="block">Host registration does not establish SSH trust or enable Provision/Run; '
        'separate admission is required.</span>' in rendered
    )
    assert ('Registration Unsuccessful' in rendered) is invalid_port
    if invalid_port:
        assert 'role="alert"' in rendered
        assert 'aria-invalid="true"' in rendered
        assert 'value="control-01"' in rendered
        assert 'value="10.11.12.13"' in rendered
        assert 'value="0"' in rendered
        assert 'selected value="worker"' in rendered
        assert str(form.ssh_port.errors[0]) in rendered


def test_host_registration_navigation_stays_in_infrastructure_automation():
    app = create_app('testing')
    endpoint = 'platform_operations.infrastructure_automation_hosts.new'
    principal = SimpleNamespace(
        is_authenticated=True,
        has_permission=lambda permission: permission in {'integrations.manage', 'inventory.view'},
    )
    with app.test_request_context('/platform-operations/infrastructure-automation/hosts/17/new'):
        sections = build_sidebar_navigation(endpoint, principal)
    operations = next(item for section in sections for item in section['items'] if item['key'] == 'operations_center')
    assert operations['active']
    assert any(
        capability['key'] == 'infrastructure_automation' and capability['active']
        for capability in operations['children']
    )
    breadcrumb = build_navigation_breadcrumb(endpoint)
    assert [item['label'] for item in breadcrumb] == [
        'Operations Center',
        'Infrastructure Automation',
        'Register Linux Host',
    ]


@pytest.mark.parametrize(
    ('action', 'event_type'),
    [
        ('new', 'automation_host_registered'),
        ('edit', 'automation_host_updated'),
        ('retire', 'automation_host_retired'),
    ],
)
def test_host_mutation_queues_one_committed_activity_receipt(monkeypatch, action, event_type):
    app = create_app('testing')
    connection = _connection()
    assignment = _assignment()
    host = assignment.host
    captured = []
    form = SimpleNamespace(
        validate_on_submit=lambda: True,
        name=SimpleNamespace(data=host.name),
        address=SimpleNamespace(data=host.address),
        ssh_port=SimpleNamespace(data=host.ssh_port),
        role=SimpleNamespace(data=assignment.role),
        expected_revision=SimpleNamespace(data='revision'),
        confirm_name=SimpleNamespace(data=host.name),
    )
    monkeypatch.setattr(host_routes, 'current_user', SimpleNamespace(id=42))
    monkeypatch.setattr(host_routes, 'get_enrollment_connection', lambda connection_id: connection)
    monkeypatch.setattr(host_routes, 'get_scoped_host_assignment', lambda *args, **kwargs: assignment)
    monkeypatch.setattr(host_routes, 'host_revision', lambda assignment: 'revision')
    monkeypatch.setattr(host_routes, 'AutomationHostEnrollmentForm', lambda: form)
    monkeypatch.setattr(host_routes, 'AutomationHostEditForm', lambda: form)
    monkeypatch.setattr(host_routes, 'AutomationHostRetirementForm', lambda: form)
    monkeypatch.setattr(host_routes, 'enroll_host_for_connection', lambda *args, **kwargs: host)
    monkeypatch.setattr(host_routes, 'update_host_for_connection', lambda *args, **kwargs: host)
    monkeypatch.setattr(host_routes, 'retire_host_for_connection', lambda *args, **kwargs: host)
    monkeypatch.setattr(notification_service, 'resolve_operational_actor', lambda **kwargs: system_actor_snapshot())
    monkeypatch.setattr(notification_service, 'persist_notification', lambda **kwargs: captured.append(kwargs))

    with app.test_request_context('/platform-operations/infrastructure-automation/hosts/17/new', method='POST'):
        handler = unwrap(getattr(host_routes, action))
        response = handler(17) if action == 'new' else handler(17, host.id)
        feedback = pop_operational_feedback()
        assert pop_operational_feedback() is None
        expected_url = url_for('platform_operations.infrastructure_automation.index', tab='inventory', connection_id=17)

    assert response.status_code == 302
    _assert_same_url(response.location, expected_url)
    assert len(captured) == 1
    event = captured[0]
    assert event['user_id'] == 42
    assert event['event_type'] == event_type
    assert event['status'] == 'success'
    assert event['deck_visible'] is True
    _assert_same_url(event['action_url'], expected_url)
    metadata = event['evidence'].metadata
    assert metadata is not None
    assert metadata['host_id'] == host.id
    assert metadata['host_name'] == host.name
    assert metadata['environment'] == connection.environment
    assert metadata['connection_id'] == connection.id
    assert metadata['provider'] == 'ansible'
    assert metadata['role'] == assignment.role
    assert event_category_key(event_type) == 'platform_operations'
    context = build_event_context(event_type, metadata, event['title'])
    assert context['target_type'] == 'Linux Host'
    assert context['target_name'] == host.name
    assert context['source_label'] == 'Infrastructure Automation'
    assert feedback is not None
    assert feedback['status'] == 'success'
    assert feedback['delivery'] == 'toast'
    assert feedback['activity_audit_saved'] is True
    assert feedback['notification_deck_visible'] is True
    _assert_same_url(feedback['view_url'], expected_url)


def _assert_same_url(actual, expected):
    actual_parts = urlsplit(actual)
    expected_parts = urlsplit(expected)
    assert actual_parts._replace(query='') == expected_parts._replace(query='')
    assert sorted(parse_qsl(actual_parts.query, keep_blank_values=True)) == sorted(
        parse_qsl(expected_parts.query, keep_blank_values=True)
    )


def test_edit_host_reuses_registration_form_without_retirement_dialog():
    app = create_app('testing')
    connection = _connection()
    assignment = _assignment()
    host = assignment.host
    host.id = '60d2fc37-aa5e-4518-bb6e-524fbc2c075d'
    with app.test_request_context('/platform-operations/infrastructure-automation/hosts/17/edit'):
        form = AutomationHostEditForm(
            data={
                'name': host.name,
                'address': host.address,
                'ssh_port': host.ssh_port,
                'role': assignment.role,
                'expected_revision': 'revision',
            }
        )
        loader = app.jinja_env.loader
        assert loader is not None
        environment = app.jinja_env.overlay(
            loader=ChoiceLoader(
                [DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}), loader]
            )
        )
        rendered = environment.get_template('infrastructure_automation/host_edit.html').render(
            connection=connection,
            host=host,
            form=form,
            error=None,
        )
    assert 'Edit Linux Host' in rendered
    assert 'Save Host Changes' in rendered
    assert 'Host Update Flow' in rendered
    assert 'xl:items-stretch' in rendered
    assert 'xl:justify-between' in rendered
    assert 'xl:col-span-8' in rendered and 'xl:col-span-4' in rendered
    assert 'data-kaori-native-dialog' not in rendered
    assert 'Retire Host' not in rendered
    assert 'automation-host-identity-guide' in rendered
    assert 'automation-host-role-guide' in rendered
    assert 'automation-host-configuration-guide' not in rendered
    assert rendered.count('type="submit"') == 1


def test_registry_retirement_dialog_renders_committed_target_and_revision():
    app = create_app('testing')
    connection = _connection()
    host = _assignment().host
    host.id = '60d2fc37-aa5e-4518-bb6e-524fbc2c075d'
    host.role = 'control_plane'
    host.revision = 'committed-revision'
    with app.test_request_context('/'):
        rendered = app.jinja_env.get_template('infrastructure_automation/_host_retirement.html').render(
            connection=connection, host=host, csrf_token=lambda: 'test-csrf'
        )
    assert f'id="automation-host-retirement-{host.id}"' in rendered
    assert 'data-kaori-native-dialog' in rendered
    assert 'pattern="control-01"' in rendered
    assert 'name="csrf_token" value="test-csrf"' in rendered
    assert 'name="expected_revision"' in rendered and 'value="committed-revision"' in rendered
    assert 'Retires inventory only; audit retained, host unchanged; re-review Plans.' in rendered
    assert 'Selected Host' in rendered
    assert rendered.count('data-kaori-retirement-panel') == 1
    assert (
        rendered.index('data-kaori-retirement-panel')
        < rendered.index('Selected Host')
        < rendered.index('Confirm Retirement')
    )
    assert rendered.count(f'id="retire-selected-host-{host.id}"') == 1
    assert 'Confirm Retirement' in rendered
    assert 'data-kaori-exact-confirmation="control-01"' in rendered
    assert 'Cancel keeps this host in inventory.' in rendered
    assert rendered.index('data-kaori-host-retirement-confirmation') < rendered.index('type="submit"')
    assert rendered.index('type="submit"') < rendered.index('aria-label="Host Retirement Actions"')
    assert 'Retirement Impact' in rendered
    assert 'placeholder="Enter host name"' in rendered
    assert 'max-w-3xl' in rendered
    assert rendered.count('type="submit"') == 1


@pytest.mark.parametrize(
    ('action', 'operation', 'service_name'),
    [
        ('new', 'registration', 'enroll_host_for_connection'),
        ('edit', 'update', 'update_host_for_connection'),
        ('retire', 'retirement', 'retire_host_for_connection'),
    ],
)
@pytest.mark.parametrize('failure', ['rejected', 'failed'])
def test_host_service_failure_records_no_success_and_queues_canonical_feedback(
    monkeypatch, action, operation, service_name, failure
):
    app = create_app('testing')
    connection = _connection()
    assignment = _assignment()
    host = assignment.host
    captured = []
    rollbacks = []
    form = SimpleNamespace(
        validate_on_submit=lambda: True,
        name=SimpleNamespace(data=host.name),
        address=SimpleNamespace(data=host.address),
        ssh_port=SimpleNamespace(data=host.ssh_port),
        role=SimpleNamespace(data=assignment.role),
        expected_revision=SimpleNamespace(data='revision'),
        confirm_name=SimpleNamespace(data='wrong-host'),
    )

    def fail(*args, **kwargs):
        if failure == 'rejected':
            raise AutomationInventoryDenied('Host operation was rejected.')
        raise SQLAlchemyError('private database diagnostic')

    monkeypatch.setattr(host_routes, 'current_user', SimpleNamespace(id=42))
    monkeypatch.setattr(host_routes, 'get_enrollment_connection', lambda connection_id: connection)
    monkeypatch.setattr(host_routes, 'get_scoped_host_assignment', lambda *args, **kwargs: assignment)
    monkeypatch.setattr(host_routes, 'host_revision', lambda assignment: 'revision')
    monkeypatch.setattr(host_routes, 'AutomationHostEnrollmentForm', lambda **kwargs: form)
    monkeypatch.setattr(host_routes, 'AutomationHostEditForm', lambda **kwargs: form)
    monkeypatch.setattr(host_routes, 'AutomationHostRetirementForm', lambda **kwargs: form)
    monkeypatch.setattr(host_routes, service_name, fail)
    monkeypatch.setattr(host_routes.db.session, 'rollback', lambda: rollbacks.append(True))
    monkeypatch.setattr(host_routes, 'render_template', lambda template, **kwargs: kwargs)
    monkeypatch.setattr(notification_service, 'resolve_operational_actor', lambda **kwargs: system_actor_snapshot())
    monkeypatch.setattr(notification_service, 'persist_notification', lambda **kwargs: captured.append(kwargs))

    with app.test_request_context('/platform-operations/infrastructure-automation/hosts/17/new', method='POST'):
        handler = unwrap(getattr(host_routes, action))
        response = handler(17) if action == 'new' else handler(17, host.id)
        feedback = pop_operational_feedback()
        assert pop_operational_feedback() is None

    assert rollbacks == [True]
    assert len(captured) == 1
    event = captured[0]
    assert event['event_type'] == f'automation_host_{operation}_{failure}'
    assert event['status'] == ('warning' if failure == 'rejected' else 'error')
    assert event['deck_visible'] is True
    assert feedback is not None
    assert feedback['status'] == event['status']
    assert feedback['delivery'] == 'toast'
    assert 'private database diagnostic' not in repr(feedback)
    assert 'private database diagnostic' not in repr(event)
    if action == 'retire':
        assert response.status_code == 302
    else:
        assert response['error']


def test_host_registry_uses_shared_identity_role_and_action_presentation():
    template = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    assert 'table_ui.title_cell(host.name' in template
    assert 'host.lifecycle_status | title' in template
    assert 'table_label.metadata_label(host.role' in template
    assert 'Private IPv4' in template
    assert 'table_ui.action_classes()' in template
    assert 'registry_ui.footer(' in template


def test_host_form_and_guidance_use_same_header_geometry_and_no_redundant_field_help():
    template = (ROOT / 'app/templates/infrastructure_automation/host_enrollment.html').read_text()
    flow = (ROOT / 'app/templates/components/info_flow.html').read_text()
    retirement = (ROOT / 'app/templates/infrastructure_automation/_host_retirement.html').read_text()
    assert "info_flow.card_header('Host Configuration'" in template
    assert 'card_header(title, description, icon, embedded)' in flow
    assert 'form_field.help(' not in template
    assert 'field.errors' in template
    assert "operational_callout.render('Registration Boundary'" in template
    assert "operational_callout.render('Plan Review Required'" in template
    assert 'detail_ui.evidence_grid(' not in retirement
    assert 'detail_ui.inline_detail_shell_classes()' in retirement
    assert 'detail_ui.header_identity_row()' in retirement
    assert 'detail_ui.stacked_detail_row(' in retirement
    assert 'form_action_bar.render(' in retirement
    assert 'data-kaori-retirement-panel' in retirement
    assert 'text-status-warning-text' in retirement


def test_runtime_preparation_delegates_only_session_checker_and_current_request(monkeypatch):
    from werkzeug.exceptions import HTTPException

    app = create_app('testing')
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    actor = SimpleNamespace(
        id=42,
        is_active=True,
        is_super_admin=True,
        auth_source='database',
        role_record=SimpleNamespace(
            is_active=True,
            permission_keys=lambda: {
                'integrations.manage',
                'inventory.view',
                'secrets_pki.view',
                'roles.manage',
                'users.manage',
            },
        ),
    )
    guard = 'a' * 64
    posture = {
        'status': 'super_review_required',
        'execution_authorized': False,
        'mutation_authorized': False,
        'selection': None,
        'request': {'requested_by': 7, 'request_fingerprint': guard},
        'may_ack': True,
        'withdrawal': None,
        'handoff': None,
    }
    calls = []
    monkeypatch.setattr(host_routes, 'review_enabled', lambda: True)
    monkeypatch.setattr(host_routes, 'current_user', actor)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(host_routes, 'has_recent_kaori_admission', lambda *args, **kwargs: True)
    monkeypatch.setattr(host_routes, 'get_enrollment_connection', lambda connection_id: _connection())
    monkeypatch.setattr(host_routes, 'is_source_only_inventory_preparation', lambda connection: True)
    monkeypatch.setattr(host_routes, 'begin_security_review_transaction', lambda: None)
    monkeypatch.setattr(host_routes, 'review_activation_handoff', lambda **kwargs: posture)
    monkeypatch.setattr(host_routes.db.session, 'rollback', lambda: None)
    feedback = []
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **kwargs: feedback.append(kwargs))
    monkeypatch.setattr(host_routes, 'acknowledge_remote_activation_request', lambda **kwargs: calls.append(kwargs))
    handler = unwrap(host_routes.runtime_preparation)
    data = {'operation': 'acknowledge', 'guard': guard}

    def denied(values, status):
        with app.test_request_context('/runtime-preparation', method='POST', data=values):
            with pytest.raises(HTTPException) as error:
                handler(17)
            assert error.value.code == status

    actor.is_super_admin = False
    denied(data, 403)
    actor.is_super_admin = True
    denied({**data, 'guard': 'b' * 64}, 409)
    denied({**data, 'operation': 'execute'}, 400)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: False)
    denied({**data, 'guard': 'b' * 64}, 409)
    with app.test_request_context('/runtime-preparation', method='POST', data=data):
        stale = handler(17)
    assert stale.status_code == 303 and 'runtime_review=1' in stale.location
    assert calls == []
    with app.test_request_context(
        '/runtime-preparation',
        method='POST',
        data=data,
        headers={'HX-Request': 'true', 'HX-Target': 'automation-runtime-preparation-slot'},
    ):
        fragment_stale = app.make_response(handler(17))
    assert fragment_stale.status_code == 204 and 'runtime_review=1' in fragment_stale.headers['HX-Redirect']
    assert calls == []
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: True)
    posture['may_ack'] = False
    denied(data, 409)
    posture['may_ack'] = True
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', True)
    denied(data, 400)
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    assert calls == []
    with app.test_request_context(
        '/runtime-preparation', method='POST', data={**data, 'maker_id': '999', 'checker_id': '999'}
    ):
        response = handler(17)
    assert response.status_code == 302
    assert 'tab=plans' in response.location and 'runtime_review=1' in response.location
    monkeypatch.setattr(host_routes, 'render_template', lambda *args, **kwargs: 'runtime-fragment')
    with app.test_request_context('/runtime-preparation'):
        direct = handler(17)
        assert direct.status_code == 302
        assert 'tab=plans' in direct.location and 'runtime_review=1' in direct.location
    with app.test_request_context(
        '/runtime-preparation', headers={'HX-Request': 'true', 'HX-Target': 'automation-runtime-preparation-slot'}
    ):
        assert handler(17) == ('runtime-fragment', 200, {'Cache-Control': 'no-store'})
    # Return to the exact modal and never use a caller-provided redirect.
    with app.test_request_context('/runtime-preparation?runtime_review_ref=' + 'e' * 64):
        assert 'runtime_review_ref=' + 'e' * 64 in handler(17).location
    with app.test_request_context('/runtime-preparation?runtime_review_ref=invalid'):
        with pytest.raises(HTTPException) as error:
            handler(17)
        assert error.value.code == 400
    rendered = []
    monkeypatch.setattr(
        host_routes, 'render_template', lambda *args, **kwargs: rendered.append(kwargs) or 'runtime-fragment'
    )
    with app.test_request_context(
        '/runtime-preparation?runtime_review_ref=' + 'e' * 64,
        headers={'HX-Request': 'true', 'HX-Target': 'automation-runtime-preparation-slot'},
    ):
        assert handler(17) == ('runtime-fragment', 200, {'Cache-Control': 'no-store'})
    assert rendered[-1]['review_changed'] is True and rendered[-1]['confirm_ref'] is None
    assert feedback[-1]['status'] == 'success'
    assert feedback[-1]['message'] == 'Decision recorded.'
    assert calls == [{'connection_id': 17, 'maker_id': 7, 'checker_id': 42, 'request_fingerprint': guard}]


def test_host_access_reference_post_never_accepts_key_material(monkeypatch):
    from uuid import UUID

    from werkzeug.exceptions import HTTPException

    app = create_app('testing')
    host_id = UUID('00000000-0000-4000-8000-000000000001')
    fields = {
        'csrf_token': 'test',
        'host_revision': 'a' * 64,
        'scope_ref': '00000000-0000-4000-8000-000000000002',
        'secret_identity_id': '00000000-0000-4000-8000-000000000003',
        'secret_version': '1',
        'host_key_digest': 'sha256:' + 'b' * 64,
    }
    monkeypatch.setattr(host_routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(host_routes, 'has_recent_kaori_admission', lambda *args, **kwargs: True)
    monkeypatch.setattr(host_routes, 'validate_csrf', lambda value: None)
    monkeypatch.setattr(host_routes, 'current_user', SimpleNamespace(id=9))
    monkeypatch.setattr(host_routes, 'url_for', lambda *args, **kwargs: '/plans')
    monkeypatch.setattr(host_routes, 'queue_transient_feedback', lambda **kwargs: None)
    seen = []
    monkeypatch.setattr(host_routes, 'record_host_access_reference', lambda **kwargs: seen.append(kwargs))
    handler = unwrap(host_routes.link_access_reference)
    with app.test_request_context(method='POST', data={**fields, 'private_key': 'must-not-be-accepted'}):
        with pytest.raises(HTTPException) as denial:
            handler(17, host_id)
        assert denial.value.code == 400
    assert seen == []
    with app.test_request_context(method='POST', data=fields):
        assert handler(17, host_id).status_code == 303
    assert len(seen) == 1
    assert seen[0]['actor_id'] == 9
    assert seen[0]['intent'].host_id == str(host_id)
    assert seen[0]['allow_source_only_preparation'] is True
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: False)
    from flask import abort

    monkeypatch.setattr(host_routes, '_reference_identity_required', lambda *_a, **_kw: abort(403))
    with app.test_request_context(method='POST', data=fields):
        with pytest.raises(HTTPException) as denial:
            handler(17, host_id)
        assert denial.value.code == 403
    assert len(seen) == 1


def test_credential_picker_only_renders_scoped_metadata(monkeypatch):
    from uuid import UUID

    app = create_app('testing')
    loader = app.jinja_loader
    assert loader is not None
    app.jinja_loader = ChoiceLoader(
        [DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}), loader]
    )
    host_id = UUID('00000000-0000-4000-8000-000000000001')
    conn = _connection(
        readiness_status='validation_required',
        metadata_json={'execution_enabled': False, 'mutation_authorized': False},
    )
    assignment = SimpleNamespace(id=8, host=SimpleNamespace(name='test-master'))
    monkeypatch.setattr(host_routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(host_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(host_routes, 'has_recent_kaori_admission', lambda *args, **kwargs: True)
    monkeypatch.setattr(host_routes, 'current_user', SimpleNamespace(id=9))
    monkeypatch.setattr(host_routes, 'get_enrollment_connection', lambda connection_id: conn)
    monkeypatch.setattr(host_routes, '_scoped_assignment', lambda *args: assignment)
    monkeypatch.setattr(host_routes, 'host_revision', lambda value: 'a' * 64)
    monkeypatch.setattr(host_routes.db.session, 'get', lambda *args: None)
    monkeypatch.setattr(host_routes, 'ssh_import_review_status', lambda *args, **kwargs: 'pending')
    seen = []
    choices = []
    monkeypatch.setattr(
        host_routes,
        'available_host_access_references',
        lambda **kwargs: seen.append(kwargs) or choices,
    )
    handler = unwrap(host_routes.access_reference_picker)
    with app.test_request_context():
        empty = handler(17, host_id).get_data(as_text=True)
        assert 'SSH import review pending' in empty
        assert 'name="secret_version"' not in empty
        choices.append(
            {
                'scope_ref': 'scope',
                'secret_identity_id': 'identity',
                'version': 2,
                'mount': 'lab-credentials',
                'provider': 'openbao',
                'fingerprint_hint': 'aabbccddeeff',
            }
        )
        html = handler(17, host_id).get_data(as_text=True)
        assert (
            'OpenBao · Provider Metadata · Ref aabbccddeeff · v2' in html and 'name="secret_version" value="2"' in html
        )
        assert 'lab-credentials' not in html  # Internal mount is intentionally not exposed in the picker.
        assert 'name="private_key"' not in html and 'type="file"' not in html
    assert seen[0]['actor_id'] == 9
    assert seen[0]['connection'] is conn


def test_reference_accepts_canonical_openssh_sha256_fingerprint():
    import base64

    fingerprint = bytes(range(32))
    openssh = base64.b64encode(fingerprint).decode().rstrip('=')
    canonical = 'sha256:' + fingerprint.hex()
    assert host_routes._host_reference_digest(canonical) == canonical
    assert host_routes._host_reference_digest('SHA256:' + openssh) == canonical
    for invalid in (
        'SHA256:' + openssh + '=',
        'SHA256:' + 'A' * 42 + 'B',
        'SHA256:' + openssh[:-1],
        'MD5:00:01',
        'ssh-ed25519 AAAA',
        '-----BEGIN OPENSSH PRIVATE KEY-----',
    ):
        assert host_routes._host_reference_digest(invalid) is None


@pytest.mark.parametrize(
    'suffix',
    [
        '&connection_id=18',
        '&ssh_import_event=1',
        '&review_event=1',
        '&review_plan=' + 'a' * 64,
        '&technical_review=1',
        '&runtime_review=1',
        '&runtime_review_ref=' + 'b' * 64,
    ],
)
def test_runtime_modal_deep_link_rejects_mixed_or_duplicate_context(monkeypatch, suffix):
    from unittest.mock import Mock

    from werkzeug.exceptions import NotFound

    from app.infrastructure_automation import routes

    app = create_app('testing')
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=42, username='super', has_permission=lambda _: True))
    monkeypatch.setattr(routes, 'is_local_break_glass', lambda *_: True)
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    marker = Mock(side_effect=AssertionError('Mixed runtime context reached workspace selection'))
    monkeypatch.setattr(routes, 'build_automation_workspace', marker)
    target = '/?tab=plans&connection_id=17&runtime_review=1&runtime_review_ref=' + 'e' * 64 + suffix
    with app.test_request_context(target), pytest.raises(NotFound):
        unwrap(routes.index)()
    marker.assert_not_called()


@pytest.mark.parametrize(
    'suffix',
    [
        '&connection_id=18',
        '&ssh_import_event=1',
        '&review_event=1',
        '&review_plan=' + 'a' * 64,
        '&technical_review=1',
        '&runtime_review=1',
        '&access_reference_host=00000000-0000-4000-8000-000000000002',
        '&access_reference_ref=' + 'b' * 64,
        '&choose_scope=1',
    ],
)
def test_reference_deep_link_rejects_duplicate_and_mixed_context(monkeypatch, suffix):
    from unittest.mock import Mock

    from werkzeug.exceptions import NotFound

    from app.infrastructure_automation import routes

    app = create_app('testing')
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=42, has_permission=lambda _: True))
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    check = Mock(side_effect=AssertionError('Invalid link reached scoped target resolver'))
    monkeypatch.setattr(routes, 'reference_confirmation_ref', check)
    target = (
        '/?tab=plans&connection_id=17&access_reference_host=00000000-0000-4000-8000-000000000001&access_reference_ref='
        + 'e' * 64
        + suffix
    )
    with app.test_request_context(target), pytest.raises(NotFound):
        unwrap(routes.index)()
    check.assert_not_called()


def test_reference_deep_link_does_not_select_another_host_when_current_host_unavailable(monkeypatch):
    from unittest.mock import Mock

    from app.infrastructure_automation import routes

    app = create_app('testing')
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=42, has_permission=lambda _: True))
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    guard = Mock(return_value=None)
    monkeypatch.setattr(routes, 'reference_confirmation_ref', guard)
    monkeypatch.setattr(
        routes, 'build_automation_workspace', Mock(side_effect=AssertionError('Unavailable host opened another modal'))
    )
    target = '/?tab=plans&connection_id=17&access_reference_host=00000000-0000-4000-8000-000000000001'
    with app.test_request_context(target):
        result = unwrap(routes.index)()
    assert result.status_code == 303 and 'connection_id=17' in result.location
    assert 'access_reference_host' not in result.location
    assert guard.call_args.args[:2] == (17, '00000000-0000-4000-8000-000000000001')


@pytest.mark.parametrize(
    'suffix',
    [
        '&connection_id=18',
        '&ssh_import_event=1',
        '&review_event=1',
        '&review_plan=' + 'a' * 64,
        '&technical_review=1',
        '&review_ref=' + 'b' * 64,
        '&runtime_review=1',
        '&access_reference_host=00000000-0000-0000-0000-000000000001',
        '&choose_scope=1',
    ],
)
def test_technical_modal_deep_link_rejects_mixed_or_duplicate_context(monkeypatch, suffix):
    from unittest.mock import Mock

    from werkzeug.exceptions import NotFound

    from app.infrastructure_automation import routes

    app = create_app('testing')
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=42, username='super', has_permission=lambda _: True))
    monkeypatch.setattr(routes, 'is_local_break_glass', lambda *_: True)
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    marker = Mock(side_effect=AssertionError('Mixed Technical Review context reached workspace selection'))
    monkeypatch.setattr(routes, 'build_automation_workspace', marker)
    target = '/?tab=plans&connection_id=17&technical_review=1&review_ref=' + 'e' * 64 + suffix
    with app.test_request_context(target), pytest.raises(NotFound):
        unwrap(routes.index)()
    marker.assert_not_called()


@pytest.mark.parametrize(
    'suffix',
    [
        '&connection_id=18',
        '&ssh_import_event=24',
        '&ssh_import_ref=' + 'a' * 64,
        '&technical_review=1',
        '&runtime_review=1',
        '&review_plan=' + 'b' * 64,
        '&review_event=1',
        '&choose_scope=1',
    ],
)
def test_ssh_import_modal_rejects_mixed_and_duplicate_context(monkeypatch, suffix):
    from unittest.mock import Mock

    from werkzeug.exceptions import NotFound

    from app.infrastructure_automation import routes

    app = create_app('testing')
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=42, username='super', has_permission=lambda _: True))
    monkeypatch.setattr(routes, 'is_local_break_glass', lambda *_: True)
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    marker = Mock(side_effect=AssertionError('Mixed SSH import context reached workspace selection'))
    monkeypatch.setattr(routes, 'build_automation_workspace', marker)
    target = '/?tab=plans&connection_id=17&ssh_import_event=23&ssh_import_ref=' + 'e' * 64 + suffix
    with app.test_request_context(target), pytest.raises(NotFound):
        unwrap(routes.index)()
    marker.assert_not_called()


@pytest.mark.parametrize(
    'suffix',
    [
        '&connection_id=18',
        '&ssh_import_event=23',
        '&review_plan=' + 'a' * 64,
        '&preflight_ref=' + 'b' * 64,
        '&technical_review=1',
        '&runtime_review=1',
        '&access_reference_host=00000000-0000-0000-0000-000000000001',
    ],
)
def test_prerequisite_context_rejects_mixed_and_duplicate_links(monkeypatch, suffix):
    from unittest.mock import Mock

    from werkzeug.exceptions import NotFound

    from app.infrastructure_automation import routes

    app = create_app('testing')
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=42, username='super', has_permission=lambda _: True))
    marker = Mock(side_effect=AssertionError('Mixed prerequisite context reached workspace selection'))
    monkeypatch.setattr(routes, 'build_automation_workspace', marker)
    target = '/?tab=plans&connection_id=17&preflight_ref=' + 'e' * 64 + suffix
    with app.test_request_context(target), pytest.raises(NotFound):
        unwrap(routes.index)()
    marker.assert_not_called()
