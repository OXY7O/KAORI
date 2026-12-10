"""Disposable data fixtures for the first-party read-only inventory."""

import runpy
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[3] / 'deploy/kaori-cloud/legacy_preflight.py'
ASSESS = runpy.run_path(str(SOURCE))['assess']
PROJECT = 'kaori-production'
LABEL = 'com.docker.compose.project'


def container(identity, project, service, mounts=None, networks=None):
    return {
        'Id': identity,
        'Config': {'Labels': {LABEL: project, 'com.docker.compose.service': service}},
        'Mounts': mounts or [],
        'State': {'Running': False},
        'NetworkSettings': {'Networks': networks or {}},
    }


def volume(name, project=PROJECT, options=None):
    return {
        'Name': name,
        'Labels': {LABEL: project, 'com.docker.compose.volume': 'instance'},
        'Driver': 'local',
        'Options': options,
    }


def network(consumers=None):
    return {
        'Name': PROJECT,
        'Id': 'network-id',
        'Labels': {LABEL: PROJECT, 'com.docker.compose.network': 'kaori_production'},
        'Driver': 'bridge',
        'Scope': 'local',
        'Containers': consumers or {},
    }


def test_expected_inventory_and_shared_edge():
    name = 'kaori-production-instance'
    web = container(
        'web',
        PROJECT,
        'web',
        [{'Type': 'volume', 'Name': name}],
        {PROJECT: {'NetworkID': 'network-id'}, 'edge-public': {}},
    )
    site = container('site', 'website', 'web', networks={'edge-public': {}})
    result = ASSESS([web, site], [volume(name)], [network({'web': {}})])
    assert result['blockers'] == []
    assert result['candidate_volumes'] == [name]
    assert result['legacy_edge_members'] == 1
    assert result['legacy_containers'] == 1


def test_stopped_foreign_consumer_blocks():
    name = 'kaori-production-instance'
    web = container('web', PROJECT, 'web')
    foreign = container(
        'foreign',
        'website',
        'web',
        [{'Type': 'volume', 'Name': name}, {'Type': 'bind', 'Source': '/etc'}],
        {PROJECT: {'NetworkID': 'network-id'}},
    )
    result = ASSESS([web, foreign], [volume(name)], [network({'foreign': {}})])
    assert set(result['blockers']) == {
        'foreign-volume-consumer',
        'foreign-bind-overlap',
        'foreign-network-consumer',
    }


def test_unlabelled_and_driver_bound_volumes_are_not_candidates():
    web = container('web', PROJECT, 'web')
    result = ASSESS(
        [web],
        [
            volume('kaori-production-instance', project=''),
            volume('kaori-vps-postgres-data', options={'device': '/foreign'}),
        ],
        [],
    )
    assert result['candidate_volumes'] == []
    assert 'unverified-legacy-volume' in result['blockers']


def test_unknown_project_resources_and_edge_member_block():
    unknown = container(
        'unknown',
        PROJECT,
        'unknown-service',
        [{'Type': 'bind', 'Source': '/opt/shared-edge'}],
        {'edge-public': {}, 'other': {}},
    )
    result = ASSESS([unknown], [volume('unknown-volume')], [])
    assert set(result['blockers']) == {
        'unknown-legacy-service',
        'unexpected-project-volume',
        'unexpected-legacy-bind',
        'unexpected-legacy-edge-member',
        'unexpected-legacy-network-attachment',
    }


def test_missing_target_is_not_cleanup_authority():
    assert ASSESS([], [], [])['blockers'] == ['legacy-containers-not-found']


def test_stopped_container_network_identity_and_null_health():
    web = container('web', PROJECT, 'web', networks={PROJECT: {'NetworkID': ''}})
    site = container('site', 'website', 'web')
    site['State'] = {'Running': True, 'Health': None}
    assert ASSESS([web, site], [], [network()])['blockers'] == []


def test_running_container_missing_network_identity_blocks():
    web = container('web', PROJECT, 'web', networks={PROJECT: {'NetworkID': ''}})
    web['State']['Running'] = True
    assert ASSESS([web], [], [network()])['blockers'] == ['unverified-network-attachment']
