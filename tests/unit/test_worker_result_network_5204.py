from dataclasses import dataclass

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
    bound = net.ruleset(endpoints)
    assert bound.count('accept') == 8
    assert 'ip6' not in bound
    assert 'ct state established accept' in bound
    assert 'tcp dport 8200' in bound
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
    data = net.expected_readback(eps)
    assert net.matches_readback(data, eps)
    data['nftables'][-1]['rule']['expr'][-1] = {'drop': None}
    assert not net.matches_readback(data, eps)
    assert not net.matches_readback(net.expected_readback(()), eps)
