"""Issue #4834 functional HTTP registration proof backed by temporary PostgreSQL.

Only run when a dedicated TEST_DATABASE_URL is supplied by the pre-admission
GitHub Actions service container; never connect to a developer/production DB.
"""

from __future__ import annotations

import os
import re
from types import SimpleNamespace

import pytest

from app import create_app
from app.extensions.db import db
from app.integrations import routes
from app.integrations.source_control.source_control.providers.github.public_automation_source import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    KUBESPRAY_RELEASE,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
    PublicSourceEvidence,
)
from app.models.automation import AutomationHostAsset, AutomationInventoryAssignment
from app.models.integration import IntegrationBinding, IntegrationInstance
from app.platform_operations.notifications.service import create_transient_feedback

pytestmark = pytest.mark.skipif(
    not os.environ.get('TEST_DATABASE_URL', '').startswith('postgresql://'),
    reason='Requires a dedicated temporary PostgreSQL TEST_DATABASE_URL',
)


@pytest.fixture
def app(monkeypatch):
    application = create_app('testing')
    application.config['WTF_CSRF_ENABLED'] = False
    with application.app_context():
        db.create_all()
    principal = SimpleNamespace(
        id=1,
        is_authenticated=True,
        username='ansible-test-operator',
        role_name='super_admin',
        has_permission=lambda _: True,
    )
    monkeypatch.setattr('flask_login.utils._get_user', lambda: principal)

    def fake_activity(**payload):
        # Use the real toast transport while isolating Audit persistence from
        # this database-backed registration test; policy is asserted separately.
        return create_transient_feedback(
            status=payload['status'],
            title=payload['title'],
            message=payload['message'],
            action_url=payload.get('action_url'),
            action_label=payload.get('action_label', 'View details'),
            action_icon=payload.get('action_icon', 'arrow-up-right'),
            queue_feedback=payload.get('queue_feedback', False),
        )

    monkeypatch.setattr(routes, 'record_operational_activity', fake_activity)
    monkeypatch.setattr(
        routes,
        'verify_public_kubespray_source',
        lambda repo, sha: (
            PublicSourceEvidence(
                repository=REPOSITORY,
                revision=SOURCE_CANDIDATE_SHA,
                tree_sha='a' * 40,
                profile_key=PROFILE_KEY,
                checked_files=5,
                observed_at='2026-11-15T12:00:00+00:00',
            )
            if repo == REPOSITORY and sha == SOURCE_CANDIDATE_SHA
            else (_ for _ in ()).throw(ValueError('Invalid source'))
        ),
    )
    yield application
    with application.app_context():
        db.session.remove()
        db.drop_all()


def _input(**overrides):
    data = {
        'name': 'Kubespray Lab',
        'description': 'Approved source only',
        'environment': 'laboratory',
        'profile_key': PROFILE_KEY,
        'repository': REPOSITORY,
        'revision': SOURCE_CANDIDATE_SHA,
        'ansible_core_version': ANSIBLE_CORE_VERSION,
        'ansible_runner_version': ANSIBLE_RUNNER_VERSION,
        'kubespray_release': KUBESPRAY_RELEASE,
        'execution_environment_digest': '',
    }
    return {**data, **overrides}


