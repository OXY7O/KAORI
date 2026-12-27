from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from scripts.devcontainer import worker_result_network as net


@dataclass
class Host:
    address: str
    port: int


def test_exact_endpoints_and_default_deny():
    endpoints = net.exact_endpoints(
        '172.30.0.2', (Host('192.168.174.104', 22), Host('192.168.174.105', 22), Host('192.168.174.106', 22))
    )
    assert endpoints == (
        ('172.30.0.2', 8200),
        ('192.168.174.104', 22),
        ('192.168.174.105', 22),
        ('192.168.174.106', 22),
    )
    baseline = net.ruleset(())
    assert baseline.count('policy drop') == 2
    assert 'accept' not in baseline
    cutoff = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    bound = net.ruleset(endpoints, cutoff=cutoff, timeout_seconds=30)
    assert bound.count('accept') == 2
    assert 'ip6' not in bound
    assert 'ct state established accept' in bound
    assert '172.30.0.2 . 8200 timeout 30s' in bound
    assert 'flags timeout' in bound
    assert bound.count('meta time < "2026-12-27 12:00:00"') == 2
    assert 'tcp dport 53' not in bound


@pytest.mark.parametrize(
    'provider,hosts',
    [
        ('8.8.8.8', (Host('192.168.1.2', 22), Host('192.168.1.3', 22), Host('192.168.1.4', 22))),
        ('127.0.0.11', (Host('192.168.1.2', 22), Host('192.168.1.3', 22), Host('192.168.1.4', 22))),
        ('172.30.0.2', (Host('192.168.1.2', 22), Host('192.168.1.2', 23), Host('192.168.1.4', 22))),
        ('172.30.0.2', (Host('192.168.1.2', 22), Host('192.168.1.3', 22), Host('172.30.0.2', 22))),
        ('172.30.0.2', (Host('192.168.1.2', 22), Host('192.168.1.3', 22))),
        ('172.30.0.2', (Host('192.168.1.2', 22), Host('192.168.1.3', 22), Host('192.168.1.4', True))),
        ('172.30.0.2', (Host('192.168.1.2', 22), Host('192.168.1.3', 22), Host('::1', 22))),
    ],
)
def test_refuses_nonexact_endpoints(provider, hosts):
    with pytest.raises(ValueError):
        net.exact_endpoints(provider, hosts)


def test_ruleset_refuses_arbitrary_allowlist():
    with pytest.raises(ValueError):
        net.ruleset((('192.168.1.2', 22),))
    with pytest.raises(ValueError):
        net.ruleset((('172.30.0.2', 8200), ('192.168.1.2', 22), ('192.168.1.3', 22), ('1.1.1.1', 22)))


def test_kernel_readback_requires_exact_rules():
    eps = (('172.30.0.2', 8200), ('192.168.1.2', 22), ('192.168.1.3', 22), ('192.168.1.4', 22))
    cutoff = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    data = net.expected_readback(eps, cutoff=cutoff, timeout_seconds=30)
    assert net.matches_readback(data, eps, cutoff=cutoff, timeout_seconds=30)
    data['nftables'][-1]['rule']['expr'][-1] = {'drop': None}
    assert not net.matches_readback(data, eps, cutoff=cutoff, timeout_seconds=30)
    assert not net.matches_readback(net.expected_readback(()), eps, cutoff=cutoff, timeout_seconds=30)


def test_timed_kernel_gate_never_accepts_missing_or_extended_deadline():
    from copy import deepcopy

    eps = (('172.30.0.2', 8200), ('192.168.1.2', 22), ('192.168.1.3', 22), ('192.168.1.4', 22))
    cutoff = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    with pytest.raises(ValueError):
        net.ruleset(eps)
    with pytest.raises(ValueError):
        net.ruleset(eps, cutoff=cutoff, timeout_seconds=91)
    expected = net.expected_readback(eps, cutoff=cutoff, timeout_seconds=30)
    assert net.matches_readback(expected, eps, cutoff=cutoff, timeout_seconds=30)
    mutated = deepcopy(expected)
    mutated['nftables'][-1]['rule']['expr'][0]['match']['right'] = (cutoff + timedelta(seconds=1)).strftime(
        '%Y-%m-%d %H:%M:%S'
    )
    assert not net.matches_readback(mutated, eps, cutoff=cutoff, timeout_seconds=30)
    mutated = deepcopy(expected)
    item = next(row['set'] for row in mutated['nftables'] if 'set' in row)
    item['elem'][0]['elem']['timeout'] = 31
    assert not net.matches_readback(mutated, eps, cutoff=cutoff, timeout_seconds=30)
    mutated = deepcopy(expected)
    next(row['set'] for row in mutated['nftables'] if 'set' in row).pop('elem')
    assert not net.matches_readback(mutated, eps, cutoff=cutoff, timeout_seconds=30)
