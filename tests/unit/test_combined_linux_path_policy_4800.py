import json

from scripts.devcontainer import combined_linux_path_policy as policy


def match(left, right, op='=='):
    return {'match': {'left': left, 'right': right, 'op': op}}


def rule(chain, *expr):
    return {'rule': {'family': 'inet', 'table': 'firewalld', 'chain': chain, 'expr': list(expr)}}


def base(chain, hook, priority=10, kind='filter', default='accept'):
    return {
        'chain': {
            'family': 'inet',
            'table': 'firewalld',
            'name': chain,
            'hook': hook,
            'prio': priority,
            'type': kind,
            'policy': default,
        }
    }


def sub(chain):
    return {'chain': {'family': 'inet', 'table': 'firewalld', 'name': chain}}


def firewall(extra=()):
    interface = match({'meta': {'key': 'iifname'}}, 'lab-interface')
    return [
        {'table': {'family': 'inet', 'name': 'firewalld'}},
        base('preroute', 'prerouting', -90, 'nat'),
        base('input', 'input'),
        base('output', 'output'),
        base('postroute', 'postrouting', 110, 'nat'),
        sub('zones'),
        sub('allow'),
        rule('input', {'jump': {'target': 'zones'}}),
        rule('input', {'reject': {'type': 'icmpx', 'expr': 'admin-prohibited'}}),
        rule('zones', interface, {'jump': {'target': 'allow'}}),
        rule('zones', interface, {'reject': {'type': 'icmpx', 'expr': 'admin-prohibited'}}),
        rule('zones', {'jump': {'target': 'allow'}}),
        rule('zones', {'reject': {'type': 'icmpx', 'expr': 'admin-prohibited'}}),
        rule(
            'allow',
            match({'payload': {'protocol': 'ip', 'field': 'saddr'}}, '10.22.33.11'),
            match({'payload': {'protocol': 'tcp', 'field': 'dport'}}, 6443),
            {'accept': None},
        ),
        *extra,
    ]


def verdict(rows, source='10.22.33.11', proto='tcp', port=6443, direction='ingress'):
    return policy.classify_ipv4_path(
        json.dumps({'nftables': rows}).encode(), source, '10.22.33.10', proto, port, direction
    )


def test_exact_rule_not_global_allow_and_repeated_opaque_interface_correlated():
    assert verdict(firewall()) == 'allowed'
    assert verdict(firewall(), source='10.22.33.12') == 'denied'
    assert verdict(firewall(), proto='udp', port=4789) == 'denied'
    assert verdict(firewall(), direction='egress') == 'allowed'


def test_later_hook_drop_and_nat_transform_cannot_be_bypassed():
    assert verdict(firewall([base('later', 'input', 20, default='drop')])) == 'denied'
    assert verdict(firewall([rule('preroute', {'dnat': {'addr': '10.22.33.99'}})])) == 'unknown'
    assert verdict(firewall([rule('output', {'masquerade': None})]), direction='egress') == 'unknown'


def test_unknown_predicate_branch_and_unsupported_table_fail_closed():
    rows = firewall()
    rows.insert(
        next(i for i, r in enumerate(rows) if 'rule' in r),
        rule('input', match({'meta': {'key': 'mark'}}, 42), {'drop': None}),
    )
    assert verdict(rows) == 'unknown'
    assert verdict(firewall([{'table': {'family': 'bridge', 'name': 'unobserved'}}])) == 'unknown'
    assert (
        verdict(firewall([base('other', 'input', 10, default='drop')])) == 'unknown'
    )  # same-priority order not admitted
    assert verdict(firewall([rule('preroute', {'jump': {'target': 'missing'}})])) == 'unknown'


def test_opaque_random_matches_never_correlate_and_preconntrack_state_unknown():
    draw = match({'numgen': {'mode': 'random', 'mod': 2}}, 0)
    rows = [
        {'table': {'family': 'inet', 'name': 'firewalld'}},
        base('input', 'input'),
        rule('input', draw, {'accept': None}),
        rule('input', draw, {'drop': None}),
    ]
    assert verdict(rows) == 'unknown'
    early = [
        {'table': {'family': 'inet', 'name': 'firewalld'}},
        base('early', 'prerouting', -300),
        base('input', 'input'),
        rule('early', match({'ct': {'key': 'state'}}, 'new'), {'accept': None}),
        rule('early', {'drop': None}),
    ]
    assert verdict(early) == 'unknown'


def test_firewalld_table_lifetime_flags_do_not_change_packet_semantics():
    for flags in ([], ['owner'], ['owner', 'persist'], ['persist']):
        rows = firewall()
        rows[0]['table']['flags'] = flags
        assert verdict(rows) == 'allowed'
        assert verdict(rows, source='10.22.33.12') == 'denied'
    for flags in (['dormant'], ['owner', 'persist', 'dormant'], ['unknown'], ['owner', 'owner'], 'owner', [None], None):
        rows = firewall()
        rows[0]['table']['flags'] = flags
        assert verdict(rows) == 'unknown'
