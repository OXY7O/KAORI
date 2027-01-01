"""Compose all exact installed native roles through one protected request."""

import json
from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_combined_linux_provider_rows_4800 import binding_for
from test_combined_native_provider_registration_4800 import registry
from test_combined_native_witness_producer_4800 import appointment
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_technical_independent_witness import _dns, _network
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_linux_native_sources as native
from scripts.devcontainer import combined_linux_read_transport as transport
from scripts.devcontainer import combined_native_provider_session as session
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_linux_provider_group import (
    ProtectedLinuxProviderFactory,
    ProtectedLinuxProviderRole,
    ProtectedLinuxTransportFiles,
    ProtectedLinuxTransportSelection,
)
from scripts.devcontainer.combined_linux_provider_port import source_manifest_fingerprint
from scripts.devcontainer.combined_linux_read_ports import read_scope, transport_manifest_fingerprint
from scripts.devcontainer.combined_native_provider_registration import NativeProviderRegistration


@pytest.fixture
def group_fixture(prepared, monkeypatch):
    f = prepared
    request = session.NativeProviderRequest(
        f['installation'],
        appointment(f),
        f['binding'],
        f['context'],
        _TARGETS,
        f['root'].public_key(),
        f['receipt'],
        _NOW,
        f['installation'].expires_at,
        f['excluded'],
    )
    state = {'now': _NOW + timedelta(seconds=1), 'registry': None}
    calls = []
    mounted = {}

    def clock():
        return state['now']

    from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, packets_for_asset

    inventory = request.context.inventory()
    paths = assess_technical_topology(inventory, request.context.topology()).peer_paths
    authority_key = Ed25519PrivateKey.generate()
    authority = NetworkPolicyAuthority(authority_key.public_key().public_bytes_raw(), 'a' * 64, 'b' * 64)
    endpoints = {
        t.asset_id: native.EndpointPolicyObservation(
            binding_for('network_path_policy', t.asset_id),
            'unknown',
            'unknown',
            sha256(t.asset_id.encode()).hexdigest(),
            path_candidates=tuple(
                NativePathCandidate(p, 'allowed') for p in packets_for_asset(inventory, paths, t.asset_id)
            ),
        )
        for t in _TARGETS
    }
    policy = dict(
        schema='kaori.native-network-authority-policy.v2',
        scope=read_scope(request, 'network_path_policy'),
        authority=authority.public_payload(),
        issued_at=_NOW.isoformat(),
        expires_at=min(request.not_after, _NOW + timedelta(seconds=30)).isoformat(),
        endpoints={
            asset: dict(observation=asdict(row), completeness_evidence_ref='c' * 64) for asset, row in endpoints.items()
        },
        paths=[
            dict(
                kind=path.kind,
                source_asset=path.source_asset,
                destination_asset=path.destination_asset,
                protocol=path.protocol,
                port=path.port,
                state='allowed',
                native_evidence_ref='d' * 64,
                source_egress='allowed',
                destination_ingress='allowed',
            )
            for path in paths
        ],
        execution_authorized=False,
        mutation_authorized=False,
    )
    policy_wire = canonical_statement(
        dict(payload=policy, signature=authority_key.sign(canonical_statement(policy)).hex())
    )
    registrations = {
        p: NativeProviderRegistration(
            f['installation'].fingerprint,
            p,
            f['pins']['provider:' + p],
            source_manifest_fingerprint(
                p,
                tuple(t.asset_id for t in _TARGETS),
                lambda asset, p=p: binding_for(p, asset),
                network_authority=authority if p == 'network_path_policy' else None,
            ),
        )
        for p in PURPOSES
    }

    def modify(body):
        for p, row in registrations.items():
            body['sources'][p]['source_fingerprint'] = row.source_fingerprint

    state['registry'] = registry(
        f, f['installation'], PURPOSES, modify=modify, read_source=registrations.get, clock=clock
    )

    monkeypatch.setattr(transport, '_now', lambda: int(clock().timestamp() * 1000))
    monkeypatch.setattr(
        transport.ReadClient,
        'dns',
        lambda c, name: native.DnsObservation(c.admission.binding, name, 'resolved', ('192.0.2.10',), 'a' * 64),
    )
    monkeypatch.setattr(
        transport.ReadClient,
        'endpoint',
        lambda c: endpoints[c.admission.binding.asset_id],
    )
    monkeypatch.setattr(
        transport.ReadClient,
        'privilege',
        lambda c: native.PrivilegeObservation(c.admission.binding, 'eligible', 'a' * 64),
    )
    epoch = int(clock().timestamp() * 1000)
    ticks = iter(epoch + i * 10 for i in range(6))
    monkeypatch.setattr(transport.ReadClient, 'clock', lambda c: next(ticks))
    monkeypatch.setattr(session, 'read_native_provider_receipt', lambda **kw: mounted.get(kw['purpose']))

    def role(p):
        def select(req):
            calls.append(('select', p))
            assets = ('reference',) if p == 'independent_clock_reference' else tuple(t.asset_id for t in _TARGETS)
            clients = {}
            for i, asset in enumerate(assets):
                names = (
                    tuple(sorted(r.name for r in req.context.dns_requirements if r.asset_id == asset))
                    if p == 'dns_resolution'
                    else ()
                )
                client = object.__new__(transport.ReadClient)
                client.address = ('127.0.0.1', 12000 + i)
                client.admission = transport.ReadAdmission(
                    read_scope(req, p),
                    binding_for(p, asset),
                    'a' * 64,
                    str(i + 1) * 64,
                    'b' * 64,
                    str(i + 4) * 64,
                    int(req.not_after.timestamp() * 1000),
                    names,
                    policy_reader_uid=0 if p == 'privileged_identity' else None,
                    network_paths=packets_for_asset(inventory, paths, asset) if p == 'network_path_policy' else (),
                )
                clients[asset] = client
            network = p == 'network_path_policy'
            manifest = transport_manifest_fingerprint(req, p, clients, network_authority=authority if network else None)
            return ProtectedLinuxTransportSelection(
                req,
                p,
                clients,
                manifest,
                lambda: manifest,
                (lambda: authority) if network else None,
                (lambda: policy_wire) if network else None,
            )

        def sign(payload):
            calls.append(('sign', p))
            return f['keys']['provider:' + p].sign(payload)

        def publish(project, purpose, pub, *, read_current):
            assert purpose == p and pub == read_current()
            calls.append(('publish', p))
            mounted[p] = b''.join(raw for name, raw in pub.files if name.endswith('.bin'))
            return 'published'

        return ProtectedLinuxProviderRole(
            registrations[p],
            lambda: registrations[p],
            select,
            sign,
            publish,
        )

    roles = {p: role(p) for p in PURPOSES}
    factory = ProtectedLinuxProviderFactory(roles, lambda: state['registry'])
    args = dict(
        expected_installation=f['installation'].fingerprint,
        expected_registry=state['registry'].fingerprint,
        read_installation=lambda: f['installation'],
        clock=clock,
    )
    return f, request, state, calls, mounted, factory, args


