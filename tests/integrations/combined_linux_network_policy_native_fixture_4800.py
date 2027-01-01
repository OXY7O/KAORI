"""Actual kernel policy in an isolated, disposable 3-endpoint L2 topology.

Run only inside a new private network AND mount namespace on a disposable
Linux UAT guest. Fixture-only machine IDs and authority key; no X300,
production hosts, worker access or Kubernetes execution. Every link/table
exists only in this process's isolated namespaces and disappears on exit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import combined_linux_native_sources as native
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority, verify_network_policy
from scripts.devcontainer.combined_linux_network_owner_review import (
    EndpointCompleteness,
    ForwardingEvidence,
    prepare_network_policy_review,
    sign_network_policy_review,
)
from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, PeerPacket, packets_for_asset
from scripts.devcontainer.combined_linux_read_transport import _canonical as canonical_statement


def need(value, stage):
    if not value:
        raise ValueError('Disposable network fixture refused: ' + stage)


def run(*args, data=None):
    result = subprocess.run(list(args), input=data, capture_output=True, check=False, timeout=10)
    if result.returncode:
        diagnostic = result.stderr.decode('utf-8', 'replace') + result.stdout.decode('utf-8', 'replace')
        categories = [
            v
            for v in (
                'ModuleNotFoundError',
                'No module named',
                'Error while finding module specification',
                'Permission denied',
                'SourceRefused',
                'AssertionError',
                'FileNotFoundError',
                'failed to execute',
                'Operation not permitted',
            )
            if v in diagnostic
        ]
        print('DISPOSABLE_NETWORK_ERROR_CATEGORIES=' + ','.join(categories), flush=True)
        stages = re.findall(r'Disposable network fixture refused: ([a-z-]+)', diagnostic)
        frames = re.findall(r'File "[^"]*/(combined_linux_[a-z_]+\.py)", line ([0-9]+), in ([A-Za-z_]+)', diagnostic)
        print(
            'DISPOSABLE_NETWORK_REFUSED='
            + Path(args[0]).name
            + '; stages='
            + ','.join(stages)
            + '; frames='
            + str(frames[-3:]),
            flush=True,
        )
    need(result.returncode == 0, 'native-read-or-isolated-fixture-command')
    return result.stdout


def decode(raw):
    return json.loads(raw) if raw.strip() else []


def netns(pid='self'):
    return os.readlink('/proc/' + str(pid) + '/ns/net')


def mntns(pid='self'):
    return os.readlink('/proc/' + str(pid) + '/ns/mnt')


def complete_fixture_enforcement(interfaces):
    """Fail closed unless this exact isolated fixture has no extra network hooks."""
    legacy = run('/usr/sbin/iptables-legacy-save')
    xfrm = run('/usr/sbin/ip', 'xfrm', 'policy')
    bpf = decode(run('/usr/sbin/bpftool', '-j', 'net'))
    need(not legacy.strip() and not xfrm.strip(), 'legacy-or-ipsec-policy')
    need(
        type(bpf) is list and all(type(row) is dict and not any(row.values()) for row in bpf),
        'native-network-bpf',
    )
    # Only this process's cgroup ancestors can attach an effective cgroup
    # network program. Other Docker/service cgroups are unrelated.
    current = Path('/sys/fs/cgroup' + Path('/proc/self/cgroup').read_text().split(':', 2)[-1].strip())
    cgroups = decode(run('/usr/sbin/bpftool', '-j', 'cgroup', 'tree', '/sys/fs/cgroup'))
    relevant = [row for row in cgroups if Path(row['cgroup']) in (current, *current.parents)]
    need(
        all(p['attach_type'] == 'cgroup_device' for row in relevant for p in row['programs']),
        'effective-cgroup-network-policy',
    )
    profile = Path('/proc/self/attr/current').read_text().strip()
    need(profile == 'unconfined' and not Path('/sys/fs/selinux/enforce').exists(), 'additional-security-policy')
    qdiscs = decode(run('/usr/sbin/tc', '-j', 'qdisc', 'show'))
    need(all(row.get('kind') == 'noqueue' and row.get('dev') in interfaces for row in qdiscs), 'qdisc-policy')
    filters = {}
    for interface in interfaces:
        for direction in ('root', 'ingress', 'egress'):
            value = decode(run('/usr/sbin/tc', '-j', 'filter', 'show', 'dev', interface, direction))
            need(value == [], 'tc-filter')
            filters[interface + ':' + direction] = value
    rules = decode(run('/usr/sbin/ip', '-j', 'rule', 'show'))
    need(
        [(r.get('priority'), r.get('src'), r.get('table')) for r in rules]
        == [(0, 'all', 'local'), (32766, 'all', 'main'), (32767, 'all', 'default')],
        'policy-routing',
    )
    native_state = dict(
        namespace=netns(),
        interfaces=interfaces,
        legacy=sha256(legacy).hexdigest(),
        xfrm=sha256(xfrm).hexdigest(),
        bpf=bpf,
        cgroup=relevant,
        profile=profile,
        filters=filters,
        rules=rules,
        qdiscs=qdiscs,
    )
    return sha256(canonical_statement(native_state)).hexdigest()


def endpoint(asset, packets):
    interfaces = sorted(row['ifname'] for row in decode(run('/usr/sbin/ip', '-j', 'link', 'show')))
    need(interfaces == ['eth0', 'lo'], 'endpoint-links')
    binding = native.LocalSourceBinding(
        'network_path_policy',
        asset,
        native._machine_fingerprint(),
        native._implementation_fingerprint(),
        network_namespace_ref=native._network_namespace_fingerprint(),
    )
    first = native.observe_endpoint_policy(binding, packets)
    complete = complete_fixture_enforcement(interfaces)
    second = native.observe_endpoint_policy(binding, packets)
    need(
        first == second
        and first.ingress == first.egress == 'unknown'
        and first.candidate_ingress == first.candidate_egress == 'unknown'
        and tuple(c.packet for c in first.path_candidates) == packets
        and all(c.candidate == 'allowed' and c.qualified is None for c in first.path_candidates),
        'supported-nft-candidate-only',
    )
    print(
        json.dumps(
            dict(observation=asdict(first), completeness_evidence_ref=complete), sort_keys=True, separators=(',', ':')
        )
    )


def ns(pid, *args, data=None):
    return run('/usr/bin/nsenter', '-t', str(pid), '-n', '-m', '--', *args, data=data)


def main(outer_net, outer_mnt):
    need(os.geteuid() == 0 and netns() != outer_net and mntns() != outer_mnt, 'private-namespace')
    need([r['ifname'] for r in decode(run('/usr/sbin/ip', '-j', 'link', 'show'))] == ['lo'], 'fresh-private-network')
    parent = netns()
    children = []
    with tempfile.TemporaryDirectory(prefix='kaori-isolated-net-fixture-') as tmp:
        try:
            run('/usr/sbin/ip', 'link', 'add', 'kfixture', 'type', 'bridge')
            run('/usr/sbin/ip', 'link', 'set', 'kfixture', 'up')
            run('/usr/sbin/ip', 'link', 'set', 'lo', 'up')
            assets = [str(uuid4()) for _ in range(3)]
            inventory = {
                asset: dict(address=f'10.88.170.{i + 2}', role='control_plane' if i == 0 else 'worker', ssh_port=22)
                for i, asset in enumerate(assets)
            }
            cp, *workers = assets
            paths = [
                SimpleNamespace(kind='api', source_asset=w, destination_asset=cp, protocol='tcp', port=6443)
                for w in workers
            ]
            paths += [
                SimpleNamespace(kind='kubelet', source_asset=cp, destination_asset=w, protocol='tcp', port=10250)
                for w in workers
            ]
            paths += [
                SimpleNamespace(kind='vxlan', source_asset=a, destination_asset=b, protocol='udp', port=4789)
                for a in assets
                for b in assets
                if a != b
            ]
            observed = {}
            complete = {}
            for i, asset in enumerate(assets):
                machine = Path(tmp) / f'machine-{i}'
                machine.write_text(uuid4().hex + chr(10))
                machine.chmod(0o644)
                child = subprocess.Popen(
                    [
                        '/usr/bin/unshare',
                        '--net',
                        '--mount',
                        '--propagation',
                        'private',
                        '--',
                        'sh',
                        '-ec',
                        'mount --bind "$1" /etc/machine-id; exec sleep 300',
                        'sh',
                        str(machine),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                children.append(child)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    need(child.poll() is None, 'endpoint-start')
                    if netns(child.pid) != parent and mntns(child.pid) != mntns():
                        actual = ns(child.pid, 'cat', '/etc/machine-id').decode().strip()
                        if actual == machine.read_text().strip():
                            break
                    time.sleep(0.05)
                else:
                    need(False, 'endpoint-private-namespace')
                # No real host interface exists or is moved: both ends are
                # freshly created here in the verified isolated parent.
                need(netns() == parent and netns(child.pid) != outer_net, 'fixture-netns-before-link')
                switch, peer = f'ks{i}', f'ke{i}'
                run('/usr/sbin/ip', 'link', 'add', switch, 'type', 'veth', 'peer', 'name', peer)
                run('/usr/sbin/ip', 'link', 'set', peer, 'netns', str(child.pid))
                run('/usr/sbin/ip', 'link', 'set', switch, 'master', 'kfixture')
                run('/usr/sbin/ip', 'link', 'set', switch, 'up')
                ns(child.pid, '/usr/sbin/ip', 'link', 'set', peer, 'name', 'eth0')
                ns(child.pid, '/usr/sbin/ip', 'addr', 'add', f'10.88.170.{i + 2}/24', 'dev', 'eth0')
                ns(child.pid, '/usr/sbin/ip', 'link', 'set', 'eth0', 'up')
                ns(child.pid, '/usr/sbin/ip', 'link', 'set', 'lo', 'up')
                packets = packets_for_asset(inventory, paths, asset)
                statements = [
                    'add table inet kaori_fixture',
                    'add chain inet kaori_fixture input { type filter hook input priority 0; policy drop; }',
                    'add chain inet kaori_fixture output { type filter hook output priority 0; policy accept; }',
                    'add chain inet kaori_fixture exact_peers',
                    'add rule inet kaori_fixture input jump exact_peers',
                ]
                for packet in packets:
                    if packet.destination_asset == asset:
                        statements.append(
                            f'add rule inet kaori_fixture exact_peers ip saddr {packet.source_address} {packet.protocol} dport {packet.port} accept'
                        )
                ns(child.pid, '/usr/sbin/nft', '-f', '-', data=('\n'.join(statements) + '\n').encode())
                raw = ns(
                    child.pid,
                    '/usr/bin/env',
                    'PYTHONPATH=' + str(Path(__file__).resolve().parents[2]),
                    sys.executable,
                    '-B',
                    '-m',
                    'tests.integrations.combined_linux_network_policy_native_fixture_4800',
                    '--endpoint',
                    asset,
                    '--packets',
                    json.dumps([asdict(packet) for packet in packets], separators=(',', ':')),
                )
                row = json.loads(raw)
                b = native.LocalSourceBinding(**row['observation']['binding'])
                data = dict(
                    row['observation'],
                    binding=b,
                    path_candidates=tuple(
                        NativePathCandidate(PeerPacket(**c['packet']), c['candidate'], c['qualified'])
                        for c in row['observation']['path_candidates']
                    ),
                )
                observed[asset] = native.EndpointPolicyObservation(**data)
                complete[asset] = row['completeness_evidence_ref']
                print(
                    'DISPOSABLE_NETWORK_ENDPOINT_CANDIDATE=' + str(i + 1) + '; PASS; no independent allow yet',
                    flush=True,
                )
            need(
                len({o.binding.machine_fingerprint for o in observed.values()}) == 3,
                'distinct-fixture-native-identities',
            )
            need(netns() == parent, 'external-namespace')
            run(
                '/usr/sbin/nft',
                '-f',
                '-',
                data=b'add table bridge kaori_fixture\nadd chain bridge kaori_fixture forward { type filter hook forward priority 0; policy accept; }\n',
            )
            topology = decode(run('/usr/sbin/bridge', '-j', 'link', 'show'))
            need(
                sorted(r['ifname'] for r in topology) == ['ks0', 'ks1', 'ks2']
                and all(r.get('master') == 'kfixture' and r.get('state') == 'forwarding' for r in topology),
                'exact-bridge-cohort',
            )
            interfaces = sorted(r['ifname'] for r in decode(run('/usr/sbin/ip', '-j', 'link', 'show')))
            need(interfaces == ['kfixture', 'ks0', 'ks1', 'ks2', 'lo'], 'external-isolated-interfaces')
            rules = decode(run('/usr/sbin/nft', '-j', 'list', 'ruleset'))
            records = [row for row in rules['nftables'] if 'metainfo' not in row]
            need(
                len(records) == 2
                and records[0]
                == {'table': {'family': 'bridge', 'name': 'kaori_fixture', 'handle': records[0]['table']['handle']}}
                and records[1]['chain']['family'] == 'bridge'
                and records[1]['chain']['table'] == 'kaori_fixture'
                and records[1]['chain']['hook'] == 'forward'
                and records[1]['chain']['type'] == 'filter'
                and records[1]['chain']['prio'] == 0
                and records[1]['chain']['policy'] == 'accept',
                'external-exact-native-forwarding-policy',
            )
            forwarding = sha256(
                canonical_statement(
                    dict(topology=topology, rules=rules, complete=complete_fixture_enforcement(interfaces))
                )
            ).hexdigest()
            # The fixture authority owns every element of this fresh private
            # bridge and endpoint enforcement, authenticated by a distinct
            # ephemeral key. These are not live hypervisor/VM authorities.
            owner = Ed25519PrivateKey.generate()
            authority = NetworkPolicyAuthority(
                owner.public_key().public_bytes_raw(), sha256(parent.encode()).hexdigest(), forwarding
            )
            now = datetime.now(UTC)
            scope = sha256(canonical_statement(dict(namespace=parent, assets=assets))).hexdigest()

            # These readers belong to the fixture's independently owned,
            # isolated enforcement namespace. The production adapter must own
            # the corresponding real enforcement layers and not use this fixture.
            def read_complete(asset):
                observation = observed[asset]
                return EndpointCompleteness(
                    authority,
                    asset,
                    sha256(canonical_statement(asdict(observation))).hexdigest(),
                    complete[asset],
                    tuple((c.packet, 'allowed') for c in observation.path_candidates),
                )

            def read_forwarding(packet):
                # Re-read the native isolated switch policy on each call.
                current_topology = decode(run('/usr/sbin/bridge', '-j', 'link', 'show'))
                current_rules = decode(run('/usr/sbin/nft', '-j', 'list', 'ruleset'))
                need(current_topology == topology and current_rules == rules, 'forwarding-current')
                return ForwardingEvidence(authority, packet, 'allowed', forwarding)

            end = now + timedelta(seconds=90)
            ports = dict(
                scope=scope,
                authority=authority,
                inventory=inventory,
                paths=tuple(paths),
                read_scope=lambda: scope,
                read_authority=lambda: authority,
                read_inventory=lambda: inventory,
                read_paths=lambda: tuple(paths),
                read_endpoint=observed.__getitem__,
                read_completeness=read_complete,
                read_forwarding=read_forwarding,
                clock=lambda: datetime.now(UTC),
                not_before=now,
                not_after=end,
                issued_at=now,
                expires_at=end,
            )
            review = prepare_network_policy_review(**ports)
            wire = sign_network_policy_review(
                review, read_approval=lambda: review.fingerprint, sign=owner.sign, **ports
            )
            effective, external = verify_network_policy(
                wire,
                authority=authority,
                scope=scope,
                endpoints=observed,
                paths=paths,
                inventory=inventory,
                now=datetime.now(UTC),
                not_before=now,
                not_after=end,
            )
            for p in paths:
                key = (p.kind, p.source_asset, p.destination_asset, p.protocol, p.port)
                state, _ = native.qualify_path(
                    effective[p.source_asset], effective[p.destination_asset], external[key], key
                )
                need(state == 'allowed', 'exact-independent-path')
            print(
                'DISPOSABLE_NATIVE_NETWORK_POLICY=PASS; 3 actual isolated native endpoint policies + fixture-owned isolated L2 forwarding, 10 prospective paths; fixture authority only, no remote access or execution',
                flush=True,
            )
        finally:
            for child in children:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=10)
            print('DISPOSABLE_NETWORK_PRIVATE_NAMESPACE_CLEANUP=PASS; parent namespace exits', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--outer-net')
    parser.add_argument('--outer-mnt')
    parser.add_argument('--endpoint')
    parser.add_argument('--packets')
    args = parser.parse_args()
    if args.endpoint:
        endpoint(args.endpoint, tuple(PeerPacket(**p).qualify() for p in json.loads(args.packets)))
    else:
        main(args.outer_net, args.outer_mnt)
