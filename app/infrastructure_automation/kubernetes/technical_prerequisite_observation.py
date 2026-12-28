"""Redacted local prerequisite observations for the technical preflight candidate.

This is not runtime or gate admission. The future source-bound worker must
authenticate observations, exact scope, currentness and policy independently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_ASSET = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
_PORTS = frozenset({'tcp:22', 'tcp:2379', 'tcp:2380', 'tcp:6443', 'tcp:10250', 'tcp:10257', 'tcp:10259', 'udp:4789'})
_MODULES = frozenset({'br_netfilter', 'overlay', 'vxlan', 'ip_vs'})
_SECTIONS = frozenset({'service_manager', 'cgroup', 'swap', 'resolver', 'ports', 'kernel', 'module_availability'})


@dataclass(frozen=True, slots=True)
class LocalPrerequisiteAssessment:
    status: str
    observed_hosts: int = 0
    swap_change_hosts: int = 0
    port_review_hosts: int = 0
    kernel_activation_hosts: int = 0
    full_preflight_verified: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _section(row: dict, key: str, fields: set[str]) -> dict:
    value = row.get(key)
    if not isinstance(value, dict) or set(value) != fields | {'state'} or value['state'] != 'observed':
        raise ValueError('incomplete prerequisite observation')
    return value


def _bounded_count(value: object, upper: int = 4096) -> int:
    if type(value) is not int or not 0 <= value <= upper:
        raise ValueError('incomplete prerequisite observation')
    return value


def _members(value: object, allowed: frozenset[str]) -> set[str]:
    if (
        not isinstance(value, list)
        or len(value) > len(allowed)
        or any(not isinstance(item, str) or item not in allowed for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError('incomplete prerequisite observation')
    return set(value)


def _host_state(row: object) -> tuple[str, bool, bool, bool]:
    if not isinstance(row, dict) or set(row) != _SECTIONS:
        raise ValueError('incomplete prerequisite observation')
    service = _section(row, 'service_manager', {'systemd'})['systemd']
    mode = _section(row, 'cgroup', {'mode'})['mode']
    swap = _bounded_count(_section(row, 'swap', {'active_count'})['active_count'])
    resolver = _bounded_count(_section(row, 'resolver', {'nameserver_count'})['nameserver_count'])
    ports = _section(row, 'ports', {'occupied', 'tcp_nodeport_occupied_count'})
    occupied = _members(ports['occupied'], _PORTS)
    nodeports = _bounded_count(ports['tcp_nodeport_occupied_count'], 2768)
    kernel = _section(row, 'kernel', {'overlay_filesystem_listed', 'modules_listed'})
    overlay = kernel['overlay_filesystem_listed']
    modules = _members(kernel['modules_listed'], _MODULES)
    availability = row['module_availability']
    if (
        not isinstance(availability, dict)
        or set(availability) != {'state', 'modules_available'}
        or availability['state'] not in ('observed', 'unknown')
    ):
        raise ValueError('incomplete module index observation')
    indexed = _members(availability['modules_available'], _MODULES)
    if availability['state'] == 'unknown' and indexed:
        raise ValueError('incomplete module index observation')
    present = modules | ({'overlay'} if overlay is True else set())
    kernel_review = not _MODULES.issubset(present)

    if type(service) is not bool or mode not in ('v2', 'v1_or_hybrid') or type(overlay) is not bool:
        raise ValueError('incomplete prerequisite observation')
    # SSH port occupancy is expected; other candidate service ports require
    # prospective role/bind-address review, not a reachability inference.
    port_review = bool(occupied - {'tcp:22'}) or nodeports > 0
    swap_review = swap > 0
    if not service or mode == 'v1_or_hybrid' or resolver == 0:
        return 'blocked', swap_review, port_review, kernel_review
    # A loadable/built-in module might not be listed. Absence is unknown,
    # never an automatic claim that such a kernel is incompatible.
    if not _MODULES.issubset(present | indexed):
        return 'unknown', swap_review, port_review, kernel_review
    return 'observed', swap_review, port_review, kernel_review


def assess_local_prerequisites(roles: object, rows: object) -> LocalPrerequisiteAssessment:
    """Return only prospective findings, never a full technical gate."""
    if (
        not isinstance(roles, dict)
        or len(roles) != 3
        or any(not isinstance(asset, str) or _ASSET.fullmatch(asset) is None for asset in roles)
        or list(roles.values()).count('control_plane') != 1
        or list(roles.values()).count('worker') != 2
        or not isinstance(rows, dict)
        or set(rows) != set(roles)
    ):
        return LocalPrerequisiteAssessment('unknown')
    try:
        observed = [_host_state(rows[asset]) for asset in roles]
    except (ValueError, TypeError):
        return LocalPrerequisiteAssessment('unknown')
    states = [item[0] for item in observed]
    swaps = sum(item[1] for item in observed)
    ports = sum(item[2] for item in observed)
    activation = sum(item[3] for item in observed)
    if 'blocked' in states:
        status = 'blocked'
    elif 'unknown' in states:
        status = 'unknown'
    elif swaps or ports or activation:
        status = 'requires_review'
    else:
        status = 'observed_prerequisites'
    return LocalPrerequisiteAssessment(status, 3, swaps, ports, activation)
