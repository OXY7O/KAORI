"""Local review of the first EE reference, never runtime admission (#6396)."""

from __future__ import annotations

import re
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import render_template

from app import create_app
from app.common.kubespray_contracts import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    KUBESPRAY_RELEASE,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
)
from app.integrations.orchestration.configuration_automation.providers.ansible import service
from app.integrations.orchestration.configuration_automation.providers.ansible.contract import AnsibleConnectionInput
from app.integrations.orchestration.configuration_automation.providers.ansible.forms import (
    AnsibleSourceConnectionForm,
    _ansible_connection_form_values,
)
from app.models.integration import IntegrationInstance


def _connection():
    return IntegrationInstance(
        id=2,
        name='Kubespray Lab',
        description='Source only',
        environment='development',
        integration_type='configuration_automation',
        provider_key='ansible',
        adapter_key='ansible_runner',
        enabled=False,
        lifecycle_status='active',
        readiness_status='validation_required',
        metadata_json={
            'profile_key': PROFILE_KEY,
            'source_provider': 'github',
            'source_repository': REPOSITORY,
            'source_sha': SOURCE_CANDIDATE_SHA,
            'ansible_core_version': ANSIBLE_CORE_VERSION,
            'ansible_runner_version': ANSIBLE_RUNNER_VERSION,
            'kubespray_release': KUBESPRAY_RELEASE,
            'source_validation': {
                'status': 'source_checked',
                'repository': REPOSITORY,
                'revision': SOURCE_CANDIDATE_SHA,
                'profile_key': PROFILE_KEY,
                'checked_files': 5,
                'operation_authorized': False,
            },
            'execution_environment_digest': None,
            'execution_enabled': False,
            'mutation_authorized': False,
            'inventory_status': 'not_collected',
        },
    )


@pytest.fixture
def isolated_registry(monkeypatch):
    models = {}
    for name in (
        'AutomationInventoryAssignment',
        'AutomationHostAccessBinding',
        'AutomationHostTrustRevision',
        'AutomationCredentialScopeTarget',
        'IntegrationBinding',
        'JobExecution',
        'AutomationRunTargetClaim',
    ):
        model = MagicMock()
        model.query.filter_by.return_value.first.return_value = None
        model.query.filter.return_value.first.return_value = None
        models[name] = model
        monkeypatch.setattr(service, name, model)
    assignments = [
        SimpleNamespace(
            id=i,
            role='control_plane' if i == 1 else 'worker',
            enabled=True,
            host=SimpleNamespace(environment='development', lifecycle_status='registered'),
        )
        for i in range(1, 4)
    ]
    query = models['AutomationInventoryAssignment'].query.filter_by.return_value
    query.first.return_value = assignments[0]
    query.all.return_value = assignments
    return models, assignments


def test_registry_intent_permits_first_reference_but_not_full_revision(isolated_registry):
    connection = _connection()
    assert not service.source_update_allowed(connection)
    assert service.initial_ee_reference_update_allowed(connection)


@pytest.mark.parametrize(
    ('model_name', 'method'),
    [
        ('AutomationHostAccessBinding', 'filter'),
        ('AutomationHostTrustRevision', 'filter'),
        ('AutomationCredentialScopeTarget', 'filter_by'),
        ('IntegrationBinding', 'filter_by'),
        ('JobExecution', 'filter_by'),
        ('AutomationRunTargetClaim', 'filter_by'),
    ],
)
def test_operational_dependencies_block_first_reference(isolated_registry, model_name, method):
    models, _ = isolated_registry
    getattr(models[model_name].query, method).return_value.first.return_value = object()
    assert not service.initial_ee_reference_update_allowed(_connection())


@pytest.mark.parametrize(
    ('key', 'value'),
    [
        ('execution_environment_digest', 'sha256:' + 'a' * 64),
        ('execution_enabled', True),
        ('mutation_authorized', True),
        ('inventory_status', 'collected'),
        ('local_inventory_store_receipt', {}),
        ('source_validation', {}),
    ],
)
def test_existing_reference_or_changed_metadata_blocks_first_reference(isolated_registry, key, value):
    connection = _connection()
    connection.metadata_json = {**connection.metadata_json, key: value}
    assert not service.initial_ee_reference_update_allowed(connection)


def test_host_scope_mismatch_blocks_first_reference(isolated_registry):
    _, assignments = isolated_registry
    assignments[0].host.environment = 'production'
    assert not service.initial_ee_reference_update_allowed(_connection())


def test_only_initial_reference_may_change():
    connection = _connection()
    values = AnsibleConnectionInput(
        name=connection.name,
        description=connection.description,
        environment=connection.environment,
        profile_key=PROFILE_KEY,
        repository=REPOSITORY,
        revision=SOURCE_CANDIDATE_SHA,
        ansible_core_version=ANSIBLE_CORE_VERSION,
        ansible_runner_version=ANSIBLE_RUNNER_VERSION,
        kubespray_release=KUBESPRAY_RELEASE,
        execution_environment_digest='sha256:' + 'a' * 64,
    )
    assert service.initial_ee_reference_values_allowed(connection, values)
    for altered in (
        replace(values, name='Other'),
        replace(values, description=None),
        replace(values, environment='laboratory'),
        replace(values, revision='b' * 40),
        replace(values, execution_environment_digest=None),
    ):
        assert not service.initial_ee_reference_values_allowed(connection, altered)


def test_reference_form_locks_identity_but_keeps_source_validation(monkeypatch):
    app = create_app('testing')
    app.config['WTF_CSRF_ENABLED'] = False
    principal = SimpleNamespace(
        id=None, is_authenticated=False, username='ui-test', role_name='Viewer', has_permission=lambda _: False
    )
    monkeypatch.setattr('flask_login.utils._get_user', lambda: principal)
    connection = _connection()
    with app.test_request_context('/integrations/ansible/connections/2/configure'):
        form = AnsibleSourceConnectionForm(data=_ansible_connection_form_values(connection))
        rendered = render_template(
            'integrations/orchestration/configuration_automation/providers/ansible/form.html',
            form=form,
            configure_mode=True,
            edit_allowed=True,
            ee_reference_only=True,
            configuration_scope='scope',
            connection=connection,
        )
    assert 'Record the first EE digest reference' in rendered
    assert 'Validate Source' in rendered
    assert 'Save Changes' in rendered
    assert 'data-kaori-ansible-immutable-configuration' not in rendered
    for name in ('name', 'repository', 'revision'):
        field = re.search(r'<input\b[^>]*\bid="' + name + r'"[^>]*>', rendered)
        assert field is not None and 'readonly' in field.group()
    digest = re.search(r'<input\b[^>]*\bid="execution_environment_digest"[^>]*>', rendered)
    assert digest is not None and 'readonly' not in digest.group()
    assert 'saving does not admit the worker or authorize execution' in rendered
