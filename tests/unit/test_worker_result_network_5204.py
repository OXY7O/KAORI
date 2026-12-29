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


@pytest.mark.parametrize('fault', [None, 'missing', 'duplicate', 'foreign', 'provider', 'gate', 'network', 'rules'])
def test_active_gate_fresh_exact_batched_identity_before_kernel(monkeypatch, fault):
    import json
    from copy import deepcopy
    from threading import Event

    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    b = net.GateBinding(project, '1' * 64, '2' * 64, '172.30.0.2', 'sha256:' + '3' * 64, '4' * 64)
    gate_id = '5' * 64
    network = {
        'Id': b.network_id,
        'Name': project + '_default',
        'Driver': 'bridge',
        'Scope': 'local',
        'Labels': {'com.docker.compose.project': project},
    }
    provider = {
        'Id': b.provider_id,
        'Config': {'Labels': {'com.docker.compose.project': project, 'com.docker.compose.service': 'secret-store'}},
        'State': {'Running': True},
        'NetworkSettings': {
            'Networks': {project + '_default': {'NetworkID': b.network_id, 'IPAddress': b.provider_address}}
        },
    }
    gate = {
        'Id': gate_id,
        'Image': b.image,
        'State': {'Running': True},
        'Config': {
            'Labels': {'kaori.result.egress-nonce': b.launch_nonce},
            'User': '0:0',
            'Entrypoint': ['/bin/sh'],
            'Cmd': ['-c', f'exec sleep {net._GATE_PROCESS_SECONDS}'],
            'Env': ['TZ=UTC'],
        },
        'HostConfig': {
            'Privileged': False,
            'ReadonlyRootfs': True,
            'CapDrop': ['ALL'],
            'CapAdd': ['CAP_NET_ADMIN'],
            'SecurityOpt': ['no-new-privileges:true'],
            'PidMode': '',
            'NetworkMode': b.network_id,
        },
        'NetworkSettings': {'Networks': {project + '_default': {'NetworkID': b.network_id}}},
        'Mounts': [],
    }
    hosts = (Host('192.168.1.2', 22), Host('192.168.1.3', 22), Host('192.168.1.4', 22))
    endpoints = net.exact_endpoints(b.provider_address, hosts)
    with monkeypatch.context() as initial:
        initial.setattr(net.GateBinding, 'verify_provider', lambda self: self.verify_provider_rows(network, provider))
        service = net.ResultNetworkGate(b)
    service.identifier = gate_id
    service._active = True
    service._cutoff = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=40)
    service._timeout_seconds = 39
    rules = net.expected_readback(endpoints, cutoff=service._cutoff, timeout_seconds=39)
    calls = []
    started = [Event(), Event()]
    active_fault = fault

    def docker(*args, **kwargs):
        calls.append(args)
        if args == ('network', 'inspect', b.network_id):
            started[0].set()
            assert started[1].wait(1), 'independent identity reads should overlap'
            value = deepcopy(network)
            if active_fault == 'network':
                value['Driver'] = 'host'
            return json.dumps([value])
        if args == ('container', 'inspect', b.provider_id, gate_id):
            started[1].set()
            assert started[0].wait(1), 'independent identity reads should overlap'
            rows = deepcopy([gate, provider])
            if active_fault == 'missing':
                rows.pop()
            elif active_fault == 'duplicate':
                rows[1] = rows[0]
            elif active_fault == 'foreign':
                rows[1]['Id'] = '6' * 64
            elif active_fault == 'provider':
                rows[1]['NetworkSettings']['Networks'][project + '_default']['IPAddress'] = '172.30.0.3'
            elif active_fault == 'gate':
                rows[0]['HostConfig']['Privileged'] = True
            return json.dumps(rows)
        if args == ('exec', gate_id, 'nft', '-j', 'list', 'table', 'inet', net._TABLE):
            assert all(s.is_set() for s in started)
            return json.dumps(net.expected_readback(()) if active_fault == 'rules' else rules)
        raise AssertionError('unexpected native call')

    monkeypatch.setattr(net, '_docker', docker)
    assert service.verify_active(hosts) is (fault is None)
    assert len(calls) == (3 if fault in (None, 'rules') else 2)
    if fault is None:
        active_fault = 'provider'
        started = [Event(), Event()]
        calls.clear()
        assert not service.verify_active(hosts), 'a later identity drift must not use the earlier successful read'
        assert len(calls) == 2
        service._cutoff = datetime.now(UTC) - timedelta(seconds=1)
        calls.clear()
        assert not service.verify_active(hosts) and not calls