def test_protected_factory_is_read_only_until_exact_attempt(group_fixture):
    f, req, state, calls, mounted, factory, args = group_fixture
    group = factory.build(**args)
    assert not calls and not mounted and group.request is None and group.registry is None
    assert group.begin(req) == tuple(sorted(PURPOSES))
    assert len([p for event, p in calls if event == 'select']) == 4
    for target in _TARGETS:
        assert group.clock_boundary(req, target.alias, 'begin')
        assert group.clock_boundary(req, target.alias, 'end')
    state['now'] = _NOW + timedelta(seconds=3)
    assert group.finalize(req, f['result']) == tuple(sorted(PURPOSES))
    assert set(mounted) == PURPOSES and group.abort()
    observations = {p: json.loads(wire)['payload']['observations'] for p, wire in mounted.items()}
    assert _dns(observations['dns_resolution'], req.context) == 'observed_resolution'
    assert _network(observations['network_path_policy'], req.context) == 'observed_policy'
    assert all(row['state'] == 'eligible' for row in observations['privileged_identity'])
    assert len(observations['independent_clock_reference']['windows']) == 3
    with pytest.raises(AutomationPilotDenied):
        group.begin(req)


@pytest.mark.parametrize('fault', ['missing', 'wrong-registration', 'reused-sign', 'wrong-registry'])
def test_factory_refuses_unqualified_selection_before_start(group_fixture, fault):
    _, _, state, calls, mounted, factory, args = group_fixture
    roles = dict(factory.roles)
    p, other = 'dns_resolution', 'privileged_identity'
    if fault == 'missing':
        del roles[p]
    elif fault == 'wrong-registration':
        roles[p] = replace(roles[p], registration=roles[other].registration)
    elif fault == 'reused-sign':
        roles[p] = replace(roles[p], sign=roles[other].sign)
    else:
        args['expected_registry'] = '0' * 64
    with pytest.raises(AutomationPilotDenied):
        ProtectedLinuxProviderFactory(roles, factory.read_registry).build(**args)
    assert not calls and not mounted


