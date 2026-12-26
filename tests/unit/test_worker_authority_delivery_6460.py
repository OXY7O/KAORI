"""Source-only #6460 mount metadata qualification; never deployment authority."""

from copy import deepcopy

import pytest

from scripts.devcontainer.worker_authority_delivery import review_worker_authority_delivery

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
VOLUME = PROJECT + '-automation-worker-authority'
DEST = '/run/kaori/automation-worker-authority'
SERVICES = ('workspace', 'automation-worker')


def fixture(*, present=True):
    volume = (
        [
            {
                'Name': VOLUME,
                'Driver': 'local',
                'Options': {},
                'Labels': {
                    'org.kaori.automation-worker-authority.project': PROJECT,
                    'org.kaori.automation-worker-authority.purpose': 'independent-review',
                },
                'Scope': 'local',
            }
        ]
        if present
        else []
    )
    services = {}
    for index, service in enumerate(SERVICES):
        services[service] = {
            'Id': str(index + 1) * 64,
            'State': {'Running': True, 'Paused': False},
            'Config': {
                'Labels': {
                    'com.docker.compose.project': PROJECT,
                    'com.docker.compose.service': service,
                }
            },
            'HostConfig': {
                'Privileged': False,
                'Mounts': [
                    {
                        'Type': 'volume',
                        'Source': VOLUME,
                        'Target': DEST,
                        'ReadOnly': True,
                        'VolumeOptions': {'NoCopy': True},
                    }
                ]
                if present
                else [],
            },
            'Mounts': [
                {
                    'Type': 'volume',
                    'Name': VOLUME,
                    'Destination': DEST,
                    'Driver': 'local',
                    'RW': False,
                }
            ]
            if present
            else [],
        }
    return volume, services


def test_absence_is_normal_and_does_not_authorize_delivery():
    result = review_worker_authority_delivery(PROJECT, *fixture(present=False))
    assert result.status == 'absent'
    assert result.delivery_authorized is False
    assert result.authority_verified is False
    assert result.execution_authorized is False


def test_exact_paired_metadata_matches_without_claiming_authority():
    volume, services = fixture()
    result = review_worker_authority_delivery(PROJECT, volume, services)
    assert result.status == 'mount_metadata_matched'
    assert result.delivery_authorized is False
    assert result.authority_verified is False
    assert result.execution_authorized is False
    assert result.volume_name == VOLUME
    assert result.services == SERVICES


@pytest.mark.parametrize(
    'failure',
    [
        'foreign_volume',
        'wrong_label',
        'wrong_purpose',
        'driver',
        'options',
        'scope',
        'duplicate_volume',
        'absent_volume',
        'missing_service',
        'foreign_service',
        'duplicate_container',
        'privileged',
        'stopped',
        'paused',
        'writable',
        'plan_writable',
        'copy',
        'subpath',
        'bind',
        'foreign_mount',
        'alias',
        'double_slash_alias',
        'duplicate_mount',
        'parent',
        'child',
        'unpaired',
        'foreign_configured_mount',
        'unqualified_consumer',
    ],
)
def test_rejects_conflicting_or_unqualified_delivery_metadata(failure):
    volume, services = fixture()
    w = services['workspace']
    m = w['Mounts'][0]
    h = w['HostConfig']['Mounts'][0]
    if failure == 'foreign_volume':
        volume[0]['Name'] = 'wrong'
    elif failure == 'wrong_label':
        volume[0]['Labels']['org.kaori.automation-worker-authority.project'] = 'foreign'
    elif failure == 'wrong_purpose':
        volume[0]['Labels']['org.kaori.automation-worker-authority.purpose'] = 'ssh'
    elif failure == 'driver':
        volume[0]['Driver'] = 'external'
    elif failure == 'options':
        volume[0]['Options'] = {'device': '/untrusted'}
    elif failure == 'scope':
        volume[0]['Scope'] = 'global'
    elif failure == 'duplicate_volume':
        volume.append(deepcopy(volume[0]))
    elif failure == 'absent_volume':
        volume.clear()
    elif failure == 'missing_service':
        del services['automation-worker']
    elif failure == 'foreign_service':
        w['Config']['Labels']['com.docker.compose.project'] = 'wrong'
    elif failure == 'duplicate_container':
        services['automation-worker']['Id'] = w['Id']
    elif failure == 'privileged':
        w['HostConfig']['Privileged'] = True
    elif failure == 'stopped':
        w['State']['Running'] = False
    elif failure == 'paused':
        w['State']['Paused'] = True
    elif failure == 'writable':
        m['RW'] = True
    elif failure == 'plan_writable':
        h['ReadOnly'] = False
    elif failure == 'copy':
        h['VolumeOptions']['NoCopy'] = False
    elif failure == 'subpath':
        h['VolumeOptions']['Subpath'] = 'alternate'
    elif failure == 'bind':
        m['Type'] = 'bind'
    elif failure == 'foreign_mount':
        m['Name'] = 'wrong'
    elif failure == 'alias':
        m['Destination'] = DEST + '/.'
    elif failure == 'double_slash_alias':
        m['Destination'] = '/' + DEST
    elif failure == 'duplicate_mount':
        w['Mounts'].append(deepcopy(m))
    elif failure == 'parent':
        w['Mounts'].append({'Type': 'bind', 'Destination': '/run/kaori'})
    elif failure == 'child':
        w['Mounts'].append({'Type': 'bind', 'Destination': DEST + '/root.pub'})
    elif failure == 'unpaired':
        services['automation-worker']['Mounts'] = []
        services['automation-worker']['HostConfig']['Mounts'] = []
    elif failure == 'foreign_configured_mount':
        h['Source'] = 'foreign'
    elif failure == 'unqualified_consumer':
        services['other-worker'] = deepcopy(w)
    with pytest.raises(ValueError):
        review_worker_authority_delivery(PROJECT, volume, services)


def test_unrelated_mount_is_not_treated_as_authority():
    volume, services = fixture()
    services['workspace']['Mounts'].append({'Type': 'volume', 'Destination': '/run/kaori/ssh-trust-authority'})
    assert review_worker_authority_delivery(PROJECT, volume, services).status == 'mount_metadata_matched'


def test_invalid_project_refuses_before_resolution():
    with pytest.raises(ValueError):
        review_worker_authority_delivery('foreign', *fixture())
