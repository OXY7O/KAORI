"""Independent Kubernetes API readback contract, using synthetic SDK responses."""

from dataclasses import replace
from types import SimpleNamespace as Obj

import pytest

from app.infrastructure_automation.kubernetes import verification as service

_CLUSTER = '00000000-0000-4000-8000-000000000001'
_NAMESPACE = '00000000-0000-4000-8000-000000000002'
_ORIGIN = 'https://cluster.fixture:6443'
_NODES = tuple(
    service.ExpectedPilotNode(
        f'00000000-0000-4000-8000-{index:012d}',
        f'node-{index}',
        f'10.0.0.{index}',
        'control_plane' if index == 1 else 'worker',
    )
    for index in range(1, 4)
)
_INTENT = service.PilotVerificationIntent('a' * 64, _CLUSTER, _NAMESPACE, _NODES, '10.244.0.0/16', '10.96.0.0/16')


def _metadata(name, uid=None, **fields):
    return Obj(name=name, uid=uid, deletion_timestamp=None, **fields)


def _node(target, index):
    conditions = [Obj(type='Ready', status='True')]
    conditions.extend(Obj(type=kind, status='False') for kind in ('MemoryPressure', 'DiskPressure', 'PIDPressure'))
    return Obj(
        metadata=_metadata(
            target.name,
            f'00000000-0000-4000-8000-{index + 10:012d}',
            labels={'node-role.kubernetes.io/control-plane': ''} if target.role == 'control_plane' else {},
        ),
        status=Obj(
            addresses=[Obj(type='InternalIP', address=target.address)],
            conditions=conditions,
            node_info=Obj(
                operating_system='linux', kubelet_version='v1.36.1', container_runtime_version='containerd://2.1.0'
            ),
        ),
        spec=Obj(unschedulable=False),
    )


