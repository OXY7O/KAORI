"""Prospective topology and exact source-owned protocol intent (#4800).

The proposed v2.32.0 technical profile is a static candidate. No probe,
firewall mutation, service listener, quorum claim or execution admission.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network

_ASSET = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
_PRIVATE = tuple(IPv4Network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
_STATIC = {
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
}


@dataclass(frozen=True, slots=True)
class PeerPathRequirement:
    kind: str
    source_asset: str
    destination_asset: str
    protocol: str
    port: int


@dataclass(frozen=True, slots=True)
class TechnicalTopologyAssessment:
    status: str
    peer_paths: tuple[PeerPathRequirement, ...] = ()
    control_plane_count: int = 0
    worker_count: int = 0
    etcd_member_count: int = 0
    requires_network_policy_evidence: bool = True
    requires_dns_resolution_evidence: bool = True
    requires_privilege_evidence: bool = True
    full_preflight_verified: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _members(members: object) -> tuple[str, tuple[str, ...], dict[str, str]]:
    if not isinstance(members, dict) or len(members) != 3:
        raise ValueError('unqualified prospective topology')
    control_planes: list[str] = []
    workers: list[str] = []
    addresses: dict[str, str] = {}
    for asset, row in members.items():
        if (
            not isinstance(asset, str)
            or _ASSET.fullmatch(asset) is None
            or not isinstance(row, dict)
            or set(row) != {'role', 'address', 'ssh_port'}
            or not isinstance(row['address'], str)
            or type(row['ssh_port']) is not int
            or not 1 <= row['ssh_port'] <= 65535
        ):
            raise ValueError('unqualified prospective topology')
        address = IPv4Address(row['address'])
        if str(address) != row['address'] or not any(address in network for network in _PRIVATE):
            raise ValueError('unqualified prospective endpoint')
        if row['role'] == 'control_plane':
            control_planes.append(asset)
        elif row['role'] == 'worker':
            workers.append(asset)
        else:
            raise ValueError('unqualified prospective topology')
        addresses[asset] = row['address']
    if len(control_planes) != 1 or len(workers) != 2 or len(set(addresses.values())) != 3:
        raise ValueError('unqualified prospective topology')
    return control_planes[0], tuple(sorted(workers)), addresses


def _paths(master: str, workers: tuple[str, ...]) -> tuple[PeerPathRequirement, ...]:
    assets = (master, *workers)
    paths = [PeerPathRequirement('api', worker, master, 'tcp', 6443) for worker in workers]
    paths.extend(PeerPathRequirement('kubelet', master, worker, 'tcp', 10250) for worker in workers)
    paths.extend(
        PeerPathRequirement('vxlan', source, destination, 'udp', 4789)
        for source in assets
        for destination in assets
        if source != destination
    )
    return tuple(paths)


def prospective_peer_path_requirements(members: object) -> tuple[PeerPathRequirement, ...]:
    """Canonical topology-only peer paths; no policy or admission assertion."""
    master, workers, _ = _members(members)
    return _paths(master, workers)


def assess_technical_topology(members: object, intent: object) -> TechnicalTopologyAssessment:
    """Derive prospective requirements; actual provider path evidence is separate."""
    try:
        master, workers, addresses = _members(members)
        expected = {
            **_STATIC,
            'api_asset_id': master,
            'api_address': addresses[master],
            'api_port': 6443,
            'etcd_members': [master],
        }
        # Canonical JSON comparison separates bool, float and int identities.
        if not isinstance(intent, dict) or json.dumps(intent, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise ValueError('unqualified prospective intent')
    except (ValueError, TypeError, RecursionError):
        return TechnicalTopologyAssessment('blocked')
    return TechnicalTopologyAssessment('prospective_intent_only', _paths(master, workers), 1, 2, 1)