def test_choose_validate_save_manage_with_canonical_database(app):
    client = app.test_client()
    assert client.get('/integrations/ansible').status_code == 200
    choose = client.get('/integrations/ansible/profiles')
    assert choose.status_code == 200
    assert b'Kubernetes Lifecycle' in choose.data

    registration = client.get('/integrations/ansible/connections/new')
    assert registration.status_code == 200
    assert b'Validate Source' in registration.data
    # The profile supplies the pre-reviewed source; name is still operator input.
    name_field = re.search(rb'<input\b[^>]*\bid="name"[^>]*>', registration.data)
    assert name_field is not None
    assert b'placeholder="Kubespray Development"' in name_field.group()
    assert not re.search(rb'\bvalue="[^"]+"', name_field.group())
    for field_name, pinned_value in (
        (b'repository', REPOSITORY.encode()),
        (b'revision', SOURCE_CANDIDATE_SHA.encode()),
    ):
        field = re.search(rb'<input\b[^>]*\bid="' + field_name + rb'"[^>]*>', registration.data)
        assert field is not None, field_name
        assert b'value="' + pinned_value + b'"' in field.group()
        assert b'readonly' in field.group()
    assert b'ansible-git-source-validation-guide' in registration.data
    assert b'You do not need to paste a SHA.' not in registration.data
    assert b'No image reference recorded' in registration.data
    details = re.search(rb'<details\b[^>]*aria-label="Ansible execution image"[^>]*>', registration.data)
    assert details is not None and not re.search(rb'\sopen(?=\s|>)', details.group())

    missing_source = client.post(
        '/integrations/ansible/connections/new',
        data={**_input(repository='', revision=''), 'action': 'test'},
    )
    assert missing_source.status_code == 200
    assert b'Review required fields' in missing_source.data
    assert b'data-operational-toast' in missing_source.data
    assert b'id="ansible-proof-field"' in missing_source.data

    invalid = client.post(
        '/integrations/ansible/connections/new', data={**_input(repository='evil/secret'), 'action': 'test'}
    )
    assert invalid.status_code == 200
    assert b'does not match' in invalid.data
    assert b'data-operational-toast' in invalid.data
    rejected_repository = re.search(rb'<input\b[^>]*\bid="repository"[^>]*>', invalid.data)
    assert rejected_repository is not None
    assert b'value="evil/secret"' in rejected_repository.group()

    checked = client.post('/integrations/ansible/connections/new', data={**_input(), 'action': 'test'})
    assert checked.status_code == 200
    assert b'data-operational-toast' in checked.data
    assert b'Ansible Source Validated' in checked.data
    match = re.search(rb'id="ansible-proof-field"[^>]*value="([^"]+)"', checked.data)
    assert match, 'source validation must render a signed proof for Save'
    token = match.group(1).decode()

    altered = client.post(
        '/integrations/ansible/connections/new',
        data={
            **_input(name='Modified'),
            'source_test_proof': token,
            'action': 'save',
        },
    )
    assert altered.status_code == 200
    assert b'Re-run Validate Source' in altered.data
    assert b'data-operational-toast' in altered.data

    saved = client.post(
        '/integrations/ansible/connections/new',
        data={
            **_input(),
            'source_test_proof': token,
            'action': 'save',
        },
        follow_redirects=False,
    )
    assert saved.status_code == 302
    with app.app_context():
        rows = IntegrationInstance.query.filter_by(integration_type='configuration_automation').all()
        assert len(rows) == 1
        row = rows[0]
        assert row.provider_key == 'ansible'
        assert row.adapter_key == 'ansible_runner'
        assert row.enabled is False
        assert row.readiness_status == 'validation_required'
        assert row.metadata_json['source_validation']['checked_files'] == 5
        assert row.metadata_json['execution_enabled'] is False
        assert row.metadata_json['mutation_authorized'] is False
        identity = row.id

    detail = client.get(f'/integrations/ansible/connections/{identity}')
    assert detail.status_code == 200
    for expected in (
        b'Configuration',
        b'Validation &amp; Capabilities',
        b'Runtime &amp; History',
        b'Inventory &amp; Lifecycle',
        b'No committed execution history',
    ):
        assert expected in detail.data
    capability_url = f'/integrations/ansible/connections/{identity}'
    capability_page = client.get(
        capability_url,
        query_string={'tab': 'validation', 'capability_page': 2},
        headers={'HX-Request': 'true', 'HX-Target': 'ansible-operation-registry'},
    )
    assert capability_page.status_code == 200
    assert b'data-kaori-ansible-capability-registry' in capability_page.data
    assert capability_page.data.count(b'data-kaori-capability-record>') == 5
    assert b'ansible-validation-workspace' not in capability_page.data
    filtered = client.get(
        capability_url,
        query_string={'tab': 'validation', 'capability_q': 'SSH'},
        headers={'HX-Request': 'true', 'HX-Target': 'ansible-operation-registry'},
    )
    assert filtered.status_code == 200
    assert filtered.data.count(b'data-kaori-capability-record>') == 1
    assert b'ansible-capability-preflight' in filtered.data
    assert b'Clear Filters' in filtered.data
    for view in ('capabilities', 'preflight', 'compatibility'):
        validation = client.get(capability_url, query_string={'tab': 'validation', 'validation_view': view})
        assert validation.status_code == 200
        assert f'id="ansible-validation-panel-{view}"'.encode() in validation.data
    source_detail = client.get(
        capability_url,
        query_string={'tab': 'validation', 'capability_q': 'Source Validation'},
        headers={'HX-Request': 'true', 'HX-Target': 'ansible-operation-registry'},
    )
    assert source_detail.status_code == 200
    assert b'data-kaori-ansible-source-verification-evidence' in source_detail.data
    configure_url = f'/integrations/ansible/connections/{identity}/configure'
    assert configure_url.encode() in detail.data
    assert b'ansible-configure-connection-dialog' not in detail.data
    configuration = client.get(configure_url)
    assert configuration.status_code == 200
    assert b'data-kaori-provider-edit-hero' in configuration.data
    assert b'Edit Connection' in configuration.data
    assert b'Save Changes' in configuration.data
    assert b'Validate Source' in configuration.data
    assert b'id="ansible-source-registration-form"' in configuration.data
    assert b'id="ansible-proof-field"' in configuration.data
    assert b'Register Replacement Connection' not in configuration.data
    revision_field = re.search(rb'<input\b[^>]*\bid="revision"[^>]*>', configuration.data)
    assert revision_field is not None
    assert b'value="' + SOURCE_CANDIDATE_SHA.encode() + b'"' in revision_field.group()
    assert b'readonly' not in revision_field.group()
    assert client.post(configure_url, data={'revision': 'f' * 40}).status_code == 409
    assert client.get('/integrations/ansible/connections/0/configure').status_code == 404
    with app.app_context():
        current = db.session.get(IntegrationInstance, identity)
        assert current.metadata_json['source_sha'] == SOURCE_CANDIDATE_SHA
        assert current.metadata_json['execution_enabled'] is False
        assert current.metadata_json['mutation_authorized'] is False
        assert IntegrationInstance.query.filter_by(integration_type='configuration_automation').count() == 1
    registry = client.get('/integrations/ansible')
    assert b'Kubespray Lab' in registry.data
    assert b'Validation Required' in registry.data

    # The validation tab uses a CSRF-protected POST for independent source readback.
    source_token = re.search(rb'name="csrf_token" value="([^"]+)"', detail.data)
    assert source_token
    denied_recheck = client.post(f'/integrations/ansible/connections/{identity}/validate-source', data={})
    assert denied_recheck.status_code == 400
    source_recheck = client.post(
        f'/integrations/ansible/connections/{identity}/validate-source',
        data={'csrf_token': source_token.group(1).decode()},
        follow_redirects=False,
    )
    assert source_recheck.status_code == 302
    assert source_recheck.location.endswith(f'/integrations/ansible/connections/{identity}#validation')
    with app.app_context():
        current = db.session.get(IntegrationInstance, identity)
        assert current.metadata_json['source_validation']['checked_files'] == 5
        assert current.metadata_json['execution_enabled'] is False
        assert current.metadata_json['mutation_authorized'] is False
    partial_recheck = client.post(
        f'/integrations/ansible/connections/{identity}/validate-source',
        data={'csrf_token': source_token.group(1).decode()},
        headers={
            'HX-Request': 'true',
            'HX-Target': 'ansible-validation-workspace',
            'HX-Current-URL': f'http://localhost/integrations/ansible/connections/{identity}?tab=validation&validation_view=preflight',
        },
    )
    assert partial_recheck.status_code == 200
    assert b'id="ansible-connection-workspace"' not in partial_recheck.data
    assert b'id="ansible-validation-workspace"' in partial_recheck.data
    assert re.search(
        rb'id="ansible-validation-tab-badge"[^>]*hx-swap-oob="innerHTML"[^>]*>Source Checked',
        partial_recheck.data,
    )
    assert re.search(rb'id="ansible-detail-hero"[^>]*hx-swap-oob="outerHTML"', partial_recheck.data)
    assert b'id="ansible-panel-configuration" hx-swap-oob="innerHTML"' in partial_recheck.data
    assert b'id="ansible-review-plan" hx-swap-oob="innerHTML"' in partial_recheck.data
    assert partial_recheck.data.count(b'hx-swap-oob="beforeend:#operational-toast-stack"') == 1
    assert b'hx-swap-oob="beforeend:#operational-toast-stack"' in partial_recheck.data
    assert re.search(rb'id="ansible-validation-nav-preflight"[^>]*aria-current="page"', partial_recheck.data)
    assert b'<html' not in partial_recheck.data
    view = client.get(
        capability_url,
        query_string={'tab': 'validation', 'validation_view': 'compatibility'},
        headers={'HX-Request': 'true', 'HX-Target': 'ansible-validation-content'},
    )
    assert view.status_code == 200
    assert re.search(rb'id="ansible-validation-nav-compatibility"[^>]*aria-current="page"', view.data)
    assert b'id="ansible-review-plan" hx-swap-oob="innerHTML"' in view.data
    assert b'data-kaori-tab-variant="content-tabs-server"' in view.data
    assert b'<html' not in view.data
    for qualification_view in ('preflight', 'compatibility'):
        target = f'ansible-{qualification_view}-registry'
        registry_response = client.get(
            capability_url,
            query_string={'tab': 'validation', 'validation_view': qualification_view},
            headers={'HX-Request': 'true', 'HX-Target': target},
        )
        assert registry_response.status_code == 200
        assert f'id="{target}"'.encode() in registry_response.data
        assert b'data-kaori-canonical-registry-footer' in registry_response.data
        assert b'data-kaori-native-dialog' in registry_response.data
        assert b'View More' in registry_response.data
        assert b'ansible-validation-workspace' not in registry_response.data
    # Reuse the existing provider-neutral navigation and detail resolver.
    orchestration = client.get('/integrations/orchestration')
    assert orchestration.status_code == 200
    assert b'Kubespray Lab' in orchestration.data
    assert f'/integrations/ansible/connections/{identity}'.encode() in orchestration.data
    provider_choose = client.get('/integrations/providers/configuration_automation')
    assert provider_choose.status_code == 200
    assert b'Ansible' in provider_choose.data
    assert b'/integrations/ansible/profiles' in provider_choose.data

    duplicate = client.post(
        '/integrations/ansible/connections/new',
        data={
            **_input(),
            'source_test_proof': token,
            'action': 'save',
        },
    )
    assert duplicate.status_code == 200
    assert b'already exists' in duplicate.data
    assert b'data-operational-toast' in duplicate.data
    with app.app_context():
        assert IntegrationInstance.query.filter_by(integration_type='configuration_automation').count() == 1

    filtered = client.get(
        '/integrations/ansible?q=unknown', headers={'HX-Request': 'true', 'HX-Target': 'ansible-connection-registry'}
    )
    assert filtered.status_code == 200
    assert b'No Ansible Connections' in filtered.data
    assert b'Kubespray Lab' not in filtered.data


