"""Fixed two-module technical observation stream, never a new Run."""

from copy import deepcopy

import pytest

from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalStream
from app.infrastructure_automation.source import AutomationPilotDenied

_TARGETS = tuple(
    RemoteFactsTarget(
        f'kaori-{index}', f'00000000-0000-4000-8000-00000000000{index}', 'control_plane' if index == 1 else 'worker'
    )
    for index in (1, 2, 3)
)
_FIRST = 'kaori_technical_observations'
_SECOND = 'kaori_technical_prerequisites'


def _events():
    result = []
    for index, target in enumerate(_TARGETS, 1):
        observation = {
            'observations_contract': 'linux.remote_preflight.technical_observations.v1',
            'interfaces': {'state': 'observed', 'addresses': [f'172.20.10.{index}/24']},
            'routes': {'state': 'observed', 'networks': ['172.20.10.0/24']},
            'clock': {'state': 'observed', 'synchronized': True, 'observed_epoch_ms': 1798452000000},
            'effective_uid': 1000,
        }
        prerequisites = {
            'prerequisites_contract': 'linux.remote_preflight.technical_prerequisites.v1',
            'service_manager': {'state': 'observed', 'systemd': True},
            'cgroup': {'state': 'observed', 'mode': 'v2'},
            'swap': {'state': 'observed', 'active_count': 0},
            'resolver': {'state': 'observed', 'nameserver_count': 1},
            'ports': {'state': 'observed', 'occupied': ['tcp:22'], 'tcp_nodeport_occupied_count': 0},
            'kernel': {'state': 'observed', 'overlay_filesystem_listed': True, 'modules_listed': ['vxlan']},
            'module_availability': {'state': 'unknown', 'modules_available': []},
        }
        for action, payload in ((_FIRST, observation), (_SECOND, prerequisites)):
            result.append(
                {
                    'event': 'runner_on_ok',
                    'event_data': {
                        'host': target.alias,
                        'task_action': action,
                        'res': {
                            **payload,
                            'changed': False,
                            'full_preflight_verified': False,
                            'mutation_authorized': False,
                            'execution_authorized': False,
                            '_ansible_no_log': False,
                            'invocation': {'module_args': {}},
                        },
                    },
                }
            )
    result.append(
        {
            'event': 'playbook_on_stats',
            'event_data': {
                'ok': {target.alias: 2 for target in _TARGETS},
                'changed': {},
                'failures': {},
                'dark': {},
                'rescued': {},
                'ignored': {},
                'skipped': {},
            },
        }
    )
    return result


def _run(events):
    stream = RemoteTechnicalStream(_TARGETS)
    for event in events:
        assert stream.event_handler(event) is False
    return stream


def test_exact_two_modules_per_host_stream_keeps_private_observations_and_no_authority():
    stream = _run(_events())
    result = stream.finish(status='successful', rc=0)
    assert len(result.hosts) == 3
    assert {host.asset_id for host in result.hosts} == {target.asset_id for target in _TARGETS}
    assert result.hosts[0].prerequisites['module_availability']['state'] == 'unknown'
    assert result.full_preflight_verified is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert '172.20.10' not in repr(result)
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)


@pytest.mark.parametrize(
    'change',
    [
        lambda events: events.pop(1),
        lambda events: events.insert(1, deepcopy(events[0])),
        lambda events: events[0]['event_data'].update(host='kaori-99'),
        lambda events: events[0]['event_data'].update(task_action=_SECOND),
        lambda events: events[0]['event_data']['res'].update(changed=True),
        lambda events: events[0]['event_data']['res'].update(execution_authorized=True),
        lambda events: events[0]['event_data']['res'].update(raw_stdout='secret text'),
        lambda events: events[0]['event_data']['res']['interfaces'].update(addresses=['secret']),
        lambda events: events[0]['event_data']['res']['interfaces'].update(state='unknown'),
        lambda events: events[1]['event_data']['res']['ports'].update(occupied=['tcp:9999']),
        lambda events: events[1]['event_data']['res']['invocation'].update(module_args={'target': 'anything'}),
        lambda events: events[-1]['event_data']['ok'].update({'kaori-1': 1}),
        lambda events: events[-1]['event_data']['changed'].update({'kaori-1': 1}),
        lambda events: events.insert(-1, {'event': 'runner_on_failed'}),
    ],
)
def test_missing_duplicate_cross_target_extra_or_mutating_event_fails_closed(change):
    events = _events()
    change(events)
    with pytest.raises(AutomationPilotDenied):
        _run(events).finish(status='successful', rc=0)


def test_unknown_remains_valid_partial_observation_not_successful_full_preflight():
    events = _events()
    events[0]['event_data']['res']['clock'].update(state='unknown', synchronized=None)
    events[0]['event_data']['res']['routes'].update(state='unknown', networks=[])
    result = _run(events).finish(status='successful', rc=0)
    assert result.hosts[0].clock['state'] == 'unknown'
    assert result.hosts[0].network['routes']['state'] == 'unknown'
    assert result.full_preflight_verified is False


def test_returned_private_projection_cannot_mutate_canonical_observation_after_finish():
    result = _run(_events()).finish(status='successful', rc=0)
    host = result.hosts[0]
    host.network['interfaces']['addresses'].append('172.20.99.1/24')
    host.clock['synchronized'] = False
    host.prerequisites['resolver']['nameserver_count'] = 999
    assert host.network['interfaces']['addresses'] == ['172.20.10.1/24']
    assert host.clock['synchronized'] is True
    assert host.prerequisites['resolver']['nameserver_count'] == 1
