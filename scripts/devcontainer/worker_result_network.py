"""One-attempt default-deny network for the protected remote facts launcher.

The outer lifecycle owner must independently qualify its deployment/image and
provider ID. No worker or credential is launched here. The gate starts closed,
and only a committed post-start material plan may open four exact TCP endpoints.
The workload shares the gate's network namespace, never its NET_ADMIN capability.
No host firewall, global Docker network changes, DNS, or IPv6 allow rules.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address, IPv4Network
from typing import Protocol

from scripts.devcontainer.remote_attempt_policy import MAX_READ_ONLY_ATTEMPT_SECONDS

_PRIVATE = tuple(IPv4Network(cidr) for cidr in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
_TABLE = 'kaori_result'
_ENDPOINT_SET = 'allowed_endpoints'
# A closed namespace may be prewarmed; the actual kernel allowlist is independently
# capped at the exact attempt/material deadline and cannot persist for this lifetime.
_GATE_PROCESS_SECONDS = 210
_LABEL = 'kaori.result.egress-nonce'
_ID = re.compile(r'[a-f0-9]{64}')
_PROJECT = re.compile(r'kaori-[a-z0-9][a-z0-9-]{0,94}')
Endpoint = tuple[str, int]
Endpoints = tuple[Endpoint, ...]


class EndpointHost(Protocol):
    @property
    def address(self) -> str: ...

    @property
    def port(self) -> int: ...


def _deny() -> ValueError:
    return ValueError('Protected result network refused')


def _address(value: str) -> str:
    try:
        address = IPv4Address(value)
        if str(address) == value and any(address in network for network in _PRIVATE):
            return value
    except (TypeError, ValueError):
        pass
    raise _deny()


def _validate(endpoints: Endpoints, *, closed: bool = False) -> None:
    if type(endpoints) is not tuple:
        raise _deny()
    if closed and not endpoints:
        return
    if (
        len(endpoints) != 4
        or endpoints[0][1] != 8200
        or len({_address(address) for address, _ in endpoints}) != 4
        or any(type(port) is not int or not 1 <= port <= 65535 for _, port in endpoints)
    ):
        raise _deny()


def exact_endpoints(provider_address: str, hosts: Sequence[EndpointHost]) -> Endpoints:
    endpoints = ((_address(provider_address), 8200), *((host.address, host.port) for host in hosts))
    _validate(endpoints)
    return endpoints


def _timed_parameters(endpoints: Endpoints, cutoff: datetime | None, timeout_seconds: int | None) -> str | None:
    _validate(endpoints, closed=True)
    if not endpoints:
        if cutoff is not None or timeout_seconds is not None:
            raise _deny()
        return None
    if (
        type(cutoff) is not datetime
        or cutoff.utcoffset() != timedelta(0)
        or cutoff.microsecond != 0
        or type(timeout_seconds) is not int
        or not 0 < timeout_seconds <= MAX_READ_ONLY_ATTEMPT_SECONDS
    ):
        raise _deny()
    return cutoff.strftime('%Y-%m-%d %H:%M:%S')


def ruleset(endpoints: Endpoints, *, cutoff: datetime | None = None, timeout_seconds: int | None = None) -> str:
    timestamp = _timed_parameters(endpoints, cutoff, timeout_seconds)
    rules = [f'table inet {_TABLE} {{']
    if timestamp is not None:
        # Absolute kernel time blocks delayed activation; element TTL also
        # expires the allowlist if wall clock moves backward. No userspace
        # process (including the controller) has to stay alive to close it.
        elements = ', '.join(f'{address} . {port} timeout {timeout_seconds}s' for address, port in endpoints)
        rules.append(
            f' set {_ENDPOINT_SET} {{ type ipv4_addr . inet_service; flags timeout; elements = {{ {elements} }}; }}'
        )
    for chain, field, port_field, state in (
        ('output', 'daddr', 'dport', '{ new, established }'),
        ('input', 'saddr', 'sport', 'established'),
    ):
        rules.append(f' chain {chain} {{ type filter hook {chain} priority -150; policy drop;')
        if timestamp is not None:
            rules.append(
                f' meta time < "{timestamp}" ip {field} . tcp {port_field} @{_ENDPOINT_SET} ct state {state} accept'
            )
        rules.append(' }')
    rules.append('}')
    return '\n'.join(rules) + '\n'


def expected_readback(
    endpoints: Endpoints, *, cutoff: datetime | None = None, timeout_seconds: int | None = None
) -> dict:
    timestamp = _timed_parameters(endpoints, cutoff, timeout_seconds)
    scope = {'family': 'inet', 'table': _TABLE}
    rows = [{'table': {'family': 'inet', 'name': _TABLE}}]
    for chain in ('output', 'input'):
        rows.append(
            {'chain': {**scope, 'name': chain, 'type': 'filter', 'hook': chain, 'prio': -150, 'policy': 'drop'}}
        )
    if timestamp is not None:
        rows.append(
            {
                'set': {
                    **scope,
                    'name': _ENDPOINT_SET,
                    'type': ['ipv4_addr', 'inet_service'],
                    'flags': ['timeout'],
                    'elem': [
                        {
                            'elem': {
                                'val': {'concat': [address, port]},
                                'timeout': timeout_seconds,
                                'expires': timeout_seconds,
                            }
                        }
                        for address, port in endpoints
                    ],
                }
            }
        )
        for chain, field, port_field, state_op, state in (
            ('output', 'daddr', 'dport', '==', {'set': ['established', 'new']}),
            ('input', 'saddr', 'sport', 'in', 'established'),
        ):
            rows.append(
                {
                    'rule': {
                        **scope,
                        'chain': chain,
                        'expr': [
                            {'match': {'op': '<', 'left': {'meta': {'key': 'time'}}, 'right': timestamp}},
                            {
                                'match': {
                                    'op': '==',
                                    'left': {
                                        'concat': [
                                            {'payload': {'protocol': 'ip', 'field': field}},
                                            {'payload': {'protocol': 'tcp', 'field': port_field}},
                                        ]
                                    },
                                    'right': '@' + _ENDPOINT_SET,
                                }
                            },
                            {'match': {'op': state_op, 'left': {'ct': {'key': 'state'}}, 'right': state}},
                            {'accept': None},
                        ],
                    }
                }
            )
    return {'nftables': rows}


def matches_readback(
    data: dict, endpoints: Endpoints, *, cutoff: datetime | None = None, timeout_seconds: int | None = None
) -> bool:
    try:
        _timed_parameters(endpoints, cutoff, timeout_seconds)
        if type(data) is not dict or set(data) != {'nftables'} or type(data['nftables']) is not list:
            return False
        observed = []
        for row in data['nftables']:
            if type(row) is not dict or len(row) != 1:
                return False
            key, value = next(iter(row.items()))
            if key == 'metainfo':
                continue
            if key not in ('table', 'chain', 'rule', 'set') or type(value) is not dict:
                return False
            value = {k: v for k, v in value.items() if k != 'handle'}
            if key == 'set':
                if not endpoints or type(value.get('elem')) is not list or len(value['elem']) != len(endpoints):
                    return False
                normalized = []
                for row in value['elem']:
                    if type(row) is not dict or set(row) != {'elem'} or type(row['elem']) is not dict:
                        return False
                    elem = row['elem']
                    if (
                        set(elem) != {'val', 'timeout', 'expires'}
                        or type(elem['timeout']) is not int
                        or elem['timeout'] != timeout_seconds
                        or type(elem['expires']) is not int
                        or not 0 < elem['expires'] <= timeout_seconds
                    ):
                        return False
                    normalized.append({'elem': {**elem, 'expires': timeout_seconds}})
                value['elem'] = sorted(normalized, key=lambda row: tuple(row['elem']['val']['concat']))
            observed.append({key: value})
        expected = expected_readback(endpoints, cutoff=cutoff, timeout_seconds=timeout_seconds)['nftables']
        for row in expected:
            if 'set' in row:
                row['set']['elem'].sort(key=lambda item: tuple(item['elem']['val']['concat']))
        return (
            [row for row in observed if 'rule' not in row] == [row for row in expected if 'rule' not in row]
            and all(
                [row for row in observed if row.get('rule', {}).get('chain') == chain]
                == [row for row in expected if row.get('rule', {}).get('chain') == chain]
                for chain in ('input', 'output')
            )
            and len(observed) == len(expected)
        )
    except Exception:
        return False


def _docker(*args: str, stdin: str | None = None) -> str:
    # Never surface native error output, which can include deployment identifiers.
    try:
        return subprocess.run(
            ['docker', *args], input=stdin, check=True, text=True, capture_output=True, timeout=15
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise _deny() from None


def _inspect(identifier: str, kind: str = 'container') -> dict:
    if not _ID.fullmatch(identifier):
        raise _deny()
    row = json.loads(_docker(kind, 'inspect', identifier))
    if type(row) is not list or len(row) != 1 or row[0]['Id'] != identifier:
        raise _deny()
    return row[0]


@dataclass(frozen=True, slots=True)
class GateBinding:
    project: str
    network_id: str
    provider_id: str
    provider_address: str
    image: str
    launch_nonce: str

    def validate(self) -> None:
        if (
            not _PROJECT.fullmatch(self.project)
            or not _ID.fullmatch(self.network_id)
            or not _ID.fullmatch(self.provider_id)
            or not re.fullmatch(r'sha256:[a-f0-9]{64}', self.image)
            or not _ID.fullmatch(self.launch_nonce)
            or _address(self.provider_address) != self.provider_address
        ):
            raise _deny()

    def verify_provider(self) -> None:
        self.validate()
        self.verify_provider_rows(_inspect(self.network_id, 'network'), _inspect(self.provider_id))

    def verify_provider_rows(self, network: dict, provider: dict) -> None:
        self.validate()
        if network.get('Id') != self.network_id or provider.get('Id') != self.provider_id:
            raise _deny()
        labels = provider['Config']['Labels']
        attached = provider['NetworkSettings']['Networks'][self.project + '_default']
        if (
            network['Name'] != self.project + '_default'
            or network['Driver'] != 'bridge'
            or network['Scope'] != 'local'
            or network['Labels']['com.docker.compose.project'] != self.project
            or labels['com.docker.compose.project'] != self.project
            or labels['com.docker.compose.service'] != 'secret-store'
            or not provider['State']['Running']
            or attached['NetworkID'] != self.network_id
            or attached['IPAddress'] != self.provider_address
        ):
            raise _deny()


def matches_gate_container(binding: GateBinding, row: dict, identifier: str) -> bool:
    """Pure independent replay of exact gate attachment and capabilities."""
    try:
        b = binding
        b.validate()
        host, config = row['HostConfig'], row['Config']
        networks = row['NetworkSettings']['Networks']
        return (
            row['Id'] == identifier
            and _ID.fullmatch(identifier) is not None
            and row['State']['Running'] is True
            and row['Image'] == b.image
            and config['Labels'].get(_LABEL) == b.launch_nonce
            and config['User'] == '0:0'
            and config['Entrypoint'] == ['/bin/sh']
            and config['Cmd'] == ['-c', f'exec sleep {_GATE_PROCESS_SECONDS}']
            and [item for item in config['Env'] if item.startswith('TZ=')] == ['TZ=UTC']
            and host['Privileged'] is False
            and host['ReadonlyRootfs'] is True
            and host['CapDrop'] == ['ALL']
            and host['CapAdd'] == ['CAP_NET_ADMIN']
            and host['SecurityOpt'] == ['no-new-privileges:true']
            and host['PidMode'] != 'host'
            and host['NetworkMode'] in (b.network_id, b.project + '_default')
            and not row['Mounts']
            and len(networks) == 1
            and next(iter(networks.values()))['NetworkID'] == b.network_id
        )
    except Exception:
        return False


class ResultNetworkGate:
    """Host-only lifecycle; the caller owns exact worker launch and removal."""

    def __init__(self, binding: GateBinding):
        binding.verify_provider()
        self.binding = binding
        self.identifier: str | None = None
        self._active = False
        self._cutoff: datetime | None = None
        self._timeout_seconds: int | None = None

    def __enter__(self) -> ResultNetworkGate:
        b = self.binding
        identifier = _docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--network',
            b.network_id,
            '--label',
            _LABEL + '=' + b.launch_nonce,
            '--add-host',
            'secret-store:' + b.provider_address,
            '--cap-drop',
            'ALL',
            '--cap-add',
            'NET_ADMIN',
            '--read-only',
            '--user',
            '0:0',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--restart',
            'no',
            '--no-healthcheck',
            '-e',
            'TZ=UTC',
            '--entrypoint',
            '/bin/sh',
            b.image,
            '-c',
            f'exec sleep {_GATE_PROCESS_SECONDS}',
        )
        if not _ID.fullmatch(identifier):
            raise _deny()
        self.identifier = identifier
        try:
            self._verify_container()
            _docker('exec', '-i', identifier, 'nft', '-f', '-', stdin=ruleset(()))
            self._verify_rules(())
            return self
        except Exception:
            self.close()
            raise

    def _verify_container(self) -> str:
        identifier = self.identifier
        if identifier is None:
            raise _deny()
        b = self.binding
        b.verify_provider()
        row = _inspect(identifier)
        if not matches_gate_container(b, row, identifier):
            raise _deny()
        return identifier

    def _verify_active_container(self) -> str:
        # Both independent identity reads are fresh, bounded, and finish
        # before the kernel inspection. Batch only the exact two immutable
        # container IDs; no listing, name lookup, or cached authority.
        from concurrent.futures import ThreadPoolExecutor

        identifier = self.identifier
        b = self.binding
        b.validate()
        ids = (b.provider_id, identifier)
        if (
            not self._active
            or self._cutoff is None
            or datetime.now(UTC) >= self._cutoff
            or any(type(value) is not str or _ID.fullmatch(value) is None for value in ids)
            or len(set(ids)) != 2
        ):
            raise _deny()

        with ThreadPoolExecutor(max_workers=2) as pool:
            network_read = pool.submit(_inspect, b.network_id, 'network')
            containers_read = pool.submit(_docker, 'container', 'inspect', *ids)
            network = network_read.result()
            rows = json.loads(containers_read.result())
        if type(rows) is not list or len(rows) != len(ids):
            raise _deny()
        indexed = {row['Id']: row for row in rows}
        if set(indexed) != set(ids):
            raise _deny()
        b.verify_provider_rows(network, indexed[b.provider_id])
        if (
            not matches_gate_container(b, indexed[identifier], identifier)
            or not self._active
            or self.identifier != identifier
            or datetime.now(UTC) >= self._cutoff
        ):
            raise _deny()
        return identifier

    def _verify_rules(self, endpoints: Endpoints) -> None:
        identifier = self._verify_active_container() if endpoints and self._active else self._verify_container()
        readback = json.loads(_docker('exec', identifier, 'nft', '-j', 'list', 'table', 'inet', _TABLE))
        if not matches_readback(
            readback,
            endpoints,
            cutoff=self._cutoff if endpoints else None,
            timeout_seconds=self._timeout_seconds if endpoints else None,
        ):
            raise _deny()

    def closed_namespace(self) -> str:
        if self._active:
            raise _deny()
        self._verify_rules(())
        return 'container:' + self._verify_container()

    def capture_closed(self) -> tuple[dict, dict]:
        """Capture actual kernel readback for separate observer role replay."""
        identifier = self.closed_namespace().removeprefix('container:')
        row = _inspect(identifier)
        rules = json.loads(_docker('exec', identifier, 'nft', '-j', 'list', 'table', 'inet', _TABLE))
        if (
            not matches_gate_container(self.binding, row, identifier)
            or not matches_readback(rules, ())
            or self.closed_namespace() != 'container:' + identifier
        ):
            raise _deny()
        return row, rules

    def capture_closed_pair(self, worker_id):
        """Two complete closed kernel/provider/gate/worker snapshots.

        Batch native container inspection in each round. First inspect the
        identities then read the kernel; second read the kernel then inspect
        identities. Both rounds validate the same immutable namespace, and
        the caller independently qualifies the two worker rows. No mutation.
        """
        identifier = self.identifier
        b = self.binding
        b.validate()
        ids = (b.provider_id, identifier, worker_id)
        if self._active or any(type(i) is not str or _ID.fullmatch(i) is None for i in ids) or len(set(ids)) != 3:
            raise _deny()

        def snapshot(*, kernel_first):
            if self._active or self.identifier != identifier:
                raise _deny()

            def kernel():
                value = json.loads(_docker('exec', identifier, 'nft', '-j', 'list', 'table', 'inet', _TABLE))
                if not matches_readback(value, ()):
                    raise _deny()
                return value

            rules = kernel() if kernel_first else None
            network = _inspect(b.network_id, 'network')
            rows = json.loads(_docker('container', 'inspect', *ids))
            if type(rows) is not list or len(rows) != len(ids):
                raise _deny()
            indexed = {row['Id']: row for row in rows}
            if set(indexed) != set(ids):
                raise _deny()
            b.verify_provider_rows(network, indexed[b.provider_id])
            if not matches_gate_container(b, indexed[identifier], identifier):
                raise _deny()
            if not kernel_first:
                rules = kernel()
            if self._active or self.identifier != identifier:
                raise _deny()
            return indexed[identifier], rules, indexed[worker_id]

        return snapshot(kernel_first=False), snapshot(kernel_first=True)

    def activate(self, hosts: Sequence[EndpointHost], *, deadline: datetime) -> Endpoints:
        """Only after committed material-use readback; one exact deadline, no retry."""
        identifier = self._verify_container()
        if self._active:
            raise _deny()
        self._verify_rules(())
        endpoints = exact_endpoints(self.binding.provider_address, hosts)
        current = datetime.now(UTC)
        if (
            type(deadline) is not datetime
            or deadline.utcoffset() != timedelta(0)
            or not current < deadline <= current + timedelta(seconds=MAX_READ_ONLY_ATTEMPT_SECONDS)
        ):
            raise _deny()
        self._cutoff = deadline.replace(microsecond=0)
        self._timeout_seconds = int((self._cutoff - current).total_seconds())
        allowed = ruleset(endpoints, cutoff=self._cutoff, timeout_seconds=self._timeout_seconds)
        self._active = True
        _docker('exec', '-i', identifier, 'nft', '-f', '-', stdin=f'delete table inet {_TABLE}\n' + allowed)
        self._verify_rules(endpoints)
        if datetime.now(UTC) >= self._cutoff:
            raise _deny()
        return endpoints

    def verify_active(self, hosts: Sequence[EndpointHost]) -> bool:
        try:
            if not self._active or self._cutoff is None or datetime.now(UTC) >= self._cutoff:
                return False
            self._verify_rules(exact_endpoints(self.binding.provider_address, hosts))
            return datetime.now(UTC) < self._cutoff
        except Exception:
            return False

    def close(self) -> None:
        identifier = self.identifier
        if identifier is not None:
            row = _inspect(identifier)
            if row['Config']['Labels'].get(_LABEL) != self.binding.launch_nonce:
                raise _deny()
            # Remove only the exact gate we created. Worker owner must remove its
            # consumer first; Docker refuses removing a shared namespace in use.
            if _docker('rm', '-f', identifier) != identifier:
                raise _deny()
            self.identifier = None

    def __exit__(self, *_args: object) -> None:
        self.close()