def test_route_permission_denial_preserves_registration_boundary(app, monkeypatch):
    principal = SimpleNamespace(
        id=2,
        is_authenticated=True,
        username='unprivileged',
        role_name='Viewer',
        has_permission=lambda _: False,
    )
    monkeypatch.setattr('flask_login.utils._get_user', lambda: principal)
    client = app.test_client()
    for route in ('/integrations/ansible', '/integrations/ansible/profiles', '/integrations/ansible/connections/new'):
        assert client.get(route).status_code == 403
    assert client.get('/integrations/ansible/connections/1/configure').status_code == 403
    assert client.post('/integrations/ansible/connections/1/configure', data=_input()).status_code == 403
    assert client.post('/integrations/ansible/connections/new', data={**_input(), 'action': 'save'}).status_code == 403


def test_configure_preserves_superseded_version_choices(app):
    with app.app_context():
        row = IntegrationInstance(
            integration_type='configuration_automation',
            provider_key='ansible',
            adapter_key='ansible_runner',
            name='Historical connection',
            environment='laboratory',
            enabled=False,
            lifecycle_status='active',
            readiness_status='validation_required',
            metadata_json={
                'profile_key': PROFILE_KEY,
                'source_repository': REPOSITORY,
                'source_sha': 'a' * 40,
                'ansible_core_version': '2.19.3',
                'ansible_runner_version': '2.4.3',
                'kubespray_release': 'v2.32.0',
            },
        )
        db.session.add(row)
        db.session.commit()
        identity = row.id
    result = app.test_client().get(f'/integrations/ansible/connections/{identity}/configure')
    assert result.status_code == 200
    assert b'2.19.3 (historical)' in result.data
    assert ANSIBLE_CORE_VERSION.encode() in result.data
    assert b'a' * 40 in result.data
    with app.app_context():
        row = db.session.get(IntegrationInstance, identity)
        assert row.metadata_json['ansible_core_version'] == '2.19.3'
        assert row.metadata_json['source_sha'] == 'a' * 40