def test_wrong_attempt_transport_selection_is_refused_and_not_retried(group_fixture):
    _, req, _, calls, mounted, factory, args = group_fixture
    roles = dict(factory.roles)
    p = 'dns_resolution'
    select = roles[p].read_transport
    roles[p] = replace(roles[p], read_transport=lambda req: replace(select(req), request=replace(req)))
    group = ProtectedLinuxProviderFactory(roles, factory.read_registry).build(**args)
    with pytest.raises(AutomationPilotDenied):
        group.begin(req)
    assert calls == [('select', p)] and not mounted and not group.abort()
    with pytest.raises(AutomationPilotDenied):
        group.begin(req)
    assert calls == [('select', p)]


def test_without_actual_reference_boundaries_never_publishes(group_fixture):
    f, req, state, calls, mounted, factory, args = group_fixture
    group = factory.build(**args)
    group.begin(req)
    state['now'] = _NOW + timedelta(seconds=3)
    with pytest.raises(AutomationPilotDenied):
        group.finalize(req, f['result'])
    assert not mounted and not any(event == 'publish' for event, p in calls)


def test_owner_signed_endpoint_selection_loads_real_tls_and_refuses_drift(group_fixture, tmp_path):
    """No endpoint launch; actual TLS key/cert context from signed owner readback."""
    import ssl

    from scripts.devcontainer import combined_linux_endpoint_launcher as endpoint
    from scripts.devcontainer.combined_linux_provider_group import read_selected_linux_transport
    from tests.unit.test_combined_linux_read_transport_4800 import cert, pin

    f, req, current, _, mounted, factory, build_args = group_fixture
    purpose = 'independent_clock_reference'
    registration = factory.roles[purpose].registration
    root = tmp_path / 'owner-client'
    root.mkdir(mode=0o700)
    directory = root / 'reference'
    directory.mkdir(mode=0o700)
    endpoint_config = tmp_path / 'remote-fixture-config'
    endpoint_config.mkdir(mode=0o700)
    endpoint_claims = tmp_path / 'remote-fixture-claims'
    endpoint_claims.mkdir(mode=0o700)
    ca, _ = cert(directory, 'ca', True)
    client_cert, client_key = cert(directory, 'client')
    server_cert, _ = cert(directory, 'server')
    client_key.chmod(0o600)
    admit = transport.ReadAdmission(
        read_scope(req, purpose),
        binding_for(purpose, 'reference'),
        pin(client_cert),
        pin(server_cert),
        transport.spki_pin(ssl.PEM_cert_to_DER_cert(client_cert.read_text())),
        transport.spki_pin(ssl.PEM_cert_to_DER_cert(server_cert.read_text())),
        int(req.not_after.timestamp() * 1000),
    )
    address = ('127.0.0.1', 17443)
    client = transport.ReadClient(admit, ca, client_cert, client_key, address)
    manifest = transport_manifest_fingerprint(req, purpose, {'reference': client})
    payload = endpoint.deployment_payload(
        admit,
        address,
        pin(ca),
        endpoint_config,
        endpoint_claims,
        read_count=6,
        installation_fingerprint=req.installation.fingerprint,
        provider_source_fingerprint=registration.source_fingerprint,
        transport_manifest_fingerprint=manifest,
    )
    wire = canonical_statement(
        {'payload': payload, 'signature': f['deployment'].sign(canonical_statement(payload)).hex()}
    )
    record = directory / 'deployment.json'
    record.write_bytes(wire)
    record.chmod(0o600)
    digests = {'reference': sha256(wire).hexdigest()}
    state = {'owner': req.installation.deployment_root, 'selection': (manifest, digests)}
    args = dict(
        root=root,
        expected_manifest=manifest,
        expected_endpoints=digests,
        read_current_selection=lambda: state['selection'],
        read_owner_key=lambda: state['owner'],
    )

    selection = read_selected_linux_transport(req, registration, **args)
    assert selection.request is req and selection.read_manifest() == manifest
    actual = selection.clients['reference']
    assert type(actual.context) is ssl.SSLContext and actual.admission == admit and actual.address == address
    roles = dict(factory.roles)
    files = ProtectedLinuxTransportFiles(
        req,
        purpose,
        root,
        manifest,
        digests,
        args['read_current_selection'],
        args['read_owner_key'],
    )
    roles[purpose] = replace(roles[purpose], read_transport=lambda request: files if request is req else None)
    group = ProtectedLinuxProviderFactory(roles, factory.read_registry).build(**build_args)
    assert group.begin(req) == tuple(sorted(PURPOSES))
    for target in _TARGETS:
        assert group.clock_boundary(req, target.alias, 'begin')
        assert group.clock_boundary(req, target.alias, 'end')
    current['now'] = _NOW + timedelta(seconds=3)
    assert group.finalize(req, f['result']) == tuple(sorted(PURPOSES)) and set(mounted) == PURPOSES
    state['owner'] = b'x' * 32
    with pytest.raises(AutomationPilotDenied):
        selection.read_manifest()
    state['owner'] = req.installation.deployment_root
    state['selection'] = ('0' * 64, digests)
    with pytest.raises(AutomationPilotDenied):
        selection.read_manifest()
    state['selection'] = (manifest, digests)
    client_key.chmod(0o644)
    with pytest.raises(AutomationPilotDenied):
        selection.read_manifest()
    with pytest.raises(AutomationPilotDenied):
        read_selected_linux_transport(req, registration, **args)
    client_key.chmod(0o600)
    bad_payload = {**payload, 'provider_source_fingerprint': '0' * 64}
    bad_wire = canonical_statement(
        {'payload': bad_payload, 'signature': f['deployment'].sign(canonical_statement(bad_payload)).hex()}
    )
    record.write_bytes(bad_wire)
    bad_digests = {'reference': sha256(bad_wire).hexdigest()}
    state['selection'] = (manifest, bad_digests)
    with pytest.raises(AutomationPilotDenied):
        read_selected_linux_transport(req, registration, **{**args, 'expected_endpoints': bad_digests})


