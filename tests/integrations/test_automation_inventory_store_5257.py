"""Exact immutable provider inventory readback regression (#5257)."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from flask import Flask

from app.bootstrap.automation_operations import register_automation_provider_operations
from app.commands import automation_inventory as cli
from app.common.kubespray_inventory_contracts import InventoryProviderHandle
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import inventory_store
from app.infrastructure_automation.kubernetes.inventory_document import build_inventory_document, digest
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference, stored_document
from app.infrastructure_automation.kubernetes.source_policy import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    KUBESPRAY_RELEASE,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
)
from app.infrastructure_automation.provider_operations import (
    AUTOMATION_PROVIDER_OPERATIONS_EXTENSION,
    local_inventory_deployment_ref,
    require_automation_provider_operations,
)
from app.integrations.secrets_management.secrets_pki.providers import automation_inventory_store as adapter
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import (
    local_inventory_deployment_ref as provider_deployment_ref,
)
from app.models.integration import IntegrationInstance
from app.models.notification import Notification
from app.models.rbac import Role
from app.models.user import User


def _fixture():
    inventory = {'schema': 'fixture', 'connection_id': 3, 'execution_authorized': False}
    provisional = InventoryStoreReference(7, 'openbao', 'fixture', 'fixture-kv', 3, '')
    expected = stored_document(provisional, inventory)
    reference = InventoryStoreReference(7, 'openbao', 'fixture', 'fixture-kv', 3, digest(expected))
    response = {
        'data': {'data': {'document': expected}, 'metadata': {'version': 1, 'destroyed': False, 'deletion_time': ''}}
    }
    return inventory, reference, response


def test_publish_uses_cas_zero_and_exact_readback():
    inventory, reference, response = _fixture()
    transport = Mock()
    transport._request.side_effect = [(404, {}), (200, {'data': {'version': 1}}), (200, response)]
    adapter._verify_or_publish(
        transport,
        reference.path,
        stored_document(reference, inventory),
        reference.fingerprint,
        token='fixture',
        publish=True,
    )
    assert transport._request.call_count == 3
    assert transport._request.call_args_list[1].kwargs['payload']['options'] == {'cas': 0}


def test_existing_exact_document_is_not_overwritten():
    inventory, reference, response = _fixture()
    transport = Mock()
    transport._request.return_value = (200, response)
    adapter._verify_or_publish(
        transport,
        reference.path,
        stored_document(reference, inventory),
        reference.fingerprint,
        token='fixture',
        publish=True,
    )
    assert transport._request.call_count == 1


@pytest.mark.parametrize('status', [403, 404, 503])
def test_read_only_denies_missing_or_unavailable(status):
    inventory, reference, _response = _fixture()
    transport = Mock()
    transport._request.return_value = (status, {})
    with pytest.raises(SecretProviderError):
        adapter._verify_or_publish(
            transport,
            reference.path,
            stored_document(reference, inventory),
            reference.fingerprint,
            token='fixture',
            publish=False,
        )
    assert transport._request.call_count == 1


@pytest.mark.parametrize(
    'field,value', [('version', 2), ('version', True), ('destroyed', True), ('deletion_time', 'deleted')]
)
def test_version_drift_or_deleted_document_never_overwritten(field, value):
    inventory, reference, response = _fixture()
    response['data']['metadata'][field] = value
    transport = Mock()
    transport._request.return_value = (200, response)
    with pytest.raises(SecretProviderError):
        adapter._verify_or_publish(
            transport,
            reference.path,
            stored_document(reference, inventory),
            reference.fingerprint,
            token='fixture',
            publish=True,
        )
    assert transport._request.call_count == 1


def _source_only():
    return SimpleNamespace(
        id=11,
        integration_type='configuration_automation',
        provider_key='ansible',
        lifecycle_status='active',
        readiness_status='validation_required',
        environment='development',
        enabled=False,
        metadata_json={
            'source_repository': REPOSITORY,
            'source_sha': SOURCE_CANDIDATE_SHA,
            'profile_key': PROFILE_KEY,
            'ansible_core_version': ANSIBLE_CORE_VERSION,
            'ansible_runner_version': ANSIBLE_RUNNER_VERSION,
            'kubespray_release': KUBESPRAY_RELEASE,
            'execution_enabled': False,
            'mutation_authorized': False,
            'source_validation': {
                'status': 'source_checked',
                'repository': REPOSITORY,
                'revision': SOURCE_CANDIDATE_SHA,
                'profile_key': PROFILE_KEY,
                'checked_files': 5,
                'operation_authorized': False,
            },
        },
    )


def _assignments():
    return [
        SimpleNamespace(
            integration_instance_id=11,
            host_id=f'host-{i}',
            enabled=True,
            role='control_plane' if i == 1 else 'worker',
            host=SimpleNamespace(
                id=f'host-{i}',
                name=f'host-{i}',
                address=f'10.20.30.{i}',
                ssh_port=22,
                environment='development',
                lifecycle_status='registered',
            ),
        )
        for i in range(1, 4)
    ]


def _document(connection, *, preparation=False):
    return build_inventory_document(
        connection,
        _assignments(),
        pod_cidr='10.244.0.0/16',
        service_cidr='10.96.0.0/16',
        allow_source_only_preparation=preparation,
    )


def test_local_preparation_works_before_runtime_admission_without_changing_identity():
    connection = _source_only()
    with pytest.raises(ValueError):
        _document(connection)
    prepared = _document(connection, preparation=True)
    assert prepared['execution_authorized'] is False
    assert prepared['connection_id'] == connection.id
    assert connection.enabled is False
    connection.enabled = True
    assert _document(connection) == prepared


@pytest.mark.parametrize(
    'changes',
    [
        {'lifecycle_status': 'retired'},
        {'readiness_status': 'ready'},
        {'environment': 'production'},
        {'provider_key': 'other'},
        {'enabled': None},
    ],
)
def test_local_preparation_does_not_bypass_connection_scope(changes):
    connection = _source_only()
    for key, value in changes.items():
        setattr(connection, key, value)
    with pytest.raises(ValueError):
        _document(connection, preparation=True)


@pytest.mark.parametrize('field', ['execution_enabled', 'mutation_authorized', 'source_validation'])
def test_local_preparation_requires_explicit_negative_authority_and_checked_source(field):
    connection = _source_only()
    del connection.metadata_json[field]
    with pytest.raises(ValueError):
        _document(connection, preparation=True)


def test_inventory_plan_derives_exact_path_without_provider_io_or_receipt(monkeypatch):
    inventory, reference, _response = _fixture()
    intent = inventory_store.LocalInventoryStoreIntent(
        reference.connection_id,
        reference.provider_id,
        reference.cluster_id,
        reference.mount,
        '10.244.0.0/16',
        '10.96.0.0/16',
    )
    observe = Mock()
    session = Mock()
    monkeypatch.setattr(inventory_store, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(inventory_store, '_require_scope', Mock())
    monkeypatch.setattr(inventory_store, '_source', Mock(return_value=(None, inventory)))
    provider = InventoryProviderHandle('openbao', 'https://fixture.invalid', observe)
    monkeypatch.setattr(inventory_store, '_provider', Mock(return_value=provider))
    assert inventory_store.plan_inventory_store(intent) == reference
    observe.assert_not_called()
    session.rollback.assert_called_once_with()
    session.commit.assert_not_called()


@pytest.mark.parametrize('phase', ['source', 'receipt'])
def test_interrupted_local_inventory_observation_rolls_back_without_replay(monkeypatch, phase):
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    with app.app_context():
        tables = [IntegrationInstance.__table__, Role.__table__, User.__table__, Notification.__table__]
        db.Model.metadata.create_all(bind=db.engine, tables=tables)
        source = _source_only()
        preserved = {'fingerprint': 'previously-observed', 'execution_authorized': False}
        metadata = {**source.metadata_json, 'local_inventory_store_receipt': preserved}
        row = IntegrationInstance(
            **{**vars(source), 'metadata_json': metadata},
            name='Local test inventory',
            adapter_key='ansible_fixture',
        )
        db.session.add(row)
        db.session.commit()
        intent = inventory_store.LocalInventoryStoreIntent(
            11, 7, 'fixture', 'fixture-kv', '10.244.0.0/16', '10.96.0.0/16'
        )
        cancellation = CancelledError(f'synthetic cancellation in {phase}')
        session = db.session()
        locks = []

        def get_source(_intent, *, lock=False):
            locks.append(lock)
            connection = session.get(
                IntegrationInstance, intent.connection_id, populate_existing=True, with_for_update=lock
            )
            assert session.in_transaction()
            if phase == 'source':
                raise cancellation
            return connection, _document(connection, preparation=True)

        def readback(*_args, **kwargs):
            assert not session.in_transaction()
            assert kwargs['publish'] is False

        observe = Mock(side_effect=readback)
        provider = InventoryProviderHandle('openbao', 'https://fixture.invalid', observe)
        monkeypatch.setattr(inventory_store, '_require_scope', Mock())
        monkeypatch.setattr(inventory_store, '_source', get_source)
        monkeypatch.setattr(inventory_store, '_provider', Mock(return_value=provider))
        real_stage = inventory_store.stage_operational_activity
        staged = []

        def interrupt_after_audit(**kwargs):
            real_stage(**kwargs)
            session.flush()
            staged.append(kwargs['event_type'])
            assert row.metadata_json['local_inventory_store_receipt']['fingerprint'] != preserved['fingerprint']
            assert Notification.query.count() == 1
            raise cancellation

        monkeypatch.setattr(inventory_store, 'stage_operational_activity', interrupt_after_audit)
        with pytest.raises(CancelledError) as raised:
            inventory_store.observe_inventory_store(intent, token='synthetic-fixture')

        assert raised.value is cancellation
        assert locks == ([False, True] if phase == 'receipt' else [False])
        assert observe.call_count == int(phase == 'receipt')
        assert staged == (['automation_local_inventory_store_observed'] if phase == 'receipt' else [])
        assert not session.in_transaction()
        assert row.metadata_json['local_inventory_store_receipt'] == preserved
        assert Notification.query.count() == 0


def test_automation_provider_composition_fails_closed_and_is_application_scoped():
    app = Flask(__name__)
    with app.app_context():
        assert local_inventory_deployment_ref(None, namespace='', mount='fixture', environment=None, lock=False) is None
        with pytest.raises(SecretProviderError, match='unavailable'):
            require_automation_provider_operations()
        app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION] = object()
        with pytest.raises(SecretProviderError, match='unavailable'):
            require_automation_provider_operations()
        register_automation_provider_operations(app)
        operations = require_automation_provider_operations()
        assert operations.inventory_deployment_ref is provider_deployment_ref
        assert operations.resolve_inventory_provider is adapter.resolve_inventory_provider
    with Flask('separate-fixture').app_context():
        with pytest.raises(SecretProviderError, match='unavailable'):
            require_automation_provider_operations()


def test_native_inventory_port_rechecks_provider_around_exact_readback(monkeypatch):
    inventory, reference, _response = _fixture()
    endpoint = 'https://fixture.invalid'
    identity = SimpleNamespace(
        id=reference.provider_id,
        integration_type='secrets_pki',
        provider_key='openbao',
        adapter_key='openbao_http_v1',
        enabled=True,
        lifecycle_status='active',
    )
    row = SimpleNamespace(cluster_id=reference.cluster_id, ownership='external', endpoint=endpoint)
    query = Mock()
    query.options.return_value.filter_by.return_value.populate_existing.return_value.one_or_none.return_value = row
    monkeypatch.setattr(adapter, '_require_local_provider_scope', Mock())
    monkeypatch.setattr(adapter, 'db', SimpleNamespace(session=SimpleNamespace(get=Mock(return_value=identity))))
    monkeypatch.setattr(adapter, 'OpenBaoInstance', SimpleNamespace(query=query, secret_id=object()))
    monkeypatch.setattr(adapter, 'defer', Mock())
    monkeypatch.setenv(adapter.OpenBaoClient.ca_bundle_env, '/fixture-ca.pem')
    transport = Mock(endpoint=endpoint)
    monkeypatch.setattr(adapter, 'KV2HTTPTransport', Mock(return_value=transport))
    events = Mock()
    monkeypatch.setattr(adapter, '_cluster', events.cluster)
    monkeypatch.setattr(adapter, '_verify_inspection_authority', events.authority)
    monkeypatch.setattr(adapter, '_verify_or_publish', events.readback)

    provider = adapter.resolve_inventory_provider(
        reference.provider_id, cluster_id=reference.cluster_id, mount=reference.mount
    )
    assert provider.provider_key == 'openbao'
    assert provider.endpoint == endpoint
    assert events.mock_calls == []
    document = stored_document(reference, inventory)
    with pytest.raises(SecretProviderError):
        provider.observe(reference.connection_id + 1, reference.fingerprint, document, token='fixture', publish=False)
    assert events.mock_calls == []
    provider.observe(reference.connection_id, reference.fingerprint, document, token='fixture', publish=False)
    assert events.mock_calls == [
        call.cluster(transport, 'openbao', reference.cluster_id),
        call.authority(transport, 'fixture', max_ttl=3600),
        call.readback(transport, reference.path, document, reference.fingerprint, token='fixture', publish=False),
        call.cluster(transport, 'openbao', reference.cluster_id),
        call.authority(transport, 'fixture', max_ttl=3600),
    ]


_CLI_OPTIONS = [
    '--connection-id',
    '3',
    '--provider-id',
    '7',
    '--cluster-id',
    'fixture',
    '--mount',
    'fixture-kv',
    '--pod-cidr',
    '10.244.0.0/16',
    '--service-cidr',
    '10.96.0.0/16',
]


@pytest.mark.parametrize(
    ('flags', 'publish', 'check_ansible'),
    [([], False, False), (['--publish'], True, False), (['--check-ansible'], False, True)],
)
def test_inventory_cli_preserves_operation_flags(monkeypatch, flags, publish, check_ansible):
    app = Flask(__name__)
    app.cli.add_command(cli.automation_inventory_store)
    observe = Mock(return_value={'version': 1, 'fingerprint': 'synthetic', 'ansible_inventory_parser': 'not_checked'})
    monkeypatch.setattr(cli, 'observe_inventory_store', observe)
    result = app.test_cli_runner().invoke(args=['automation-inventory-store', *_CLI_OPTIONS, *flags], input='fixture\n')
    assert result.exit_code == 0, result.output
    observe.assert_called_once_with(
        inventory_store.LocalInventoryStoreIntent(3, 7, 'fixture', 'fixture-kv', '10.244.0.0/16', '10.96.0.0/16'),
        token='fixture',
        publish=publish,
        check_ansible=check_ansible,
    )
    assert 'No host or cluster execution authorized.' in result.output


@pytest.mark.parametrize(
    'flags', [['--plan'], ['--plan', '--publish'], ['--plan', '--check-ansible'], ['--publish', '--check-ansible']]
)
def test_inventory_cli_plan_and_conflicts_never_prompt_or_observe(monkeypatch, flags):
    app = Flask(__name__)
    app.cli.add_command(cli.automation_inventory_store)
    plan = Mock(return_value=SimpleNamespace(path='/v1/fixture-kv/data/inventory'))
    observe = Mock()
    prompt = Mock(side_effect=AssertionError('unexpected prompt'))
    monkeypatch.setattr(cli, 'plan_inventory_store', plan)
    monkeypatch.setattr(cli, 'observe_inventory_store', observe)
    monkeypatch.setattr(cli.click, 'prompt', prompt)
    result = app.test_cli_runner().invoke(args=['automation-inventory-store', *_CLI_OPTIONS, *flags])
    if flags == ['--plan']:
        assert result.exit_code == 0, result.output
        plan.assert_called_once_with(
            inventory_store.LocalInventoryStoreIntent(3, 7, 'fixture', 'fixture-kv', '10.244.0.0/16', '10.96.0.0/16')
        )
        assert 'PLAN ONLY: no provider access or write.' in result.output
    else:
        assert result.exit_code == 1, result.output
        plan.assert_not_called()
    prompt.assert_not_called()
    observe.assert_not_called()


def test_inventory_policy_is_exact_create_only():
    from app.infrastructure_automation.kubernetes.inventory_kv import render_inventory_publication_policy

    ref = InventoryStoreReference(1, 'openbao', 'cluster', 'kaori-automation', 3, 'a' * 64)
    policy = render_inventory_publication_policy(ref)
    assert 'path "auth/token/lookup-self"' in policy
    assert f'path "kaori-automation/data/kubespray/connection-3/{ref.fingerprint}"' in policy
    assert 'capabilities = ["create", "read"]' in policy
    assert not any(capability in policy for capability in ('"update"', '"delete"', '"sudo"', '"list"', '*'))
    bad = InventoryStoreReference(1, 'openbao', 'cluster', 'kaori-automation/*', 3, 'a' * 64)
    with pytest.raises(ValueError):
        render_inventory_publication_policy(bad)