def test_update_superseded_source_preserves_identity_and_rejects_replay(app):
    with app.app_context():
        row = IntegrationInstance(
            integration_type='configuration_automation',
            provider_key='ansible',
            adapter_key='ansible_runner',
            name='Historical',
            environment='laboratory',
            enabled=False,
            lifecycle_status='active',
            readiness_status='validation_required',
            metadata_json={'source_sha': 'a' * 40, 'source_repository': REPOSITORY, 'ansible_core_version': '2.19.3'},
        )
        db.session.add(row)
        db.session.commit()
        identity = row.id
    client = app.test_client()
    url = f'/integrations/ansible/connections/{identity}/configure'
    page = client.get(url)
    assert page.status_code == 200
    scopes = re.findall(
        rb'<input\b(?=[^>]*\sname="configuration_scope")(?=[^>]*\stype="hidden")[^>]*\svalue="([^"]+)"[^>]*>',
        page.data,
    )
    assert len(scopes) == 1, 'configure must render exactly one nonempty hidden scope'
    data = {**_input(name='Updated'), 'configuration_scope': scopes[0].decode()}
    assert client.post(url, data={**data, 'action': 'save'}).status_code == 200
    checked = client.post(url, data={**data, 'action': 'test'})
    proof = re.search(rb'id="ansible-proof-field"[^>]*value="([^"]+)"', checked.data)
    assert proof
    save = {**data, 'action': 'save', 'source_test_proof': proof.group(1).decode()}
    assert client.post('/integrations/ansible/connections/new', data=save).status_code == 200
    assert client.post(url, data=save).status_code == 302
    assert client.post(url, data=save).status_code == 409
    with app.app_context():
        row = db.session.get(IntegrationInstance, identity)
        assert row.name == 'Updated'
        assert row.metadata_json['source_sha'] == SOURCE_CANDIDATE_SHA
        assert row.metadata_json['configuration_history'][0]['configuration']['source_sha'] == 'a' * 40
        assert row.metadata_json['configuration_history'][0]['archived_by'] == 1
        assert not row.enabled
        assert row.metadata_json['mutation_authorized'] is False
        assert IntegrationInstance.query.count() == 1
        db.session.add(
            IntegrationBinding(
                integration_instance_id=identity, asset_type='kubernetes_cluster', asset_key='historical-cluster'
            )
        )
        db.session.commit()
    blocked = client.get(url)
    assert b'data-kaori-ansible-immutable-configuration' in blocked.data
    assert b'Register Replacement Connection' in blocked.data
    assert b'Save Changes' not in blocked.data
    assert client.post(url, data=save).status_code == 409


