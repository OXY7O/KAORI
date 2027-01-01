"""Conservative nft candidate for one prospective IPv4 TCP/UDP packet.

This is not a complete network policy authority. It reads no sockets, executes
no packet, changes no rules, and makes no claim about other enforcement
layers, connection return traffic or external forwarding. Unsupported
reachable transformations and uncertain decisions remain unknown.
"""

import json
import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _member(value, right):
    if type(right) is dict:
        if set(right) == {'set'} and type(right['set']) is list and len(right['set']) <= 256:
            result = [_member(value, item) for item in right['set']]
            return True if True in result else (None if None in result else False)
        if set(right) == {'prefix'} and isinstance(value, IPv4Address):
            prefix = right['prefix']
            if type(prefix) is dict and set(prefix) == {'addr', 'len'}:
                try:
                    return value in IPv4Network((prefix['addr'], prefix['len']), strict=True)
                except (ValueError, TypeError):
                    return None
        return None
    if isinstance(value, IPv4Address):
        try:
            return value == IPv4Address(right)
        except (ValueError, TypeError):
            return None
    if type(right) is type(value):
        return right == value
    return None


def _match(expr, src, dst, protocol, port, priority):
    if type(expr) is not dict or set(expr) != {'op', 'left', 'right'}:
        return None
    left, op, right = expr['left'], expr['op'], expr['right']
    if type(left) is not dict or len(left) != 1 or op not in ('==', '!=', 'in'):
        return None
    kind, spec = next(iter(left.items()))
    if type(spec) is not dict:
        return None
    if kind == 'payload' and set(spec) == {'protocol', 'field'}:
        proto, field = spec['protocol'], spec['field']
        if proto in ('ip6', 'icmpv6', 'icmp') or proto in ('tcp', 'udp') and proto != protocol:
            return False  # this network/transport header is not present
        if proto == 'ip' and field in ('saddr', 'daddr'):
            value = src if field == 'saddr' else dst
        elif proto == protocol and field == 'dport':
            value = port
        else:
            return None
    elif kind == 'meta' and set(spec) == {'key'} and spec['key'] in ('nfproto', 'l4proto'):
        value = 'ipv4' if spec['key'] == 'nfproto' else protocol
    elif kind == 'ct' and spec == {'key': 'state'} and priority > -200:
        # The candidate is explicitly the prospective well-formed NEW
        # conntracked packet, not arbitrary/invalid packets or return traffic.
        # Before the conntrack hook this state is not available. Reachable
        # transformations/notrack are separately refused by the interpreter.
        value = 'new'
    else:
        return None
    result = _member(value, right)
    return not result if op == '!=' and result is not None else result