@pytest.fixture
def provider(monkeypatch):
    calls = []
    configuration = Obj(host=_ORIGIN, verify_ssl=True)
    api_client = Obj(
        configuration=configuration,
        call_api=lambda path, method, **kwargs: calls.append((method, path)) or 'ok',
        close=lambda: None,
    )
    namespace = Obj(metadata=_metadata('kube-system', _NAMESPACE))
    nodes = Obj(
        metadata=Obj(_continue=None),
        items=[_node(target, index) for index, target in enumerate(_NODES)],
    )
    dns_pods = {}

    def pod(name, namespace, **kwargs):
        if name in dns_pods:
            return dns_pods[name]
        return Obj(
            metadata=_metadata(name, namespace=namespace),
            spec=Obj(node_name='node-1'),
            status=Obj(
                phase='Running',
                conditions=[Obj(type='Ready', status='True')],
                container_statuses=[Obj(ready=True)],
            ),
        )

    dns_ports = [Obj(protocol='UDP', port=53), Obj(protocol='TCP', port=53)]
    service_uid = '00000000-0000-4000-8000-000000000020'
    dns_service = Obj(
        metadata=_metadata('kube-dns', service_uid, namespace='kube-system'),
        spec=Obj(type='ClusterIP', cluster_ip='10.96.0.10', ports=dns_ports),
    )
    endpoints = [
        Obj(
            conditions=Obj(ready=True, terminating=False, serving=True),
            target_ref=Obj(
                kind='Pod',
                namespace='kube-system',
                name=f'coredns-fixture-{index}',
                uid=f'00000000-0000-4000-8000-{index + 30:012d}',
            ),
            node_name=f'node-{index}',
            addresses=[f'10.244.0.{index}'],
        )
        for index in (1, 2)
    ]
    for endpoint in endpoints:
        target = endpoint.target_ref
        dns_pods[target.name] = Obj(
            metadata=_metadata(target.name, target.uid, namespace='kube-system'),
            spec=Obj(node_name=endpoint.node_name),
            status=Obj(
                pod_ip=endpoint.addresses[0],
                phase='Running',
                conditions=[Obj(type='Ready', status='True')],
                container_statuses=[Obj(ready=True)],
            ),
        )
    endpoint_slice = Obj(
        metadata=_metadata(
            'kube-dns-fixture',
            '00000000-0000-4000-8000-000000000021',
            namespace='kube-system',
            labels={'kubernetes.io/service-name': 'kube-dns'},
            owner_references=[Obj(kind='Service', name='kube-dns', uid=service_uid)],
        ),
        address_type='IPv4',
        ports=dns_ports,
        endpoints=endpoints,
    )
    slices = Obj(metadata=Obj(_continue=None), items=[endpoint_slice])
    core = Obj(
        api_client=api_client,
        read_namespace=lambda *args, **kwargs: namespace,
        list_node=lambda **kwargs: nodes,
        read_namespaced_pod=pod,
        read_namespaced_service=lambda *args, **kwargs: dns_service,
        fixture_service=dns_service,
        fixture_slices=slices,
        fixture_dns_pods=dns_pods,
    )
    deployment = Obj(
        metadata=_metadata('coredns', namespace='kube-system', generation=2),
        spec=Obj(replicas=2),
        status=Obj(observed_generation=2, replicas=2, updated_replicas=2, ready_replicas=2, available_replicas=2),
    )
    apps = Obj(api_client=api_client, read_namespaced_deployment=lambda *args, **kwargs: deployment)
    version = Obj(api_client=api_client, get_code=lambda **kwargs: Obj(major='1', minor='36', git_version='v1.36.2'))
    discovery = Obj(api_client=api_client, list_namespaced_endpoint_slice=lambda *args, **kwargs: slices)
    client = Obj(
        core_api=lambda: core, apps_api=lambda: apps, version_api=lambda: version, discovery_api=lambda: discovery
    )
    monkeypatch.setattr(service, 'build_kubernetes_client', lambda connection: client)
    binding = Obj(
        id=43,
        integration_instance_id=42,
        asset_type='kubernetes_cluster',
        asset_key=_CLUSTER,
        binding_role='primary',
        enabled=True,
    )
    instance = Obj(
        id=42,
        integration_type='container_orchestrator',
        provider_key='kubernetes',
        adapter_key='kubernetes_api',
        environment='laboratory',
        enabled=True,
        lifecycle_status='active',
        bindings=[binding],
    )
    connection = Obj(
        id=41,
        integration_instance_id=42,
        integration_instance=instance,
        cluster_id=_CLUSTER,
        cluster=Obj(id=_CLUSTER, environment='laboratory'),
        verify_ssl=True,
        allow_weak_tls=False,
        server=_ORIGIN,
    )
    return connection, core, nodes, namespace, deployment, api_client, calls


def test_independent_readback_remains_partial_not_run_acceptance(provider):
    connection, _, _, _, _, _, calls = provider
    result = service.observe_independent_pilot_api(connection, _INTENT)
    summary = result.committed_summary()
    assert summary['node_count'] == 3
    assert summary['api_etcd_ready'] is True
    assert summary['core_components_ready'] is True
    assert summary['dns_deployment_ready'] is True
    assert summary['node_kubelet_minor_verified'] is True
    assert summary['node_runtime_reported'] is True
    assert summary['schema_version'] == 6
    assert summary['dns_addresses_within_intent'] is True
    assert summary['intent_fingerprint'] == service.verification_intent_fingerprint(_INTENT)
    assert summary['canonical_target_binding_verified'] is True
    assert summary['dns_service_endpoints_ready'] is True
    assert summary['dns_target_pods_verified'] is True
    assert len(summary['node_runtime_fingerprint']) == 64
    assert len(summary['dns_endpoint_fingerprint']) == 64
    assert 'containerd://' not in str(summary)
    assert '10.244.0.' not in str(summary)
    assert summary['etcd_quorum_verified'] is False
    assert summary['cni_cri_verified'] is False
    assert summary['provisioning_verified'] is False
    assert summary['mutation_authorized'] is False
    assert len(summary['node_identity_fingerprint']) == 64
    assert _ORIGIN not in str(summary)
    assert _NAMESPACE not in str(summary)
    assert calls == [('GET', '/readyz'), ('GET', '/readyz/etcd')] * 2