def test_stock_owner_prepares_exact_transport_cohort_without_manual_certificate_files(
    group_fixture, tmp_path, monkeypatch
):
    from scripts.devcontainer import combined_linux_endpoint_credentials as tls
    from scripts.devcontainer.combined_linux_provider_group import (
        owner_transport_offer_fingerprint,
        prepare_owner_transport_cohort,
        read_selected_linux_transport,
    )

    f, req, current, _, _, factory, _ = group_fixture
    purpose = 'independent_clock_reference'
    registration = factory.roles[purpose].registration
    src = tmp_path / 'source'
    src.mkdir(mode=0o700)
    claims = tmp_path / 'claims'
    claims.mkdir(mode=0o700)
    root = tmp_path / 'protected-client'
    root.mkdir(mode=0o700)
    binding = binding_for(purpose, 'reference')
    monkeypatch.setattr(native, 'qualify_local_binding', lambda b, p: None)
    selection = tls.EndpointCsrSelection(
        binding,
        read_scope(req, purpose),
        ('127.0.0.1', 18446),
        int(req.not_after.timestamp() * 1000),
        (),
        None,
        (),
        str(src),
        str(claims),
    )
    ref = tls.selection_fingerprint(selection)
    offer = tls.prepare_endpoint_csr(selection, read_current=lambda: selection, read_approval=lambda: ref)
    offers = {'reference': offer}
    approval = owner_transport_offer_fingerprint(req, registration, offers)
    with monkeypatch.context() as m:
        m.setattr(transport, '_now', lambda: int(req.not_before.timestamp() * 1000) - 1)
        with pytest.raises(ValueError):
            owner_transport_offer_fingerprint(req, registration, offers)
    kw = dict(
        root=root,
        read_current=lambda: offers,
        read_approval=lambda: approval,
        read_registration=lambda: registration,
        read_owner_pin=lambda: req.installation.deployment_root,
        sign=f['deployment'].sign,
    )
    with pytest.raises(ValueError):
        prepare_owner_transport_cohort(req, registration, offers, **dict(kw, read_approval=lambda: None))
    assert not list(root.iterdir())
    result = prepare_owner_transport_cohort(req, registration, offers, **kw)
    selected = read_selected_linux_transport(
        req,
        registration,
        root=root,
        expected_manifest=result.manifest,
        expected_endpoints=result.digests,
        read_current_selection=lambda: (result.manifest, result.digests),
        read_owner_key=kw['read_owner_pin'],
    )
    native_delivery = result.deliveries['reference']
    endpoint = tls.finalize_endpoint_tls(
        offer,
        native_delivery.server_cert,
        native_delivery.ca_cert,
        native_delivery.deployment,
        owner_pin=req.installation.deployment_root,
        expected_digest=result.digests['reference'],
        read_current=lambda: selection,
        read_approval=lambda: result.digests['reference'],
    )
    assert endpoint.admission == selected.clients['reference'].admission
    assert not list(claims.iterdir())
    with pytest.raises(ValueError):
        prepare_owner_transport_cohort(req, registration, offers, **kw)
