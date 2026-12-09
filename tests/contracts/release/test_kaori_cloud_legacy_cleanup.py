"""Exercise guarded cleanup against disposable in-memory resource fixtures."""

import importlib
from copy import deepcopy
from pathlib import Path

import pytest

PROJECT = 'kaori-production'
LABEL = 'com.docker.compose.project'
WEB = 'a' * 64
DB = 'b' * 64
SITE = 'c' * 64
NETWORK = 'd' * 64
EDGE = 'e' * 64
VOLUMES = {
    'kaori-production-instance': 'kaori_production_instance',
    'kaori-vps-postgres-data': 'kaori_vps_postgres_data',
    'kaori-vps-redis-data': 'kaori_vps_redis_data',
}


@pytest.fixture
def cleanup(monkeypatch):
    root = Path(__file__).resolve().parents[3] / 'deploy/kaori-cloud'
    monkeypatch.syspath_prepend(str(root))
    return importlib.import_module('legacy_cleanup')


def container(identity, project, service, networks, volume=None):
    return {
        'Id': identity,
        'Config': {'Labels': {LABEL: project, 'com.docker.compose.service': service}},
        'State': {'Running': True},
        'Mounts': [{'Type': 'volume', 'Name': volume}] if volume else [],
        'NetworkSettings': {'Networks': {name: {'NetworkID': key} for name, key in networks.items()}},
    }


def network(identity, name, project, members):
    return {
        'Id': identity,
        'Name': name,
        'Labels': {LABEL: project, 'com.docker.compose.network': 'kaori_production'},
        'Driver': 'bridge',
        'Scope': 'local',
        'Containers': dict.fromkeys(members, {}),
    }


@pytest.fixture
def inventory():
    return {
        'host': 'fixture-host',
        'daemon_id': 'fixture-daemon',
        'containers': [
            container(WEB, PROJECT, 'web', {PROJECT: NETWORK, 'edge-public': EDGE}, 'kaori-production-instance'),
            container(DB, PROJECT, 'postgres', {PROJECT: NETWORK}, 'kaori-vps-postgres-data'),
            container(SITE, 'website', 'web', {'edge-public': EDGE}),
        ],
        'volumes': [
            {
                'Name': name,
                'Labels': {LABEL: PROJECT, 'com.docker.compose.volume': logical},
                'Driver': 'local',
                'CreatedAt': 'fixture-time',
                'Mountpoint': f'/fixture/{name}',
            }
            for name, logical in VOLUMES.items()
        ],
        'networks': [
            network(NETWORK, PROJECT, PROJECT, [WEB, DB]),
            network(EDGE, 'edge-public', 'shared-edge', [WEB, SITE]),
        ],
    }


class FixtureAdapter:
    def __init__(self, inventory):
        self.inventory = deepcopy(inventory)
        self.calls = []
        self.fenced = True

    def snapshot(self):
        return deepcopy(self.inventory)

    def fence(self):
        return self.fenced

    def mutate(self, operation, identity):
        self.calls.append((operation, identity))
        if operation == 'stop-container':
            for item in self.inventory['containers']:
                if item['Id'] == identity:
                    item['State']['Running'] = False
                    for attachment in item['NetworkSettings']['Networks'].values():
                        attachment['NetworkID'] = ''
            for item in self.inventory['networks']:
                item['Containers'].pop(identity, None)
        elif operation == 'remove-container':
            self.inventory['containers'] = [c for c in self.inventory['containers'] if c['Id'] != identity]
            for item in self.inventory['networks']:
                item['Containers'].pop(identity, None)
        elif operation == 'remove-volume':
            self.inventory['volumes'] = [v for v in self.inventory['volumes'] if v['Name'] != identity]
        elif operation == 'remove-network':
            self.inventory['networks'] = [n for n in self.inventory['networks'] if n['Id'] != identity]
        else:
            pytest.fail('Unexpected operation')