@pytest.mark.parametrize(
    'drift',
    [
        'wrong_namespace',
        'missing_node',
        'extra_node',
        'pagination',
        'wrong_ip',
        'not_ready',
        'wrong_role',
        'duplicate_uid',
        'pressure',
        'dns',
        'etcd',
        'origin',
        'tls',
        'core_pod',
    ],
)
def test_wrong_or_unhealthy_api_observation_denies(provider, drift):
    connection, core, nodes, namespace, deployment, api, _ = provider
    if drift == 'wrong_namespace':
        namespace.metadata.uid = _CLUSTER
    elif drift == 'missing_node':
        nodes.items.pop()
    elif drift == 'extra_node':
        nodes.items.append(nodes.items[0])
    elif drift == 'pagination':
        nodes.metadata._continue = 'next'
    elif drift == 'wrong_ip':
        nodes.items[0].status.addresses[0].address = '10.0.0.99'
    elif drift == 'not_ready':
        nodes.items[0].status.conditions[0].status = 'False'
    elif drift == 'wrong_role':
        nodes.items[1].metadata.labels = {'node-role.kubernetes.io/control-plane': ''}
    elif drift == 'duplicate_uid':
        nodes.items[1].metadata.uid = nodes.items[0].metadata.uid
    elif drift == 'pressure':
        nodes.items[0].status.conditions[1].status = 'True'
    elif drift == 'dns':
        deployment.status.ready_replicas = 1
    elif drift == 'etcd':
        api.call_api = lambda path, *args, **kwargs: 'failed' if path == '/readyz/etcd' else 'ok'
    elif drift == 'origin':
        api.configuration.host = 'https://other.fixture'
    elif drift == 'tls':
        connection.verify_ssl = False
    else:
        original = core.read_namespaced_pod

        def unhealthy(*args, **kwargs):
            result = original(*args, **kwargs)
            result.status.phase = 'Failed'
            return result

        core.read_namespaced_pod = unhealthy
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)


def test_provider_error_is_sanitized(provider):
    connection, core, *_ = provider

    def unavailable(*args, **kwargs):
        raise RuntimeError('fixture sensitive server response')

    core.list_node = unavailable
    with pytest.raises(service.PilotVerificationDenied) as caught:
        service.observe_independent_pilot_api(connection, _INTENT)
    assert 'sensitive' not in str(caught.value)


def test_cross_cluster_or_production_denied_before_provider(provider):
    connection, *_ = provider
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, replace(_INTENT, cluster_id=_NAMESPACE))
    connection.cluster.environment = 'production'
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)


@pytest.mark.parametrize(
    'drift',
    [
        'kubelet',
        'runtime',
        'os',
        'dns_service',
        'dns_port',
        'dns_owner',
        'dns_endpoint_not_ready',
        'dns_endpoint_duplicate',
        'dns_endpoint_wrong_node',
        'dns_endpoint_paginated',
        'dns_endpoint_missing',
        'runtime_second_read',
        'dns_second_read',
    ],
)
def test_runtime_and_dns_endpoint_drift_denies(provider, drift):
    connection, core, nodes, _, _, _, _ = provider
    dns = core.fixture_service
    slices = core.fixture_slices
    first = slices.items[0]
    if drift == 'kubelet':
        nodes.items[0].status.node_info.kubelet_version = 'v1.35.1'
    elif drift == 'runtime':
        nodes.items[0].status.node_info.container_runtime_version = ''
    elif drift == 'os':
        nodes.items[0].status.node_info.operating_system = 'windows'
    elif drift == 'dns_service':
        dns.spec.cluster_ip = 'None'
    elif drift == 'dns_port':
        dns.spec.ports = [Obj(protocol='UDP', port=53)]
    elif drift == 'dns_owner':
        first.metadata.owner_references[0].uid = _CLUSTER
    elif drift == 'dns_endpoint_not_ready':
        first.endpoints[0].conditions.ready = False
    elif drift == 'dns_endpoint_duplicate':
        first.endpoints[1].target_ref.uid = first.endpoints[0].target_ref.uid
    elif drift == 'dns_endpoint_wrong_node':
        first.endpoints[0].node_name = 'foreign'
    elif drift == 'dns_endpoint_paginated':
        slices.metadata._continue = 'next'
    elif drift == 'dns_endpoint_missing':
        first.endpoints.pop()
    elif drift == 'runtime_second_read':
        reads = 0

        def list_nodes(**kwargs):
            nonlocal reads
            reads += 1
            if reads == 2:
                nodes.items[0].status.node_info.container_runtime_version = 'containerd://2.1.1'
            return nodes

        core.list_node = list_nodes
    else:
        reads = 0

        def read_service(*args, **kwargs):
            nonlocal reads
            reads += 1
            if reads == 2:
                first.endpoints[0].addresses = ['10.244.0.99']
            return dns

        core.read_namespaced_service = read_service
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)