def classify_ipv4_path(raw, source_address, destination_address, protocol, port, direction):
    """Conditional candidate for an exact well-formed prospective NEW IPv4 flow, not an all-packet decision."""
    try:
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= 2 * 1024 * 1024
            or type(source_address) is not str
            or type(destination_address) is not str
            or source_address == destination_address
            or protocol not in ('tcp', 'udp')
            or type(port) is not int
            or not 1 <= port <= 65535
            or direction not in ('ingress', 'egress')
        ):
            return 'unknown'
        src, dst = IPv4Address(source_address), IPv4Address(destination_address)
        if str(src) != source_address or str(dst) != destination_address:
            return 'unknown'
        data = json.loads(raw)
        if (
            type(data) is not dict
            or set(data) != {'nftables'}
            or type(data['nftables']) is not list
            or len(data['nftables']) > 2048
        ):
            return 'unknown'
        tables = set()
        chains = {}
        rules = {}
        bases = {}
        for row in data['nftables']:
            if type(row) is not dict or len(row) != 1:
                return 'unknown'
            kind, item = next(iter(row.items()))
            if type(item) is not dict:
                return 'unknown'
            if kind == 'metainfo':
                continue
            family = item.get('family')
            if family not in ('ip', 'inet'):
                return 'unknown'  # other families may enforce independently
            if kind == 'table':
                key = (family, item.get('name'))
                # nft table owner/persist are lifetime/ownership metadata, not
                # packet semantics. Dormant or any unknown flag stays unqualified.
                flags = item.get('flags', [])
                if (
                    any(type(v) is not str or not v for v in key)
                    or key in tables
                    or type(flags) is not list
                    or any(type(flag) is not str or flag not in ('owner', 'persist') for flag in flags)
                    or len(set(flags)) != len(flags)
                ):
                    return 'unknown'
                tables.add(key)
            elif kind == 'chain':
                key = (family, item.get('table'), item.get('name'))
                if key[:2] not in tables or key in chains or type(key[2]) is not str:
                    return 'unknown'
                chains[key] = item
                rules[key] = []
                if 'hook' in item:
                    hook = item['hook']
                    priority = item.get('prio')
                    if (
                        hook not in ('prerouting', 'input', 'forward', 'output', 'postrouting')
                        or type(priority) is not int
                        or item.get('policy') not in ('accept', 'drop')
                        or item.get('type') not in ('filter', 'nat')
                        or 'dev' in item
                        or 'devices' in item
                    ):
                        return 'unknown'
                    base = (hook, priority)
                    if base in bases:
                        return 'unknown'  # equal-priority order is unspecified
                    bases[base] = key
            elif kind == 'rule':
                key = (family, item.get('table'), item.get('chain'))
                expr = item.get('expr')
                if key not in rules or type(expr) is not list or not 0 < len(expr) <= 64:
                    return 'unknown'
                rules[key].append(expr)
            else:
                return 'unknown'  # sets/maps/objects not supported by this candidate
        hooks = ('prerouting', 'input') if direction == 'ingress' else ('output', 'postrouting')
        if not any(h == ('input' if direction == 'ingress' else 'output') for h, _ in bases):
            return 'unknown'
        steps = 0

        def tick():
            nonlocal steps
            steps += 1
            if steps > 50000:
                raise ValueError('path policy budget exceeded')

        def rule_conditions(matches, assumptions, base_context):
            """Tri-state symbolic branches; repeated opaque expressions correlate."""
            tick()
            if not matches:
                return [(True, assumptions)]
            expr = matches[0]
            known = _match(expr, src, dst, protocol, port, base_context[1])
            if known is False:
                return [(False, assumptions)]
            if known is True:
                return rule_conditions(matches[1:], assumptions, base_context)
            # Correlate only proven invariant interface-name metadata within
            # this single base hook. Random, mutable/opaque expressions must
            # be re-evaluated independently on every occurrence.
            left = expr.get('left') if type(expr) is dict else None
            stable = (
                type(left) is dict
                and set(left) == {'meta'}
                and left['meta'] in ({'key': 'iifname'}, {'key': 'oifname'})
                and expr.get('op') in ('==', '!=')
                and type(expr.get('right')) is str
                and re.fullmatch(r'[A-Za-z0-9_.:-]{1,15}', expr['right']) is not None
            )
            if not stable:
                return [(False, assumptions), *rule_conditions(matches[1:], assumptions, base_context)]
            k = _canonical((base_context, expr))
            if k in assumptions:
                return (
                    rule_conditions(matches[1:], assumptions, base_context)
                    if assumptions[k]
                    else [(False, assumptions)]
                )
            if len(assumptions) >= 20:
                raise ValueError('opaque interface predicate bound exceeded')
            return [
                (False, dict(assumptions, **{k: False})),
                *rule_conditions(matches[1:], dict(assumptions, **{k: True}), base_context),
            ]

        def walk(key, index, stack, assumptions, base_context):
            tick()
            if len(stack) > 16 or index > len(rules[key]):
                raise ValueError('chain budget exceeded')
            if index == len(rules[key]):
                return [('return', assumptions)]
            expr = rules[key][index]
            matches = []
            verdict = None
            for part in expr:
                if type(part) is not dict or len(part) != 1:
                    return [('unknown', assumptions)]
                op, value = next(iter(part.items()))
                if op == 'match' and verdict is None:
                    matches.append(value)
                elif verdict is None:
                    verdict = (op, value)
                else:
                    verdict = ('unsupported', None)  # compound statement, never assume no-op
            outcomes = []
            for matched, conditions in rule_conditions(matches, assumptions, base_context):
                if not matched:
                    outcomes.extend(walk(key, index + 1, stack, conditions, base_context))
                    continue
                if verdict is None:
                    outcomes.extend(walk(key, index + 1, stack, conditions, base_context))
                    continue
                op, value = verdict
                if op in ('accept', 'drop', 'return') and value is None:
                    outcomes.append((op, conditions))
                elif op == 'reject' and type(value) is dict:
                    outcomes.append(('drop', conditions))
                elif op == 'jump' and type(value) is dict and set(value) == {'target'}:
                    target = (key[0], key[1], value['target'])
                    if target not in chains or 'hook' in chains[target] or target in (*stack, key):
                        outcomes.append(('unknown', conditions))
                    else:
                        for action, read in walk(target, 0, (*stack, key), conditions, base_context):
                            if action == 'return':
                                outcomes.extend(walk(key, index + 1, stack, read, base_context))
                            else:
                                outcomes.append((action, read))
                else:
                    outcomes.append(('unknown', conditions))
            return outcomes

        # Each candidate packet traverses all base hooks in native order.
        # Accept only if every feasible branch survives all subsequent hooks.
        states = [('accept', {})]
        for hook in hooks:
            for _, priority in sorted(k for k in bases if k[0] == hook):
                key = bases[(hook, priority)]
                following = []
                for result, conditions in states:
                    if result != 'accept':
                        following.append((result, conditions))
                        continue
                    for verdict, read in walk(key, 0, (), conditions, (hook, priority)):
                        following.append((chains[key]['policy'] if verdict == 'return' else verdict, read))
                states = following
                if len(states) > 5000:
                    return 'unknown'
        result = {v for v, _ in states}
        return 'allowed' if result == {'accept'} else 'denied' if result == {'drop'} else 'unknown'
    except Exception:
        return 'unknown'