def test_initial_ee_reference_preserves_registered_hosts_and_rejects_other_changes(app):
    client = app.test_client()
    data = _input()
    checked = client.post('/integrations/ansible/connections/new', data={**data, 'action': 'test'})
    proof = re.search(rb'id="ansible-proof-field"[^>]*value="([^"]+)"', checked.data)
    assert proof
    assert client.post(
        '/integrations/ansible/connections/new',
        data={**data, 'action': 'save', 'source_test_proof': proof.group(1).decode()},
    ).status_code == 302
    with app.app_context():
        connection = IntegrationInstance.query.filter_by(provider_key='ansible').one()
        identity = connection.id
        host = AutomationHostAsset(name='lab-host', environment='laboratory', address='192.0.2.10')
        db.session.add(host)
        db.session.flush()
        assignment = AutomationInventoryAssignment(
            integration_instance_id=identity, host_id=host.id, role='control_plane', enabled=True
        )
        db.session.add(assignment)
        db.session.commit()
        host_id, assignment_id = host.id, assignment.id
    url = f'/integrations/ansible/connections/{identity}/configure'
    page = client.get(url)
    scope = re.search(rb'name="configuration_scope"[^>]*value="([^"]+)"', page.data)
    assert scope
    proposed = {
        **data,
        'configuration_scope': scope.group(1).decode(),
        'execution_environment_digest': 'sha256:' + 'a' * 64,
    }
    rejected = client.post(url, data={**proposed, 'name': 'Different', 'action': 'test'})
    assert b'Only the initial Execution Environment digest may change' in rejected.data
    checked = client.post(url, data={**proposed, 'action': 'test'})
    proof = re.search(rb'id="ansible-proof-field"[^>]*value="([^"]+)"', checked.data)
    assert proof and proof.group(1)
    save = {**proposed, 'action': 'save', 'source_test_proof': proof.group(1).decode()}
    assert client.post(url, data=save).status_code == 302
    assert client.post(url, data=save).status_code == 409
    with app.app_context():
        connection = db.session.get(IntegrationInstance, identity)
        assert connection.metadata_json['execution_environment_digest'] == proposed['execution_environment_digest']
        previous = connection.metadata_json['configuration_history'][0]['configuration']
        assert previous['execution_environment_digest'] is None
        assert connection.enabled is False
        assert connection.metadata_json['execution_enabled'] is False
        assert connection.metadata_json['mutation_authorized'] is False
        assignment = db.session.get(AutomationInventoryAssignment, assignment_id)
        assert assignment.host_id == host_id
        assert assignment.integration_instance_id == identity
        assert assignment.role == 'control_plane'
        assert AutomationInventoryAssignment.query.count() == 1