@pytest.mark.parametrize(
    'drift',
    [
        'uid',
        'address',
        'node',
        'namespace',
        'name',
        'phase',
        'readiness',
        'container',
        'deleted',
        'missing',
        'second_read',
    ],
)
def test_actual_dns_target_pod_must_match_endpoint(provider, drift):
    connection, core, *_ = provider
    name = 'coredns-fixture-1'
    pod = core.fixture_dns_pods[name]
    if drift == 'uid':
        pod.metadata.uid = _NAMESPACE
    elif drift == 'address':
        pod.status.pod_ip = '10.244.0.99'
    elif drift == 'node':
        pod.spec.node_name = 'node-3'
    elif drift == 'namespace':
        pod.metadata.namespace = 'default'
    elif drift == 'name':
        pod.metadata.name = 'coredns-other'
    elif drift == 'phase':
        pod.status.phase = 'Pending'
    elif drift == 'readiness':
        pod.status.conditions[0].status = 'False'
    elif drift == 'container':
        pod.status.container_statuses[0].ready = False
    elif drift == 'deleted':
        pod.metadata.deletion_timestamp = 'fixture'
    elif drift == 'missing':
        original = core.read_namespaced_pod

        def missing(pod_name, *args, **kwargs):
            if pod_name == name:
                raise RuntimeError('fixture sensitive provider response')
            return original(pod_name, *args, **kwargs)

        core.read_namespaced_pod = missing
    else:
        original = core.read_namespaced_pod
        reads = 0

        def changed(pod_name, *args, **kwargs):
            nonlocal reads
            observed = original(pod_name, *args, **kwargs)
            if pod_name == name:
                reads += 1
                if reads == 2:
                    observed.metadata.uid = _NAMESPACE
            return observed

        core.read_namespaced_pod = changed
    with pytest.raises(service.PilotVerificationDenied) as caught:
        service.observe_independent_pilot_api(connection, _INTENT)
    assert 'sensitive' not in str(caught.value)


def test_oversized_dns_endpoints_denied_before_target_pod_read(provider):
    connection, core, *_ = provider
    endpoints = core.fixture_slices.items[0].endpoints
    endpoints.append(endpoints[0])
    original = core.read_namespaced_pod

    dns_reads = []

    def record_dns_read(name, *args, **kwargs):
        if name.startswith('coredns-'):
            dns_reads.append(name)
        return original(name, *args, **kwargs)

    core.read_namespaced_pod = record_dns_read
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)
    assert dns_reads == []


def test_disabled_primary_binding_denies_before_client_construction(provider, monkeypatch):
    connection, *_ = provider
    connection.integration_instance.bindings[0].enabled = False
    calls = []
    monkeypatch.setattr(service, 'build_kubernetes_client', lambda connection: calls.append(connection))
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)
    assert calls == []


def test_cluster_fingerprint_correlates_primary_binding_identity(provider):
    connection, *_ = provider
    first = service.observe_independent_pilot_api(connection, _INTENT)
    connection.integration_instance.bindings[0].id = 44
    second = service.observe_independent_pilot_api(connection, _INTENT)
    assert first.cluster_identity_fingerprint != second.cluster_identity_fingerprint
    assert first.node_identity_fingerprint == second.node_identity_fingerprint


