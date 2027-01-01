from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer.combined_linux_native_sources import (
    EndpointPolicyObservation,
    LocalSourceBinding,
    SourceRefused,
)
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, packets_for_asset
from scripts.devcontainer.combined_vmware_network_source import (
    VMwareMember,
    bind_vmware_policy_readers,
    qualify_vmware_source,
)


@pytest.fixture
def fixture():
    members = tuple(
        VMwareMember(str(UUID(int=i + 1)), f'192.168.174.{i + 10}', sha256(str(i).encode()).hexdigest())
        for i in range(3)
    )
    observed = dict(
        schema='kaori.native-vmware-network-observation.v1',
        host_ref='a' * 64,
        vmrun_sha256='b' * 64,
        adapter_ref='c' * 64,
        network='VMnet8',
        ipv4='192.168.174.1',
        prefix=24,
        nat_service='running',
        bindings=[dict(component='vmware', enabled=True)],
        assets=[dict(asset_id=m.asset_id, nic_sha256=m.nic_sha256, mode='nat', network='VMnet8') for m in members],
        forwarding='unknown',
        complete_enforcement=False,
    )
    return members, observed


def test_exact_vmware_source_observation_is_not_complete_policy(fixture):
    members, observed = fixture
    source = qualify_vmware_source(observed, members=members, implementation='d' * 64)
    assert source.forwarding == 'unknown' and source.complete_enforcement is False
    assert source.members == members
    assert source == qualify_vmware_source(observed, members=members[::-1], implementation='d' * 64)
    assert (
        source.source_fingerprint
        != qualify_vmware_source(observed, members=members, implementation='e' * 64).source_fingerprint
    )


@pytest.mark.parametrize(
    'change',
    [
        {'forwarding': 'allowed'},
        {'complete_enforcement': True},
        {'network': 'VMnet1'},
        {'prefix': 30},
        {'nat_service': 'stopped'},
        {'assets': []},
        {'host_ref': 'bad'},
    ],
)
def test_wrong_or_overclaimed_topology_refused(fixture, change):
    members, observed = fixture
    with pytest.raises(SourceRefused):
        qualify_vmware_source(dict(observed, **change), members=members, implementation='d' * 64)


def test_wrong_native_nic_refused(fixture):
    members, observed = fixture
    wrong = deepcopy(observed)
    wrong['assets'][0]['nic_sha256'] = 'f' * 64
    with pytest.raises(SourceRefused):
        qualify_vmware_source(wrong, members=members, implementation='d' * 64)


def test_actual_adapter_preserves_local_deny_and_never_promotes_candidate(fixture):
    members, obs = fixture
    source = qualify_vmware_source(obs, members=members, implementation='d' * 64)
    authority = NetworkPolicyAuthority(
        Ed25519PrivateKey.generate().public_key().public_bytes_raw(), '1' * 64, source.source_fingerprint
    )
    cp, *workers = [m.asset_id for m in members]
    inventory = {m.asset_id: dict(address=m.address) for m in members}
    paths = tuple(
        [SimpleNamespace(kind='api', source_asset=w, destination_asset=cp, protocol='tcp', port=6443) for w in workers]
        + [
            SimpleNamespace(kind='kubelet', source_asset=cp, destination_asset=w, protocol='tcp', port=10250)
            for w in workers
        ]
        + [
            SimpleNamespace(kind='vxlan', source_asset=a, destination_asset=b, protocol='udp', port=4789)
            for a in inventory
            for b in inventory
            if a != b
        ]
    )
    endpoints = {}
    for a in inventory:
        candidates = tuple(NativePathCandidate(p, 'allowed') for p in packets_for_asset(inventory, paths, a))
        endpoints[a] = EndpointPolicyObservation(
            LocalSourceBinding(
                'network_path_policy', a, sha256(a.encode()).hexdigest(), '2' * 64, network_namespace_ref='3' * 64
            ),
            'unknown',
            'unknown',
            '4' * 64,
            path_candidates=(replace(candidates[0], candidate='denied'), *candidates[1:]),
        )
    current = [source]
    complete, forward = bind_vmware_policy_readers(
        selected=source,
        authority=authority,
        inventory=inventory,
        paths=paths,
        read_source=lambda: current[0],
        read_endpoint=endpoints.__getitem__,
    )
    ev = complete(cp)
    assert set(s for _, s in ev.decisions) == {'denied', 'unknown'}
    assert forward(ev.decisions[0][0]).state == 'unknown'
    current[0] = replace(source, evidence_ref='5' * 64)
    with pytest.raises(SourceRefused):
        complete(cp)


def test_native_enumeration_order_is_not_policy_drift(fixture):
    members, observed = fixture
    baseline = qualify_vmware_source(observed, members=members, implementation='d' * 64)
    observed['assets'].reverse()
    assert qualify_vmware_source(observed, members=members, implementation='d' * 64) == baseline
    observed['assets'][0] = observed['assets'][1]
    with pytest.raises(SourceRefused):
        qualify_vmware_source(observed, members=members, implementation='d' * 64)


def test_replaced_script_refused_before_windows_process(fixture, tmp_path, monkeypatch):
    from pathlib import Path

    from scripts.devcontainer import combined_vmware_network_source as adapter

    members, _ = fixture
    raw = b'approved'
    py = Path(adapter.__file__)
    digest = sha256(py.read_bytes()).digest()
    exe = tmp_path / 'powershell.exe'
    exe.write_bytes(b'fixture')
    pin = sha256(exe.read_bytes()).hexdigest()
    script = tmp_path / 'capture.ps1'
    script.write_bytes(b'unapproved marker')
    monkeypatch.setattr(adapter, 'SCRIPT', script)
    monkeypatch.setattr(adapter, '_POWERSHELL', str(exe))
    monkeypatch.setattr(adapter, '_protected_read', lambda path: path.read_bytes())
    monkeypatch.setattr(adapter, '_LOADED_PYTHON_DIGEST', digest)
    called = []
    monkeypatch.setattr(adapter.subprocess, 'run', lambda *a, **kw: called.append(a))
    with pytest.raises(SourceRefused):
        adapter.read_vmware_source(
            members, expected_implementation=adapter._implementation(raw, digest, pin), expected_powershell_sha256=pin
        )
    assert called == []
