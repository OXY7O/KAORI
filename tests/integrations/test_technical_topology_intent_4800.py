"""Prospective source-bound topology and protocol requirements, not network probes."""

import pytest

from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology

_IDS = (
    '00000000-0000-4000-8000-000000000001',
    '00000000-0000-4000-8000-000000000002',
    '00000000-0000-4000-8000-000000000003',
)


def _members():
    return {
        _IDS[0]: {'role': 'control_plane', 'address': '172.20.10.4', 'ssh_port': 22},
        _IDS[1]: {'role': 'worker', 'address': '172.20.10.5', 'ssh_port': 22},
        _IDS[2]: {'role': 'worker', 'address': '172.20.10.6', 'ssh_port': 2222},
    }


def _intent():
    return {
        'kube_version': '1.36.4',
        'container_manager': 'containerd',
        'kube_network_plugin': 'calico',
        'calico_network_backend': 'vxlan',
        'calico_vxlan_mode': 'Always',
        'calico_ipip_mode': 'Never',
        'typha_enabled': False,
        'calico_wireguard_enabled': False,
        'kube_proxy_mode': 'ipvs',
        'etcd_deployment_type': 'host',
        'high_availability': False,
        'api_asset_id': _IDS[0],
        'api_address': '172.20.10.4',
        'api_port': 6443,
        'etcd_members': [_IDS[0]],
    }


def test_exact_prospective_topology_produces_fixed_path_intent_only():
    result = assess_technical_topology(_members(), _intent())
    assert result.status == 'prospective_intent_only'
    assert result.control_plane_count == 1 and result.worker_count == 2
    assert result.etcd_member_count == 1
    assert len(result.peer_paths) == 10
    assert {(path.kind, path.protocol, path.port) for path in result.peer_paths} == {
        ('api', 'tcp', 6443),
        ('kubelet', 'tcp', 10250),
        ('vxlan', 'udp', 4789),
    }
    assert all(path.source_asset != path.destination_asset for path in result.peer_paths)
    assert {path.destination_asset for path in result.peer_paths if path.kind == 'api'} == {_IDS[0]}
    assert result.requires_network_policy_evidence is True
    assert result.requires_dns_resolution_evidence is True
    assert result.requires_privilege_evidence is True
    assert result.full_preflight_verified is False
    assert result.execution_authorized is False
    assert '172.20.10' not in repr(result)


@pytest.mark.parametrize(
    'change',
    [
        lambda members, intent: members[_IDS[1]].update(role='control_plane'),
        lambda members, intent: members[_IDS[1]].update(address=members[_IDS[0]]['address']),
        lambda members, intent: members[_IDS[1]].update(ssh_port=True),
        lambda members, intent: intent.update(api_asset_id=_IDS[1]),
        lambda members, intent: intent.update(api_address='172.20.10.99'),
        lambda members, intent: intent.update(api_port=443),
        lambda members, intent: intent.update(etcd_members=[_IDS[0], _IDS[1]]),
        lambda members, intent: intent.update(kube_version='1.36.5'),
        lambda members, intent: intent.update(kube_proxy_mode='nftables'),
        lambda members, intent: intent.update(calico_network_backend='bird'),
        lambda members, intent: intent.update(typha_enabled=0),
        lambda members, intent: intent.update(high_availability=True),
        lambda members, intent: intent.update(execution_authorized=True),
    ],
)
def test_drift_or_self_reported_authority_never_qualifies_prospective_intent(change):
    members, intent = _members(), _intent()
    change(members, intent)
    result = assess_technical_topology(members, intent)
    assert result.status == 'blocked'
    assert result.peer_paths == ()
    assert result.execution_authorized is False
