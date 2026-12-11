"""Streaming facts callback contract; no native Runner or SSH invocation."""

from copy import deepcopy

import pytest

from app.infrastructure_automation.remote_preflight_facts import (
    RemoteFactsStream,
    RemoteFactsTarget,
    normalize_remote_facts,
)
from app.infrastructure_automation.source import AutomationPilotDenied

_TARGETS = tuple(
    RemoteFactsTarget(f'kaori-{i}', f'00000000-0000-4000-8000-{i:012d}', role)
    for i, role in enumerate(('control_plane', 'worker', 'worker'), start=1)
)


def _facts():
    return {
        'ansible_distribution': 'Ubuntu',
        'ansible_distribution_version': '24.04',
        'ansible_distribution_major_version': '24',
        'ansible_kernel': '6.8.0-41-generic',
        'ansible_architecture': 'x86_64',
        'ansible_pkg_mgr': 'apt',
        'ansible_python_version': '3.12.3',
        'ansible_processor_vcpus': 4,
        'ansible_memtotal_mb': 8192,
        'ansible_effective_user_id': 1000,
        'ansible_mounts': [{'mount': '/', 'size_total': 80 * 1024**3, 'size_available': 60 * 1024**3}],
        'ignored_fixture': 'secret-marker',
    }


def _events():
    return [
        {
            'event': 'runner_on_ok',
            'event_data': {
                'host': target.alias,
                'task_action': 'ansible.builtin.setup',
                'res': {'changed': False, 'ansible_facts': _facts()},
            },
            'stdout': 'secret-marker',
        }
        for target in _TARGETS
    ]


def _recap():
    return {
        'event': 'playbook_on_stats',
        'event_data': {'ok': {target.alias: 1 for target in _TARGETS}, 'changed': {}},
        'stdout': 'secret-marker',
    }


def _feed(stream, events):
    for event in events:
        assert stream.event_handler(event) is False


def test_stream_matches_batch_projection_without_retaining_raw_events():
    events, recap = _events(), _recap()
    expected = normalize_remote_facts(_TARGETS, events=deepcopy(events), stats=deepcopy(recap['event_data']))
    stream = RemoteFactsStream(_TARGETS)
    _feed(stream, [{'event': 'runner_on_start', 'event_data': {'host': 'kaori-1'}}])
    _feed(stream, events)
    _feed(stream, [recap])
    # Mutating input after callback cannot change projected facts or recap.
    events[0]['event_data']['res']['ansible_facts']['ansible_distribution'] = 'foreign'
    recap['event_data']['ok'].clear()
    assert not stream.cancel_callback()
    assert 'secret-marker' not in str(vars(stream))
    result = stream.finish(status='successful', rc=0)
    assert result == expected
    assert result.committed_summary()['execution_authorized'] is False
    assert result.committed_summary()['full_preflight_verified'] is False
    assert not stream._observed
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)


@pytest.mark.parametrize(
    'kind',
    [
        'runner_on_failed',
        'runner_on_unreachable',
        'runner_on_skipped',
        'runner_on_async_ok',
        'runner_on_async_poll',
        'runner_item_on_ok',
        'runner_retry',
        'runner_on_unknown',
        'playbook_on_no_hosts_matched',
        'playbook_on_include',
        'playbook_on_handler_task_start',
        'error',
    ],
)
def test_failed_or_unexpected_event_is_sticky(kind):
    stream = RemoteFactsStream(_TARGETS)
    _feed(stream, [{'event': kind, 'stdout': 'secret-marker'}])
    assert stream.cancel_callback()
    _feed(stream, [*_events(), _recap()])
    assert not stream._observed
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)


