"""Fixed Kubespray apply inventory projection; no credential or launch authority."""

from __future__ import annotations

import json
import re
from ipaddress import IPv4Address, IPv4Network

from app.infrastructure_automation.kubernetes.inventory_document import pilot_networks
from app.infrastructure_automation.kubernetes.verification import ExpectedPilotNode
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.source import AutomationPilotDenied

_PRIVATE = tuple(IPv4Network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
_NODE_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Kubespray apply inventory is unqualified')


def _render_provision_inventory(
    *,
    targets: tuple[RemoteFactsTarget, ...],
    nodes: tuple[ExpectedPilotNode, ...],
    pod_cidr: str,
    service_cidr: str,
) -> bytes:
    """Project current canonical Plan targets into an inert JSON inventory.

    The isolated worker must still bind SSH material to these exact addresses,
    match the approved Plan and qualified apply source, and enforce its own
    credentials, environment, and process boundary. This function invokes no I/O.
    """
    aliases = _qualified_targets(targets)
    if type(nodes) is not tuple or len(nodes) != len(aliases):
        raise _deny()
    try:
        pod, service = pilot_networks(pod_cidr, service_cidr)
        by_asset: dict[str, tuple[ExpectedPilotNode, IPv4Address]] = {}
        names: set[str] = set()
        addresses: set[IPv4Address] = set()
        for node in nodes:
            if (
                type(node) is not ExpectedPilotNode
                or type(node.asset_id) is not str
                or node.asset_id == '00000000-0000-0000-0000-000000000000'
                or node.asset_id in by_asset
                or type(node.name) is not str
                or _NODE_LABEL.fullmatch(node.name) is None
                or node.name in names
                or type(node.address) is not str
            ):
                raise _deny()
            ip = IPv4Address(node.address)
            if (
                str(ip) != node.address
                or not any(ip in block for block in _PRIVATE)
                or ip in pod
                or ip in service
                or ip in addresses
            ):
                raise _deny()
            by_asset[node.asset_id] = node, ip
            names.add(node.name)
            addresses.add(ip)
    except ValueError:
        raise _deny() from None

    hosts: dict[str, dict[str, str]] = {}
    control_plane: dict[str, dict[str, str]] = {}
    workers: dict[str, dict[str, str]] = {}
    for alias, target in sorted(aliases.items()):
        resolved = by_asset.get(target.asset_id)
        if resolved is None or resolved[0].role != target.role:
            raise _deny()
        node, ip = resolved
        # Keep SSH transport on the governed alias. Only the node's internal
        # address and canonical name are passed as Kubernetes inputs.
        hosts[alias] = {'ip': str(ip), 'access_ip': str(ip), 'kube_override_hostname': node.name}
        (control_plane if target.role == 'control_plane' else workers)[alias] = {}

    inventory = {
        'all': {
            'hosts': hosts,
            'children': {
                'kube_control_plane': {'hosts': control_plane},
                'kube_node': {'hosts': workers},
                'etcd': {'children': {'kube_control_plane': {}}},
                'k8s_cluster': {'children': {'kube_control_plane': {}, 'kube_node': {}}},
            },
            # These are the exact proposed variables in the pinned Operations
            # profile, not a Run payload extension or user-supplied extra-vars.
            'vars': {
                'kube_version': '1.36.4',
                'container_manager': 'containerd',
                'kube_network_plugin': 'calico',
                'kube_network_plugin_multus': False,
                'kube_proxy_mode': 'ipvs',
                'etcd_deployment_type': 'host',
                'kube_apiserver_port': 6443,
                'kubeconfig_localhost': False,
                'kube_pods_subnet': str(pod),
                'kube_service_addresses': str(service),
            },
        },
    }
    return (json.dumps(inventory, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')
