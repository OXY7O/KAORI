"""Strict private projection of the two disabled technical collector results.

Only bounded canonical observations are retained, never arbitrary Runner
fields, commands, credentials or self-reported authorization.
"""

from __future__ import annotations

from ipaddress import IPv4Interface, IPv4Network
from typing import Any

_FLAGS = frozenset({'changed', 'full_preflight_verified', 'execution_authorized', 'mutation_authorized'})
_METADATA = frozenset({'_ansible_no_log', 'invocation', 'ansible_facts'})
_FIRST = frozenset({'observations_contract', 'interfaces', 'routes', 'clock', 'effective_uid'})
_SECOND = frozenset(
    {
        'prerequisites_contract',
        'service_manager',
        'cgroup',
        'swap',
        'resolver',
        'ports',
        'kernel',
        'module_availability',
    }
)
_PORTS = frozenset({'tcp:22', 'tcp:2379', 'tcp:2380', 'tcp:6443', 'tcp:10250', 'tcp:10257', 'tcp:10259', 'udp:4789'})
_MODULES = frozenset({'br_netfilter', 'overlay', 'vxlan', 'ip_vs'})


def _deny() -> ValueError:
    return ValueError('Technical observation result is incomplete or unqualified')


def _payload(result: object, fields: frozenset[str]) -> dict[str, Any]:
    if (
        not isinstance(result, dict)
        or set(result) - (fields | _FLAGS | _METADATA)
        or not (fields | _FLAGS).issubset(result)
        or any(result[key] is not False for key in _FLAGS)
        or result.get('_ansible_no_log', False) is not False
    ):
        raise _deny()
    if 'invocation' in result and result['invocation'] != {'module_args': {}}:
        raise _deny()
    if 'ansible_facts' in result:
        facts = result['ansible_facts']
        if not isinstance(facts, dict) or set(facts) - {'discovered_interpreter_python'}:
            raise _deny()
        if any(not isinstance(value, str) or len(value) > 512 for value in facts.values()):
            raise _deny()
    return result


def _section(value: object, fields: set[str]) -> tuple[str, dict[str, Any]]:
    if not isinstance(value, dict) or set(value) != fields | {'state'} or value['state'] not in ('observed', 'unknown'):
        raise _deny()
    return value['state'], value


def _integer(value: object, limit: int, *, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= limit:
        raise _deny()
    return value


def _members(value: object, allowed: frozenset[str]) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > len(allowed)
        or any(not isinstance(item, str) or item not in allowed for item in value)
        or len(set(value)) != len(value)
    ):
        raise _deny()
    return sorted(value)


def _network_section(value: object, field: str, *, routes: bool) -> dict[str, Any]:
    state, row = _section(value, {field})
    items = row[field]
    if (
        not isinstance(items, list)
        or len(items) > 512
        or any(not isinstance(item, str) or len(item) > 18 for item in items)
        or len(set(items)) != len(items)
        or (state == 'unknown' and items)
        or (state == 'observed' and not routes and not items)
    ):
        raise _deny()
    for item in items:
        parsed = IPv4Network(item, strict=True) if routes else IPv4Interface(item)
        if str(parsed) != item or (routes and parsed.prefixlen == 0):
            raise _deny()
    return {'state': state, field: sorted(items)}


def normalize_technical_observations(result: object) -> dict[str, Any]:
    row = _payload(result, _FIRST)
    if row['observations_contract'] != 'linux.remote_preflight.technical_observations.v1':
        raise _deny()
    state, clock = _section(row['clock'], {'synchronized', 'observed_epoch_ms'})
    synced = clock['synchronized']
    if (state == 'observed' and type(synced) is not bool) or (state == 'unknown' and synced is not None):
        raise _deny()
    return {
        'interfaces': _network_section(row['interfaces'], 'addresses', routes=False),
        'routes': _network_section(row['routes'], 'networks', routes=True),
        'clock': {
            'state': state,
            'synchronized': synced,
            'observed_epoch_ms': _integer(clock['observed_epoch_ms'], 2**63 - 1, minimum=1),
        },
        'effective_uid': _integer(row['effective_uid'], 2**32 - 1),
    }


def _scalar_section(value: object, field: str, kind: str) -> dict[str, Any]:
    state, row = _section(value, {field})
    data = row[field]
    if state == 'unknown':
        if data is not None:
            raise _deny()
    elif kind == 'boolean':
        if type(data) is not bool:
            raise _deny()
    elif kind == 'cgroup':
        if data not in ('v2', 'v1_or_hybrid'):
            raise _deny()
    else:
        data = _integer(data, 4096)
    return {'state': state, field: data}


def _port_section(value: object) -> dict[str, Any]:
    state, row = _section(value, {'occupied', 'tcp_nodeport_occupied_count'})
    ports = _members(row['occupied'], _PORTS)
    count = row['tcp_nodeport_occupied_count']
    if state == 'unknown':
        if ports or count is not None:
            raise _deny()
    else:
        count = _integer(count, 2768)
    return {'state': state, 'occupied': ports, 'tcp_nodeport_occupied_count': count}


def _kernel_section(value: object) -> dict[str, Any]:
    state, row = _section(value, {'overlay_filesystem_listed', 'modules_listed'})
    modules = _members(row['modules_listed'], _MODULES)
    overlay = row['overlay_filesystem_listed']
    if state == 'unknown':
        if modules or overlay is not None:
            raise _deny()
    elif type(overlay) is not bool:
        raise _deny()
    return {'state': state, 'overlay_filesystem_listed': overlay, 'modules_listed': modules}


def _availability_section(value: object) -> dict[str, Any]:
    state, row = _section(value, {'modules_available'})
    modules = _members(row['modules_available'], _MODULES)
    if state == 'unknown' and modules:
        raise _deny()
    return {'state': state, 'modules_available': modules}


def normalize_technical_prerequisites(result: object) -> dict[str, Any]:
    row = _payload(result, _SECOND)
    if row['prerequisites_contract'] != 'linux.remote_preflight.technical_prerequisites.v1':
        raise _deny()
    return {
        'service_manager': _scalar_section(row['service_manager'], 'systemd', 'boolean'),
        'cgroup': _scalar_section(row['cgroup'], 'mode', 'cgroup'),
        'swap': _scalar_section(row['swap'], 'active_count', 'count'),
        'resolver': _scalar_section(row['resolver'], 'nameserver_count', 'count'),
        'ports': _port_section(row['ports']),
        'kernel': _kernel_section(row['kernel']),
        'module_availability': _availability_section(row['module_availability']),
    }
