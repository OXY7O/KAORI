"""Passive network evidence candidate for the next Kubespray preflight (#4800).

Only canonical target/intent and normalized worker observations are inputs.
No provider call, host probe, attestation, currentness or Plan admission.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from typing import Any

_PRIVATE = tuple(IPv4Network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
_ASSET_ID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
_MAX_ENTRIES = 512


@dataclass(frozen=True, slots=True)
class PassiveNetworkAssessment:
    status: str
    reason: str
    observed_hosts: int = 0
    full_preflight_verified: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _cluster_network(value: object) -> IPv4Network:
    if not isinstance(value, str):
        raise ValueError('unqualified cluster network')
    network = IPv4Network(value, strict=True)
    if (
        str(network) != value
        or not 8 <= network.prefixlen <= 24
        or not any(network.subnet_of(private) for private in _PRIVATE)
    ):
        raise ValueError('unqualified cluster network')
    return network


def _targets(targets: object) -> dict[str, IPv4Address]:
    if not isinstance(targets, dict) or len(targets) != 3:
        raise ValueError('unqualified target')
    result = {}
    for asset, raw in targets.items():
        if not isinstance(asset, str) or _ASSET_ID.fullmatch(asset) is None or not isinstance(raw, str):
            raise ValueError('unqualified target')
        address = IPv4Address(raw)
        if str(address) != raw or not any(address in private for private in _PRIVATE):
            raise ValueError('unqualified target')
        result[asset] = address
    if len(set(result.values())) != 3:
        raise ValueError('unqualified target')
    return result


def _observed_values(section: object, key: str) -> list[str]:
    if (
        not isinstance(section, dict)
        or set(section) != {'state', key}
        or section['state'] != 'observed'
        or not isinstance(section[key], list)
        or not 1 <= len(section[key]) <= _MAX_ENTRIES
        or any(not isinstance(value, str) or len(value) > 18 for value in section[key])
        or len(set(section[key])) != len(section[key])
    ):
        raise ValueError('incomplete observation')
    return section[key]


def _host_networks(row: dict[str, Any], expected: IPv4Address) -> tuple[set[IPv4Address], set[IPv4Network]]:
    interfaces = _observed_values(row['interfaces'], 'addresses')
    raw_routes = _observed_values(row['routes'], 'networks')
    addresses: set[IPv4Address] = set()
    networks: set[IPv4Network] = set()
    for value in interfaces:
        interface = IPv4Interface(value)
        if str(interface) != value or interface.ip.is_loopback or interface.ip in addresses:
            raise ValueError('incomplete observation')
        addresses.add(interface.ip)
        networks.add(interface.network)
    routes = set()
    for value in raw_routes:
        route = IPv4Network(value, strict=True)
        if str(route) != value or route.prefixlen == 0:
            raise ValueError('incomplete observation')
        routes.add(route)
    # A registered endpoint must actually occur in this host's address data
    # and have a non-default route in the complete passive observation.
    if expected not in addresses or not any(expected in route for route in routes):
        raise ValueError('incomplete observation')
    return addresses, networks | routes


def _complete_host_networks(targets: object, observations: object) -> set[IPv4Network]:
    expected = _targets(targets)
    if not isinstance(observations, list) or len(observations) != 3:
        raise ValueError('incomplete observation')
    seen: set[str] = set()
    addresses: set[IPv4Address] = set()
    networks: set[IPv4Network] = set()
    for row in observations:
        if (
            not isinstance(row, dict)
            or set(row) != {'asset_id', 'interfaces', 'routes'}
            or not isinstance(row['asset_id'], str)
            or row['asset_id'] not in expected
            or row['asset_id'] in seen
        ):
            raise ValueError('incomplete observation')
        asset = row['asset_id']
        host_addresses, host_networks = _host_networks(row, expected[asset])
        if addresses.intersection(host_addresses):
            raise ValueError('incomplete observation')
        seen.add(asset)
        addresses.update(host_addresses)
        networks.update(host_networks)
    if seen != set(expected):
        raise ValueError('incomplete observation')
    return networks


def assess_passive_network(
    targets: object, observations: object, *, pod_cidr: object, service_cidr: object
) -> PassiveNetworkAssessment:
    """Assess CIDR non-overlap only; never qualifies reachability or a gate."""
    try:
        pod = _cluster_network(pod_cidr)
        service = _cluster_network(service_cidr)
    except (ValueError, TypeError):
        return PassiveNetworkAssessment('blocked', 'invalid_cluster_cidrs')
    if pod.overlaps(service):
        return PassiveNetworkAssessment('blocked', 'invalid_cluster_cidrs')
    try:
        networks = _complete_host_networks(targets, observations)
    except (ValueError, TypeError):
        return PassiveNetworkAssessment('unknown', 'incomplete_observation')
    if any(pod.overlaps(network) or service.overlaps(network) for network in networks):
        return PassiveNetworkAssessment('blocked', 'network_overlap', 3)
    return PassiveNetworkAssessment('observed_nonoverlap', 'bounded_observations_only', 3)
