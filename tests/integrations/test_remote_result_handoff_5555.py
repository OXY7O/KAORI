"""Synthetic signature and exact partial result contract; no runtime or provider I/O."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_preflight_facts import (
    RemoteFactsReview,
    RemoteFactsStream,
    RemoteFactsTarget,
    RemoteLinuxFacts,
)
from app.infrastructure_automation.remote_result_handoff import (
    RemoteResultBinding,
    build_remote_result_handoff,
    verify_remote_result_handoff,
)
from app.infrastructure_automation.source import AutomationPilotDenied

_NOW = datetime(2026, 11, 29, tzinfo=UTC)
_TARGETS = tuple(
    RemoteFactsTarget(f'kaori-{i}', f'00000000-0000-4000-8000-{i:012d}', role)
    for i, role in enumerate(('control_plane', 'worker', 'worker'), 1)
)
_BINDING = RemoteResultBinding('00000000-0000-4000-8000-000000000010', 'a' * 64, *('b' * 64,) * 5)


def _payload():
    hosts = tuple(
        RemoteLinuxFacts(
            target.asset_id,
            target.role,
            'Ubuntu',
            '24.04',
            '6.8.0',
            'x86_64',
            'apt',
            '3.12.0',
            2,
            4096,
            40,
            20,
            1000,
            True,
            True,
        )
        for target in _TARGETS
    )
    return {
        'schema': 'kaori.automation.remote_facts_handoff.v1',
        'binding': asdict(_BINDING),
        'issued_at': _NOW.isoformat(),
        'expires_at': (_NOW + timedelta(minutes=2)).isoformat(),
        'facts': RemoteFactsReview(hosts).committed_summary(),
    }


def _wire(key, payload):
    return canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})


def _verify(key, wire, **overrides):
    kwargs = {
        'binding': _BINDING,
        'targets': _TARGETS,
        'verification_key': key.public_key(),
        'not_before': _NOW - timedelta(seconds=1),
        'not_after': _NOW + timedelta(minutes=3),
        'now': _NOW,
    }
    return verify_remote_result_handoff(wire, **{**kwargs, **overrides})


def test_signed_exact_partial_result():
    key = Ed25519PrivateKey.generate()
    result = _verify(key, _wire(key, _payload()))
    assert len(result.facts.hosts) == 3
    assert result.execution_authorized is False
    assert result.facts.committed_summary()['full_preflight_verified'] is False


@pytest.mark.parametrize(
    'field',
    [
        'job_public_id',
        'attempt_nonce',
        'parameter_fingerprint',
        'source_review_fingerprint',
        'worker_review_fingerprint',
        'target_review_fingerprint',
        'runtime_evidence_fingerprint',
    ],
)
def test_signed_foreign_scope_denied(field):
    key = Ed25519PrivateKey.generate()
    value = '00000000-0000-4000-8000-000000000011' if field == 'job_public_id' else 'c' * 64
    with pytest.raises(AutomationPilotDenied):
        _verify(key, _wire(key, _payload()), binding=replace(_BINDING, **{field: value}))


@pytest.mark.parametrize(
    'change',
    [
        {'capacity_sufficient': False},
        {'cpu_count': True},
        {'root_available_gib': 41},
        {'os_supported': False},
        {'asset_id': '00000000-0000-4000-8000-000000000009'},
        {'role': 'worker'},
        {'extra': 'raw'},
    ],
)
def test_signed_invalid_host_denied(change):
    key = Ed25519PrivateKey.generate()
    payload = _payload()
    payload['facts']['hosts'][0].update(change)
    with pytest.raises(AutomationPilotDenied):
        _verify(key, _wire(key, payload))


def test_signature_time_size_and_authority_denials():
    key = Ed25519PrivateKey.generate()
    payload = _payload()
    wire = _wire(key, payload)
    with pytest.raises(AutomationPilotDenied):
        _verify(Ed25519PrivateKey.generate(), wire)
    with pytest.raises(AutomationPilotDenied):
        _verify(key, wire, now=_NOW + timedelta(minutes=2))
    with pytest.raises(AutomationPilotDenied):
        _verify(key, wire + b' ')
    with pytest.raises(AutomationPilotDenied):
        _verify(key, b' ' * 16385)
    payload['facts']['full_preflight_verified'] = True
    with pytest.raises(AutomationPilotDenied):
        _verify(key, _wire(key, payload))


@pytest.mark.parametrize(
    ('distribution', 'release', 'manager', 'expected'),
    [
        ('CentOSStream', '10', 'dnf', True),
        ('CentOSStream', '10', 'dnf5', True),
        ('CentOSStream', '9', 'dnf', False),
        ('CentOS', '10', 'dnf', False),
        ('CentOSStream', '10', 'apt', False),
        ('CentOSStream', '10', 'yum', False),
        ('OracleLinux', '9', 'yum', True),
    ],
)
def test_signed_centos_stream_support_is_recomputed(distribution, release, manager, expected):
    key = Ed25519PrivateKey.generate()
    payload = _payload()
    payload['facts']['hosts'][0].update(
        os_distribution=distribution, os_release=release, package_manager=manager, os_supported=expected
    )
    result = _verify(key, _wire(key, payload))
    assert result.facts.hosts[0].os_supported is expected
    assert result.execution_authorized is False
    payload['facts']['hosts'][0]['os_supported'] = not expected
    with pytest.raises(AutomationPilotDenied):
        _verify(key, _wire(key, payload))


@pytest.mark.parametrize(
    ('stream_release', 'worker_memory_mib', 'worker_os_supported', 'worker_capacity_sufficient'),
    [
        ('Stream', 4096, True, True),
        (None, 4096, False, True),
        ('Stream', 4095, True, False),
        ('Stream', 3622, True, False),
    ],
    ids=['all-evidence-exact', 'missing-worker-release', 'worker-below-floor', 'earlier-pilot-memory'],
)
def test_centos_stream_pilot_round_trips_through_signed_handoff(
    stream_release, worker_memory_mib, worker_os_supported, worker_capacity_sufficient
):
    stream = RemoteFactsStream(_TARGETS)
    for target in _TARGETS:
        affected_worker = target == _TARGETS[-1]
        facts = {
            'ansible_distribution': 'CentOS',
            'ansible_distribution_version': '10',
            'ansible_distribution_major_version': '10',
            'ansible_kernel': '6.12.0',
            'ansible_architecture': 'x86_64',
            'ansible_pkg_mgr': 'dnf',
            'ansible_python_version': '3.12.0',
            'ansible_processor_vcpus': 2,
            'ansible_memtotal_mb': worker_memory_mib if affected_worker else 4096,
            'ansible_effective_user_id': 1000,
            'ansible_mounts': [{'mount': '/', 'size_total': 40 * 1024**3, 'size_available': 20 * 1024**3}],
        }
        release = stream_release if affected_worker else 'Stream'
        if release is not None:
            facts['ansible_distribution_release'] = release
        assert (
            stream.event_handler(
                {
                    'event': 'runner_on_ok',
                    'event_data': {
                        'host': target.alias,
                        'task_action': 'ansible.builtin.setup',
                        'res': {'changed': False, 'ansible_facts': facts},
                    },
                }
            )
            is False
        )
    assert (
        stream.event_handler(
            {
                'event': 'playbook_on_stats',
                'event_data': {'ok': {target.alias: 1 for target in _TARGETS}, 'changed': {}},
            }
        )
        is False
    )
    observed = stream.finish(status='successful', rc=0)
    key = Ed25519PrivateKey.generate()
    payload = {**_payload(), 'facts': observed.committed_summary()}
    result = _verify(key, _wire(key, payload))
    assert result.facts == observed
    assert all(host.os_distribution == 'CentOSStream' for host in result.facts.hosts[:-1])
    worker = result.facts.hosts[-1]
    assert worker.os_distribution == ('CentOSStream' if worker_os_supported else 'CentOS')
    assert worker.os_supported is worker_os_supported
    assert worker.capacity_sufficient is worker_capacity_sufficient
    assert result.facts.committed_summary()['full_preflight_verified'] is False
    assert result.execution_authorized is False


def test_worker_builds_result_that_canonical_intake_accepts():
    key = Ed25519PrivateKey.generate()
    facts = _verify(key, _wire(key, _payload())).facts
    wire = build_remote_result_handoff(
        facts,
        binding=_BINDING,
        targets=_TARGETS,
        sign=key.sign,
        verification_key=key.public_key(),
        issued_at=_NOW,
        expires_at=_NOW + timedelta(minutes=2),
    )
    assert _verify(key, wire).facts == facts


@pytest.mark.parametrize('invalid', ['foreign-key', 'changed', 'foreign-target', 'too-long'])
def test_worker_denies_unqualified_handoff(invalid):
    key = Ed25519PrivateKey.generate()
    facts = _verify(key, _wire(key, _payload())).facts
    changes = {
        'foreign-key': {'sign': Ed25519PrivateKey.generate().sign},
        'foreign-target': {
            'targets': (*_TARGETS[:2], replace(_TARGETS[2], asset_id='ffffffff-ffff-ffff-ffff-ffffffffffff'))
        },
        'too-long': {'expires_at': _NOW + timedelta(minutes=6)},
    }
    if invalid == 'changed':
        facts = replace(facts, changed=True)
    kwargs = {
        'binding': _BINDING,
        'targets': _TARGETS,
        'sign': key.sign,
        'verification_key': key.public_key(),
        'issued_at': _NOW,
        'expires_at': _NOW + timedelta(minutes=2),
    }
    with pytest.raises(AutomationPilotDenied):
        build_remote_result_handoff(facts, **(kwargs | changes.get(invalid, {})))
