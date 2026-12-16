"""The #4801 apply topology may represent only the governed three nodes."""

import json
from dataclasses import replace

import pytest

from app.infrastructure_automation.kubernetes.provision_inventory import _render_provision_inventory
from app.infrastructure_automation.kubernetes.verification import ExpectedPilotNode
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.source import AutomationPilotDenied

_POD = '10.233.64.0/18'
_SERVICE = '10.233.0.0/18'


@pytest.fixture
def selected():
    roles = ('control_plane', 'worker', 'worker')
    targets = tuple(
        RemoteFactsTarget(f'kaori-{i}', f'00000000-0000-4000-8000-{i:012d}', role) for i, role in enumerate(roles, 1)
    )
    nodes = tuple(
        ExpectedPilotNode(target.asset_id, f'lab-node-{i}', f'172.19.30.{i}', target.role)
        for i, target in enumerate(targets, 1)
    )
    return targets, nodes


def _project(targets, nodes, *, pod=_POD, service=_SERVICE):
    return _render_provision_inventory(targets=targets, nodes=nodes, pod_cidr=pod, service_cidr=service)


def test_fixed_projection_preserves_exact_transport_and_kubernetes_node_identity(selected):
    targets, nodes = selected
    wire = _project(targets, nodes)
    assert wire == _project(tuple(reversed(targets)), tuple(reversed(nodes)))
    root = json.loads(wire)['all']
    child = root['children']
    assert set(root) == {'children', 'hosts', 'vars'}
    assert tuple(child['kube_control_plane']['hosts']) == ('kaori-1',)
    assert tuple(child['kube_node']['hosts']) == ('kaori-2', 'kaori-3')
    assert child['etcd']['children'] == {'kube_control_plane': {}}
    assert child['k8s_cluster']['children'] == {'kube_control_plane': {}, 'kube_node': {}}
    assert root['hosts']['kaori-2'] == {
        'ip': '172.19.30.2',
        'access_ip': '172.19.30.2',
        'kube_override_hostname': 'lab-node-2',
    }
    assert root['vars'] == {
        'kube_version': '1.36.4',
        'container_manager': 'containerd',
        'kube_network_plugin': 'calico',
        'kube_network_plugin_multus': False,
        'kube_proxy_mode': 'ipvs',
        'etcd_deployment_type': 'host',
        'kube_apiserver_port': 6443,
        'kubeconfig_localhost': False,
        'kube_pods_subnet': _POD,
        'kube_service_addresses': _SERVICE,
    }


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('asset_id', '00000000-0000-4000-8000-999999999999'),
        ('name', 'lab-node-1'),
        ('name', 'x' * 64),
        ('name', '{{ lookup() }}'),
        ('role', 'control_plane'),
        ('address', '172.19.30.1'),
        ('address', '10.233.64.2'),
        ('address', '10.233.0.2'),
        ('address', '127.0.0.1'),
        ('address', '8.8.8.8'),
    ],
)
def test_target_drift_and_inventory_injection_are_denied(selected, field, value):
    targets, nodes = selected
    with pytest.raises(AutomationPilotDenied):
        _project(targets, (nodes[0], replace(nodes[1], **{field: value}), nodes[2]))


def test_alternative_ssh_alias_and_overlapping_networks_are_denied(selected):
    targets, nodes = selected
    with pytest.raises(AutomationPilotDenied):
        _project((replace(targets[0], alias='alternate'), *targets[1:]), nodes)
    with pytest.raises(AutomationPilotDenied):
        _project(targets, nodes, pod=_SERVICE)