def test_binding_state_changed_during_observation_denies(provider):
    connection, core, *_ = provider
    read_namespace = core.read_namespace
    reads = 0

    def changed(*args, **kwargs):
        nonlocal reads
        reads += 1
        if reads == 2:
            connection.integration_instance.bindings[0].enabled = False
        return read_namespace(*args, **kwargs)

    core.read_namespace = changed
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)


@pytest.mark.parametrize('change', ['foreign_service', 'foreign_pod', 'service_ip_drift', 'origin_drift'])
def test_exact_network_and_origin_readback_denies(provider, change):
    connection, core, _, _, _, _, _ = provider
    dns = core.fixture_service
    endpoint = core.fixture_slices.items[0].endpoints[0]
    if change == 'foreign_service':
        dns.spec.cluster_ip = '10.97.0.10'
    elif change == 'foreign_pod':
        endpoint.addresses = ['10.245.0.1']
        core.fixture_dns_pods[endpoint.target_ref.name].status.pod_ip = '10.245.0.1'
    else:
        reads = 0

        def read_service(*args, **kwargs):
            nonlocal reads
            reads += 1
            if reads == 2:
                if change == 'service_ip_drift':
                    dns.spec.cluster_ip = '10.96.0.11'
                else:
                    connection.server = 'https://other.fixture:6443'
            return dns

        core.read_namespaced_service = read_service
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)


@pytest.mark.parametrize(
    'pod,service_cidr',
    [
        ('10.244.0.0/16', '10.244.0.0/16'),
        ('10.0.0.0/24', '10.96.0.0/16'),
        ('8.8.8.0/24', '10.96.0.0/16'),
    ],
)
def test_unqualified_network_intent_denies_before_provider(provider, monkeypatch, pod, service_cidr):
    connection, *_ = provider
    monkeypatch.setattr(service, 'build_kubernetes_client', lambda *_: pytest.fail('Provider must not be called'))
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, replace(_INTENT, pod_cidr=pod, service_cidr=service_cidr))


@pytest.mark.parametrize(
    'drift',
    (
        'missing_cluster',
        'missing_instance',
        'missing_binding',
        'duplicate_binding',
        'foreign_asset',
        'foreign_instance',
    ),
)
def test_partial_or_ambiguous_registration_cannot_open_pilot_transport(provider, monkeypatch, drift):
    connection, *_ = provider
    instance = connection.integration_instance
    binding = instance.bindings[0]
    if drift == 'missing_cluster':
        connection.cluster = None
    elif drift == 'missing_instance':
        connection.integration_instance = None
    elif drift == 'missing_binding':
        instance.bindings.clear()
    elif drift == 'duplicate_binding':
        instance.bindings.append(Obj(**{**vars(binding), 'id': binding.id + 1}))
    elif drift == 'foreign_asset':
        binding.asset_key = '00000000-0000-4000-8000-000000000099'
    else:
        binding.integration_instance_id += 1

    calls = []
    monkeypatch.setattr(service, 'build_kubernetes_client', lambda *_: calls.append('unexpected'))
    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)
    assert calls == []


@pytest.mark.parametrize('namespace_matches', (True, False))
def test_health_read_kernel_requires_exact_namespace_and_reobserves_readiness(provider, namespace_matches):
    connection, _, _, _, _, _, calls = provider
    client = service.build_kubernetes_client(connection)
    pod, network = service.pilot_networks(_INTENT.pod_cidr, _INTENT.service_cidr)
    kwargs = {
        'core': client.core_api(),
        'apps': client.apps_api(),
        'version': client.version_api(),
        'discovery': client.discovery_api(),
        'expected': service._qualified_nodes(_INTENT),
        'namespace_uid': _NAMESPACE if namespace_matches else _CLUSTER,
        'pod_network': pod,
        'service_network': network,
    }
    if not namespace_matches:
        with pytest.raises(service.PilotVerificationDenied):
            service._observe_pilot_health_reads(**kwargs)
        assert not calls
        return
    result = service._observe_pilot_health_reads(**kwargs)
    assert type(result) is tuple and len(result) == 3
    assert all(len(value) == 64 and int(value, 16) >= 0 for value in result)
    assert calls.count(('GET', '/readyz')) == 2
    assert calls.count(('GET', '/readyz/etcd')) == 2