def test_first_ee_pin_preserves_exact_terminal_inventory_receipt_and_job(app, monkeypatch):
    from datetime import UTC, datetime
    from hashlib import sha256

    from app.infrastructure_automation.kubernetes import inventory_receipt
    from app.infrastructure_automation.kubernetes.inventory_document import build_inventory_document, digest
    from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference, stored_document
    from app.infrastructure_automation.kubernetes.inventory_parser_job import PARSER_OPERATION, parser_parameters
    from app.integrations.orchestration.configuration_automation.providers.ansible import service
    from app.models.job import JobExecution
    from app.models.user import User
    from app.platform_operations.jobs.fingerprint import payload_fingerprint

    monkeypatch.setattr(service, 'local_provider_enabled', lambda: True)
    # No provider credentials or HTTP calls. The real historical receipt
    # verifier still rederives source, exact hosts, networks and document hash.
    endpoint = 'https://synthetic-provider.invalid:8200'
    monkeypatch.setattr(inventory_receipt, '_provider_origin', lambda *_: endpoint)
    client = app.test_client()
    data = _input(environment='development')
    checked = client.post('/integrations/ansible/connections/new', data={**data, 'action': 'test'})
    proof = re.search(rb'id="ansible-proof-field"[^>]*value="([^"]+)"', checked.data)
    assert proof
    assert client.post('/integrations/ansible/connections/new', data={
        **data, 'action': 'save', 'source_test_proof': proof.group(1).decode(),
    }).status_code == 302
    with app.app_context():
        connection = IntegrationInstance.query.filter_by(provider_key='ansible').one()
        identity = connection.id
        actor = User(username='parser-reviewer', email='parser@test.invalid')
        provider = IntegrationInstance(name='Synthetic Provider', integration_type='secrets_pki',
                                       provider_key='openbao', adapter_key='openbao_http_v1',
                                       enabled=True, lifecycle_status='active')
        db.session.add_all([actor, provider])
        db.session.flush()
        assignments = []
        for index in range(3):
            host = AutomationHostAsset(name=f'lab-node-{index}', environment='development',
                                       address=f'192.168.31.{index + 10}')
            db.session.add(host)
            db.session.flush()
            assignment = AutomationInventoryAssignment(integration_instance_id=identity, host_id=host.id,
                                                        role='control_plane' if index == 0 else 'worker', enabled=True)
            db.session.add(assignment)
            assignments.append(assignment)
        db.session.flush()
        pod, service_cidr = '10.233.64.0/18', '10.233.0.0/18'
        document = build_inventory_document(connection, assignments, pod_cidr=pod, service_cidr=service_cidr,
                                            allow_source_only_preparation=True)
        cluster = '123e4567-e89b-42d3-a456-426614174000'
        reference = InventoryStoreReference(provider.id, 'openbao', cluster, 'approved-kv', identity, '')
        fp = digest(stored_document(reference, document))
        receipt = {
            'schema_version': 1, 'provider_id': provider.id, 'provider_key': 'openbao',
            'provider_origin_sha256': sha256(endpoint.encode()).hexdigest(), 'cluster_id': cluster,
            'mount': 'approved-kv', 'version': 1, 'source_repository': document['source_repository'],
            'source_sha': document['source_sha'], 'host_registry_fingerprint': document['host_registry_fingerprint'],
            'pod_cidr': pod, 'service_cidr': service_cidr, 'fingerprint': fp,
            'observed_at': datetime.now(UTC).isoformat(), 'execution_authorized': False,
            'ansible_inventory_parser': 'verified', 'ansible_core_version': ANSIBLE_CORE_VERSION,
        }
        connection.metadata_json = {**connection.metadata_json, 'local_inventory_store_receipt': receipt}
        original = dict(connection.metadata_json)
        params = parser_parameters(fp)
        job = JobExecution(job_type='infrastructure_automation', operation=PARSER_OPERATION,
                           workload_class='validation', queue_name='automation', status='succeeded',
                           requested_by_user_id=actor.id, integration_type='configuration_automation',
                           integration_instance_id=identity, scope_type='ansible_source_connection',
                           scope_key=str(identity), celery_task_id='synthetic-parser-task',
                           deduplication_key='synthetic-parser-dedup', parameter_fingerprint=payload_fingerprint(params),
                           result_type=PARSER_OPERATION, result_summary_json=params, completed_at=datetime.now(UTC))
        db.session.add(job)
        db.session.commit()
        job_id = job.id
        assert inventory_receipt.committed_inventory_receipt_review(connection).state == 'historical_aligned'
        assert service.initial_ee_reference_update_allowed(connection)
    url = f'/integrations/ansible/connections/{identity}/configure'
    form = client.get(url)
    scope = re.search(rb'name="configuration_scope"[^>]*value="([^"]+)"', form.data)
    assert scope and b'Save Changes' in form.data
    proposed = {**data, 'configuration_scope': scope.group(1).decode(), 'execution_environment_digest': 'sha256:' + 'a' * 64}
    validated = client.post(url, data={**proposed, 'action': 'test'})
    proof = re.search(rb'id="ansible-proof-field"[^>]*value="([^"]+)"', validated.data)
    assert proof and proof.group(1)
    save = {**proposed, 'action': 'save', 'source_test_proof': proof.group(1).decode()}
    assert client.post(url, data=save).status_code == 302
    assert client.post(url, data=save).status_code == 409
    with app.app_context():
        connection = db.session.get(IntegrationInstance, identity)
        assert connection.metadata_json['local_inventory_store_receipt'] == receipt
        assert connection.metadata_json['configuration_history'][0]['configuration'] == original
        assert connection.metadata_json['execution_environment_digest'] == proposed['execution_environment_digest']
        assert {k: v for k, v in connection.metadata_json.items() if k not in {'configuration_history', 'execution_environment_digest'}} == {
            k: v for k, v in original.items() if k != 'execution_environment_digest'
        }
        assert inventory_receipt.committed_inventory_receipt_review(connection).state == 'historical_aligned'
        persisted = db.session.get(JobExecution, job_id)
        assert persisted.status == 'succeeded' and persisted.result_summary_json == params
        assert JobExecution.query.count() == 1
        assert AutomationInventoryAssignment.query.count() == 3
        assert not connection.enabled and connection.metadata_json['mutation_authorized'] is False