@dataclass(frozen=True, slots=True)
class PeerPacket:
    kind: str
    source_asset: str
    destination_asset: str
    source_address: str
    destination_address: str
    protocol: str
    port: int

    def key(self):
        return self.kind, self.source_asset, self.destination_asset, self.protocol, self.port

    def qualify(self):
        private = tuple(IPv4Network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
        if (
            self.kind not in ('api', 'kubelet', 'vxlan')
            or (self.protocol, self.port)
            != {'api': ('tcp', 6443), 'kubelet': ('tcp', 10250), 'vxlan': ('udp', 4789)}[self.kind]
            or type(self.port) is not int
            or self.source_asset == self.destination_asset
            or any(
                type(v) is not str or re.fullmatch(r'[A-Za-z0-9_-]{1,96}', v) is None
                for v in (self.source_asset, self.destination_asset)
            )
            or self.source_address == self.destination_address
            or any(
                type(v) is not str or str(IPv4Address(v)) != v or not any(IPv4Address(v) in n for n in private)
                for v in (self.source_address, self.destination_address)
            )
        ):
            raise ValueError('unqualified exact peer packet')
        return self


@dataclass(frozen=True, slots=True)
class NativePathCandidate:
    packet: PeerPacket
    candidate: str
    qualified: str | None = None

    def qualify(self, *, source_only=False):
        if (
            type(self.packet) is not PeerPacket
            or self.packet.qualify() != self.packet
            or self.candidate not in ('allowed', 'denied', 'unknown')
            or self.qualified not in (None, 'allowed', 'denied', 'unknown')
            or (source_only and self.qualified is not None)
            or (self.candidate == 'denied' and self.qualified not in (None, 'denied'))
            or (self.qualified == 'allowed' and self.candidate != 'allowed')
        ):
            raise ValueError('unqualified native path candidate')
        return self


def packets_for_asset(inventory, paths, asset):
    if type(inventory) is not dict or len(inventory) != 3 or asset not in inventory or len(paths) != 10:
        raise ValueError('unqualified peer topology')
    packets = tuple(
        PeerPacket(
            p.kind,
            p.source_asset,
            p.destination_asset,
            inventory[p.source_asset]['address'],
            inventory[p.destination_asset]['address'],
            p.protocol,
            p.port,
        ).qualify()
        for p in paths
    )
    if len({packet.key() for packet in packets}) != 10:
        raise ValueError('duplicate peer topology')
    return tuple(sorted((p for p in packets if asset in (p.source_asset, p.destination_asset)), key=lambda p: p.key()))