@pytest.mark.parametrize('drift', ('namespace', 'etcd'))
def test_observer_never_returns_evidence_after_late_api_identity_or_health_drift(provider, drift):
    connection, core, _, namespace, _, api_client, calls = provider
    if drift == 'namespace':
        reads = 0

        def read_namespace(*args, **kwargs):
            nonlocal reads
            reads += 1
            if reads == 2:
                namespace.metadata.uid = _CLUSTER
            return namespace

        core.read_namespace = read_namespace
    else:
        original = api_client.call_api

        def call_api(path, method, *args, **kwargs):
            if path == '/readyz/etcd' and ('GET', path) in calls:
                calls.append((method, path))
                return 'failed'
            return original(path, method, *args, **kwargs)

        api_client.call_api = call_api

    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)

    assert calls.count(('GET', '/readyz')) == (1 if drift == 'namespace' else 2)
    assert calls.count(('GET', '/readyz/etcd')) == (1 if drift == 'namespace' else 2)


def test_observer_rejects_api_patch_change_within_the_same_minor(provider):
    connection, *_ = provider
    client = service.build_kubernetes_client(connection)
    version = client.version_api()
    releases = iter(('v1.36.2', 'v1.36.3'))
    version.get_code = lambda **kwargs: Obj(major='1', minor='36', git_version=next(releases))

    with pytest.raises(service.PilotVerificationDenied):
        service.observe_independent_pilot_api(connection, _INTENT)


@pytest.mark.parametrize(
    'change',
    (
        'none',
        'plan',
        'run',
        'claim',
        'runtime',
        'origin',
        'ca',
        'namespace',
        'credential',
        'signer',
        'expiry',
        'noncanonical',
        'unknown_field',
        'duplicate_field',
        'malformed',
        'oversized',
        'long_lived',
        'future',
    ),
)
def test_preregistration_identity_receipt_matches_independent_pin_and_exact_run(change):
    from datetime import UTC, datetime, timedelta

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement

    now = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    issued = now - timedelta(seconds=30)
    expires = now + timedelta(seconds=30)
    if change == 'long_lived':
        expires = now + timedelta(minutes=6)
    elif change == 'future':
        issued = now + timedelta(seconds=1)
    scope = {
        'plan': 'a' * 64,
        'run': _CLUSTER,
        'claim': 'b' * 64,
        'runtime': 'c' * 64,
        'origin': 'd' * 64,
        'ca': 'e' * 64,
        'namespace': _NAMESPACE,
        'credential': 'f' * 64,
    }
    independent_key = Ed25519PrivateKey.generate()
    signer = Ed25519PrivateKey.generate() if change == 'signer' else independent_key
    statement = canonical_statement(
        {
            'schema': 'kaori.kubespray.preregistration_identity.v1',
            'scope': scope,
            'issued_at': issued.isoformat(),
            'expires_at': expires.isoformat(),
        }
    )
    if change == 'noncanonical':
        statement += b' '
    elif change == 'unknown_field':
        statement = b'{"extra":true,' + statement[1:]
    elif change == 'duplicate_field':
        statement = b'{"schema":"kaori.kubespray.preregistration_identity.v1",' + statement[1:]
    elif change == 'malformed':
        statement = b'{'
    elif change == 'oversized':
        statement += b' ' * 2048
    current = dict(scope)
    if change in current:
        current[change] = '00000000-0000-4000-8000-000000000003' if change in ('run', 'namespace') else '1' * 64
    receipt = service.verify_preregistration_identity(
        statement,
        signature=signer.sign(statement),
        verification_key=independent_key.public_key(),
        current=current,
        now=expires if change == 'expiry' else now,
    )
    if change == 'none':
        assert type(receipt) is str and len(receipt) == 64
    else:
        assert receipt is None