@pytest.mark.parametrize(
    'drift',
    [
        'missing',
        'duplicate',
        'foreign',
        'changed',
        'other_action',
        'bad_start',
        'malformed',
        'missing_recap',
        'early_recap',
        'duplicate_recap',
        'post_recap_task',
        'bad_recap',
    ],
)
def test_exact_results_and_recap_are_required(drift):
    events, recap = _events(), _recap()
    if drift == 'missing':
        events.pop()
    elif drift == 'duplicate':
        events.append(events[0])
    elif drift == 'foreign':
        events[0]['event_data']['host'] = 'foreign'
    elif drift == 'changed':
        events[0]['event_data']['res']['changed'] = True
    elif drift == 'other_action':
        events[0]['event_data']['task_action'] = 'shell'
    elif drift == 'bad_start':
        events.insert(0, {'event': 'runner_on_start', 'event_data': {'host': 'foreign'}})
    elif drift == 'malformed':
        events.append(None)
    elif drift == 'early_recap':
        events.insert(0, recap)
    elif drift == 'duplicate_recap':
        events.append(recap)
    elif drift == 'post_recap_task':
        events.extend((recap, events[0]))
    elif drift == 'bad_recap':
        recap['event_data']['changed'] = {'kaori-1': 1}
    stream = RemoteFactsStream(_TARGETS)
    _feed(stream, events)
    if drift != 'missing_recap':
        _feed(stream, [recap])
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)
    assert stream.cancel_callback()
    assert not stream._observed


@pytest.mark.parametrize(
    'status,rc',
    [
        ('failed', 0),
        ('canceled', 0),
        ('timeout', 0),
        ('successful', 1),
        ('successful', False),
        ('successful', '0'),
    ],
)
def test_successful_runner_status_and_exact_zero_required(status, rc):
    stream = RemoteFactsStream(_TARGETS)
    _feed(stream, [*_events(), _recap()])
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status=status, rc=rc)
    assert stream.cancel_callback()


def test_event_limit_counts_ignored_events():
    stream = RemoteFactsStream(_TARGETS)
    _feed(stream, [{'event': 'verbose'}] * 252 + [*_events(), _recap()])
    assert not stream.cancel_callback()
    assert stream.finish(status='successful', rc=0)
    stream = RemoteFactsStream(_TARGETS)
    _feed(stream, [{'event': 'verbose'}] * 253 + [*_events(), _recap()])
    assert stream.cancel_callback()
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)


def test_cancel_discards_facts_and_cannot_be_reversed():
    stream = RemoteFactsStream(_TARGETS)
    _feed(stream, _events())
    stream.request_cancel()
    _feed(stream, [_recap()])
    assert stream.cancel_callback()
    assert not stream._observed
    with pytest.raises(AutomationPilotDenied):
        stream.finish(status='successful', rc=0)


@pytest.mark.parametrize(
    ('release', 'major', 'stream_release', 'manager', 'expected'),
    [
        ('10', '10', 'Stream', 'dnf', True),
        ('10', '10', 'Stream', 'dnf5', True),
        ('10', '10', None, 'dnf', False),
        ('10', '10', 'Core', 'dnf', False),
        ('9', '9', 'Stream', 'dnf', False),
        ('10', '9', 'Stream', 'dnf', False),
        ('10', '10', 'Stream', 'apt', False),
        ('10', '10', 'Stream', 'yum', False),
    ],
)
def test_centos_stream_requires_native_release_evidence(release, major, stream_release, manager, expected):
    events = _events()
    facts = events[0]['event_data']['res']['ansible_facts']
    facts.update(
        ansible_distribution='CentOS',
        ansible_distribution_version=release,
        ansible_distribution_major_version=major,
        ansible_pkg_mgr=manager,
    )
    if stream_release is not None:
        facts['ansible_distribution_release'] = stream_release
    result = normalize_remote_facts(_TARGETS, events=events, stats=_recap()['event_data'])
    assert result.hosts[0].os_supported is expected
    if expected:
        assert result.hosts[0].os_distribution == 'CentOSStream'
        assert result.hosts[0].os_release == '10'
    assert result.execution_authorized is False


def test_raw_canonical_stream_alias_is_not_native_evidence():
    events = _events()
    events[0]['event_data']['res']['ansible_facts']['ansible_distribution'] = 'CentOSStream'
    with pytest.raises(AutomationPilotDenied):
        normalize_remote_facts(_TARGETS, events=events, stats=_recap()['event_data'])