def test_plan_and_fixture_execution_preserve_shared_edge(cleanup, inventory):
    adapter = FixtureAdapter(inventory)
    plan = cleanup.build_plan(adapter.snapshot())
    assert adapter.calls == []
    assert plan['actions'][:2] == [('stop-container', WEB), ('stop-container', DB)]
    result = cleanup.execute_plan(plan, cleanup.confirmation_for(plan), adapter.snapshot, adapter.fence, adapter.mutate)
    assert result['status'] == 'FIXTURE SEQUENCE PASS'
    assert len(adapter.calls) == 8
    assert adapter.inventory['containers'] == [inventory['containers'][2]]
    assert adapter.inventory['networks'][0]['Id'] == EDGE
    assert set(adapter.inventory['networks'][0]['Containers']) == {SITE}
    assert adapter.inventory['volumes'] == []


@pytest.mark.parametrize('case', ['confirmation', 'fence', 'drift'])
def test_invalid_authority_or_inventory_blocks_before_mutation(cleanup, inventory, case):
    adapter = FixtureAdapter(inventory)
    plan = cleanup.build_plan(adapter.snapshot())
    confirmation = cleanup.confirmation_for(plan)
    if case == 'confirmation':
        confirmation = 'DISCARD'
    elif case == 'fence':
        adapter.fenced = False
    else:
        adapter.inventory['daemon_id'] = 'other-daemon'
    with pytest.raises(cleanup.CleanupBlocked):
        cleanup.execute_plan(plan, confirmation, adapter.snapshot, adapter.fence, adapter.mutate)
    assert adapter.calls == []


def test_foreign_consumer_and_wrong_logical_volume_block(cleanup, inventory):
    foreign = deepcopy(inventory)
    foreign['containers'][2]['Mounts'] = [{'Type': 'volume', 'Name': 'kaori-production-instance'}]
    with pytest.raises(cleanup.CleanupBlocked):
        cleanup.build_plan(foreign)
    inventory['volumes'][0]['Labels']['com.docker.compose.volume'] = 'foreign'
    with pytest.raises(cleanup.CleanupBlocked):
        cleanup.build_plan(inventory)


def test_conditional_acme_volume_is_not_implicitly_removed(cleanup, inventory):
    extra = deepcopy(inventory['volumes'][0])
    extra['Name'] = 'kaori-vps-acme-webroot'
    inventory['volumes'].append(extra)
    with pytest.raises(cleanup.CleanupBlocked):
        cleanup.build_plan(inventory)


def test_preservation_failure_stops_sequence(cleanup, inventory):
    adapter = FixtureAdapter(inventory)
    plan = cleanup.build_plan(adapter.snapshot())

    def mutate(operation, identity):
        adapter.mutate(operation, identity)
        adapter.inventory['containers'][2]['State']['Running'] = False

    with pytest.raises(cleanup.CleanupBlocked):
        cleanup.execute_plan(plan, cleanup.confirmation_for(plan), adapter.snapshot, adapter.fence, mutate)
    assert adapter.calls == [('stop-container', WEB)]


def test_fence_loss_stops_before_next_operation(cleanup, inventory):
    adapter = FixtureAdapter(inventory)
    plan = cleanup.build_plan(adapter.snapshot())

    def mutate(operation, identity):
        adapter.mutate(operation, identity)
        adapter.fenced = False

    with pytest.raises(cleanup.CleanupBlocked):
        cleanup.execute_plan(plan, cleanup.confirmation_for(plan), adapter.snapshot, adapter.fence, mutate)
    assert adapter.calls == [('stop-container', WEB)]


def test_stopped_container_retains_configured_network_identity(cleanup, inventory):
    inventory['containers'][0]['State']['Running'] = False
    inventory['containers'][0]['NetworkSettings']['Networks'][PROJECT]['NetworkID'] = ''
    view = cleanup.inventory_view(inventory)
    assert view['containers'][WEB]['networks'][PROJECT] == NETWORK
    assert WEB not in view['networks'][NETWORK]['members']
    assert SITE in view['networks'][EDGE]['members']
