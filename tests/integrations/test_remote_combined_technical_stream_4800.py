"""Same-attempt combined source parser; no launched worker or live authority."""

from copy import deepcopy

import pytest
from test_remote_facts_stream_5512 import _facts
from test_remote_technical_stream_4800 import _TARGETS, _events

from app.infrastructure_automation.remote_combined_technical_stream import RemoteCombinedTechnicalStream
from app.infrastructure_automation.source import AutomationPilotDenied


def _combined():
    observations = _events()
    result = []
    for index, target in enumerate(_TARGETS):
        result.extend(
            [
                {
                    'event': 'runner_on_ok',
                    'event_data': {
                        'host': target.alias,
                        'task_action': 'ansible.builtin.setup',
                        'res': {'changed': False, 'ansible_facts': _facts()},
                    },
                    'stdout': 'secret-marker',
                },
                *observations[2 * index : 2 * index + 2],
            ]
        )
    recap = observations[-1]
    recap['event_data']['ok'] = {target.alias: 3 for target in _TARGETS}
    result.append(recap)
    return result


def _feed(events):
    stream = RemoteCombinedTechnicalStream(_TARGETS)
    for event in events:
        assert stream.event_handler(event) is False
    return stream


def test_same_attempt_facts_and_observations_are_joined_by_exact_asset_and_uid():
    events = _combined()
    stream = _feed(events)
    events[0]['event_data']['res']['ansible_facts']['ansible_memtotal_mb'] = 1
    events[1]['event_data']['res']['interfaces']['addresses'].clear()
    result = stream.finish(status='successful', rc=0)
    assert len(result.hosts) == 3
    for item, target in zip(result.hosts, _TARGETS, strict=True):
        assert item.facts.asset_id == item.technical.asset_id == target.asset_id
        assert item.facts.effective_user_id == item.technical.effective_uid == 1000
        assert item.facts.memory_mib == 8192
        assert item.technical.network['interfaces']['addresses']
    assert result.full_preflight_verified is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert 'secret-marker' not in repr(result)
    assert '172.20.10' not in repr(result)
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)


@pytest.mark.parametrize(
    'change',
    [
        lambda rows: rows.pop(0),
        lambda rows: rows.pop(2),
        lambda rows: rows.insert(1, deepcopy(rows[0])),
        lambda rows: rows[1]['event_data'].update(host='kaori-2'),
        lambda rows: rows[0]['event_data']['res'].update(changed=True),
        lambda rows: rows[0]['event_data']['res']['ansible_facts'].update(ansible_effective_user_id=0),
        lambda rows: rows[0]['event_data']['res']['ansible_facts'].update(ansible_mounts=[]),
        lambda rows: rows[1]['event_data']['res'].update(execution_authorized=True),
        lambda rows: rows[-1]['event_data']['ok'].update({'kaori-1': 2}),
        lambda rows: rows[-1]['event_data']['changed'].update({'kaori-1': 1}),
        lambda rows: rows.insert(-1, {'event': 'runner_on_failed'}),
        lambda rows: rows.append(deepcopy(rows[-1])),
        lambda rows: rows.insert(1, {'event': 'runner_on_start', 'event_data': {'host': 'kaori-2'}}),
    ],
)
def test_partial_duplicate_cross_host_mutating_or_mismatched_identity_is_refused(change):
    rows = _combined()
    change(rows)
    stream = _feed(rows)
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)
    assert stream.cancel_callback()


def test_explicit_cancel_and_nonzero_runner_exit_are_refused():
    stream = _feed(_combined())
    stream.request_cancel()
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)
    with pytest.raises(AutomationPilotDenied):
        _feed(_combined()).finish(status='successful', rc=1)
