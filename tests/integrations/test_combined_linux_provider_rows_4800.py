"""Native adapter rows enter the existing provider receipt validation, not a new gate."""

from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS

from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_technical_independent_witness import _dns, _network, _privilege
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalReview
from scripts.devcontainer import combined_linux_native_sources as native
from scripts.devcontainer import combined_linux_provider_rows as rows


def binding_for(purpose, asset):
    return native.LocalSourceBinding(
        purpose,
        asset,
        sha256(asset.encode()).hexdigest(),
        '2' * 64,
        resolver_fingerprint='3' * 64 if purpose == 'dns_resolution' else None,
        principal='lab' if purpose == 'privileged_identity' else None,
        uid=1000 if purpose == 'privileged_identity' else None,
        network_namespace_ref=sha256(('netns:' + asset).encode()).hexdigest()
        if purpose == 'network_path_policy'
        else None,
    )


def path_key(path):
    return path.kind, path.source_asset, path.destination_asset, path.protocol, path.port


def test_native_endpoint_policy_never_replaces_network_owner(prepared):
    context = prepared['context']

    def bindings(asset):
        return binding_for('network_path_policy', asset)

    def endpoint(asset):
        return native.EndpointPolicyObservation(bindings(asset), 'unknown', 'unknown', 'a' * 64)

    result = rows.network_rows(context, endpoint, lambda path: None, bindings)
    assert _network(result, context) == 'unknown'
    assert all(item['state'] == 'unknown' for item in result)
    with pytest.raises(native.SourceRefused):
        rows.network_rows(
            context,
            endpoint,
            lambda path: native.ExternalPathObservation(path_key(path), 'allowed', 'b' * 64),
            bindings,
        )


def test_native_dns_and_privilege_use_exact_context_and_uid(prepared):
    f = prepared
    ctx = f['context']

    def dns_binding(asset):
        return binding_for('dns_resolution', asset)

    result = rows.dns_rows(
        ctx,
        lambda req: native.DnsObservation(dns_binding(req.asset_id), req.name, 'resolved', ('192.0.2.10',), 'a' * 64),
        dns_binding,
    )
    assert _dns(result, ctx) == 'observed_resolution'
    signed = verify_combined_technical_handoff(
        f['result'],
        binding=f['binding'],
        targets=_TARGETS,
        root_key=f['root'].public_key(),
        receipt_wire=f['receipt'],
        not_before=_NOW,
        not_after=f['installation'].expires_at,
        now=_NOW + timedelta(seconds=3),
    )
    review = RemoteTechnicalReview(tuple(item.technical for item in signed.review.hosts))

    def privilege_binding(asset):
        return binding_for('privileged_identity', asset)

    result = rows.privilege_rows(
        review,
        lambda host: native.PrivilegeObservation(privilege_binding(host.asset_id), 'unknown', '3' * 64),
        privilege_binding,
    )
    assert _privilege(result, review) == 'unknown'
    assert all(item['state'] == 'unknown' for item in result)
    with pytest.raises(native.SourceRefused):
        rows.dns_rows(
            ctx,
            lambda req: native.DnsObservation(
                dns_binding(req.asset_id), req.name, 'resolved', ('127.0.0.1',), 'a' * 64
            ),
            dns_binding,
        )
    with pytest.raises(native.SourceRefused):
        rows.dns_rows(
            ctx,
            lambda req: native.DnsObservation(
                dns_binding(ctx.dns_requirements[0].asset_id), req.name, 'resolved', ('192.0.2.10',), 'a' * 64
            ),
            dns_binding,
        )
    with pytest.raises(native.SourceRefused):
        rows.dns_rows(
            ctx,
            lambda req: native.DnsObservation(
                dns_binding(req.asset_id), 'foreign.example.invalid', 'resolved', ('192.0.2.10',), 'a' * 64
            ),
            dns_binding,
        )


@pytest.mark.parametrize(
    'purpose',
    [
        'dns_resolution',
        'network_path_policy',
        'privileged_identity',
        'independent_clock_reference',
        'transport_dns',
        'network_authority',
        'network_self_authority',
    ],
)
def test_native_capture_enters_existing_provider_lifecycle(prepared, monkeypatch, purpose):
    from test_combined_native_provider_registration_4800 import registry
    from test_combined_native_witness_producer_4800 import appointment

    from app.infrastructure_automation.source import AutomationPilotDenied
    from scripts.devcontainer import combined_linux_provider_port as local
    from scripts.devcontainer import combined_native_provider_session as session
    from scripts.devcontainer.combined_native_provider_registration import NativeProviderRegistration

    use_transport = purpose == 'transport_dns'
    self_authority = purpose == 'network_self_authority'
    use_authority = purpose in ('network_authority', 'network_self_authority')
    if use_transport:
        purpose = 'dns_resolution'
    elif use_authority:
        purpose = 'network_path_policy'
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
    current = {'now': _NOW + timedelta(seconds=1)}

    def clock():
        return current['now']

    def bindings(asset):
        return binding_for(purpose, asset)

    authority = authority_key = None
    if use_authority:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority

        authority_key = f['keys']['provider:' + purpose] if self_authority else Ed25519PrivateKey.generate()
        authority = NetworkPolicyAuthority(authority_key.public_key().public_bytes_raw(), 'a' * 64, 'b' * 64)
    source_ref = local.source_manifest_fingerprint(
        purpose, tuple(t.asset_id for t in _TARGETS), bindings, network_authority=authority
    )
    registered = NativeProviderRegistration(
        f['installation'].fingerprint, purpose, f['pins']['provider:' + purpose], source_ref
    )

    def modify(body):
        body['sources'][purpose]['source_fingerprint'] = source_ref

    def read_registry():
        return registry(
            f,
            f['installation'],
            (purpose,),
            modify=modify,
            read_source=lambda p: registered if p == purpose else None,
            clock=clock,
        )

    mounted = {}

    def publish(project, p, pub, *, read_current):
        assert p == purpose and pub == read_current()
        mounted[p] = b''.join(raw for name, raw in pub.files if name.endswith('.bin'))
        return 'published'

    monkeypatch.setattr(session, 'read_native_provider_receipt', lambda **kw: mounted.get(kw['purpose']))
    reference = None

    if purpose == 'dns_resolution':

        def dns(req):
            with pytest.raises(AutomationPilotDenied):
                adapter.close(request, adapter.start_wire)
            return native.DnsObservation(bindings(req.asset_id), req.name, 'resolved', ('192.0.2.10',), 'a' * 64)

        ports = local.LinuxProviderReadPorts(qualify_source=lambda: registered, read_binding=bindings, dns=dns)
        if use_transport:
            from scripts.devcontainer import combined_linux_read_transport as transport
            from scripts.devcontainer.combined_linux_read_ports import (
                bound_read_ports,
                read_scope,
                transport_manifest_fingerprint,
            )

            monkeypatch.setattr(transport, '_now', lambda: int(clock().timestamp() * 1000))
            clients = {}
            for i, target in enumerate(_TARGETS):
                asset = target.asset_id
                names = tuple(sorted(r.name for r in request.context.dns_requirements if r.asset_id == asset))
                client = object.__new__(transport.ReadClient)
                client.address = ('127.0.0.1', 12000 + i)
                client.admission = transport.ReadAdmission(
                    read_scope(request, purpose),
                    bindings(asset),
                    'a' * 64,
                    str(i + 1) * 64,
                    'b' * 64,
                    str(i + 4) * 64,
                    int(request.not_after.timestamp() * 1000),
                    names,
                )
                clients[asset] = client

            def fixture_tls_read(client, name):
                required = next(
                    r
                    for r in request.context.dns_requirements
                    if (r.asset_id, r.name) == (client.admission.binding.asset_id, name)
                )
                return dns(required)

            monkeypatch.setattr(transport.ReadClient, 'dns', fixture_tls_read)
            manifest = transport_manifest_fingerprint(request, purpose, clients)
            ports = bound_read_ports(request, purpose, clients, lambda: registered, manifest, lambda: manifest)

    elif use_authority:
        from dataclasses import asdict

        from app.common.credential_version_proof import canonical_statement
        from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
        from scripts.devcontainer import combined_linux_read_transport as transport
        from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, packets_for_asset
        from scripts.devcontainer.combined_linux_read_ports import (
            bound_read_ports,
            read_scope,
            transport_manifest_fingerprint,
        )

        inventory = request.context.inventory()
        paths = assess_technical_topology(inventory, request.context.topology()).peer_paths
        scope = read_scope(request, purpose)
        endpoints = {
            target.asset_id: native.EndpointPolicyObservation(
                bindings(target.asset_id),
                'unknown',
                'unknown',
                sha256(target.asset_id.encode()).hexdigest(),
                path_candidates=tuple(
                    NativePathCandidate(p, 'allowed') for p in packets_for_asset(inventory, paths, target.asset_id)
                ),
            )
            for target in _TARGETS
        }
        body = dict(
            schema='kaori.native-network-authority-policy.v2',
            scope=scope,
            authority=authority.public_payload(),
            issued_at=_NOW.isoformat(),
            expires_at=min(request.not_after, _NOW + timedelta(seconds=30)).isoformat(),
            endpoints={
                asset: dict(observation=asdict(value), completeness_evidence_ref='c' * 64)
                for asset, value in endpoints.items()
            },
            paths=[
                dict(
                    kind=p.kind,
                    source_asset=p.source_asset,
                    destination_asset=p.destination_asset,
                    protocol=p.protocol,
                    port=p.port,
                    state='allowed',
                    native_evidence_ref='d' * 64,
                    source_egress='allowed',
                    destination_ingress='allowed',
                )
                for p in paths
            ],
            execution_authorized=False,
            mutation_authorized=False,
        )
        wire = canonical_statement(dict(payload=body, signature=authority_key.sign(canonical_statement(body)).hex()))
        monkeypatch.setattr(transport, '_now', lambda: int(clock().timestamp() * 1000))
        clients = {}
        for i, target in enumerate(_TARGETS):
            asset = target.asset_id
            client = object.__new__(transport.ReadClient)
            client.address = ('127.0.0.1', 12000 + i)
            client.admission = transport.ReadAdmission(
                scope,
                bindings(asset),
                'a' * 64,
                str(i + 1) * 64,
                'b' * 64,
                str(i + 4) * 64,
                int(request.not_after.timestamp() * 1000),
                network_paths=packets_for_asset(inventory, paths, asset),
            )
            clients[asset] = client
        monkeypatch.setattr(
            transport.ReadClient, 'endpoint', lambda client: endpoints[client.admission.binding.asset_id]
        )
        manifest = transport_manifest_fingerprint(request, purpose, clients, network_authority=authority)
        assert source_ref != local.source_manifest_fingerprint(purpose, tuple(t.asset_id for t in _TARGETS), bindings)
        assert manifest != transport_manifest_fingerprint(request, purpose, clients)
        ports = bound_read_ports(
            request,
            purpose,
            clients,
            lambda: registered,
            manifest,
            lambda: manifest,
            read_network_authority=lambda: authority,
            read_network_policy=lambda: wire,
        )
    elif purpose == 'network_path_policy':
        ports = local.LinuxProviderReadPorts(
            qualify_source=lambda: registered,
            read_binding=bindings,
            endpoint=lambda asset: native.EndpointPolicyObservation(bindings(asset), 'unknown', 'unknown', 'a' * 64),
            external_path=lambda path: None,
        )
    elif purpose == 'privileged_identity':
        ports = local.LinuxProviderReadPorts(
            qualify_source=lambda: registered,
            read_binding=bindings,
            privilege=lambda host: native.PrivilegeObservation(bindings(host.asset_id), 'unknown', 'a' * 64),
        )
    else:
        epoch = int(_NOW.timestamp() * 1000) + 1000
        ticks = iter(epoch + i * 10 for i in range(6))
        monkeypatch.setattr(native, 'observe_reference_clock', lambda binding: next(ticks))
        reference = native.ReferenceClockCapture(
            bindings('reference'),
            tuple(t.asset_id for t in _TARGETS),
        )
        ports = local.LinuxProviderReadPorts(
            qualify_source=lambda: registered, read_binding=bindings, reference=reference
        )
    adapter = local.LinuxNativeProviderPort(
        purpose,
        read_ports=ports,
        read_registry=read_registry,
        read_installation=lambda: f['installation'],
        sign=f['keys']['provider:' + purpose].sign,
        publish=publish,
        clock=clock,
    )
    group = session.NativeProviderObservationGroup(
        ports={purpose: adapter.ports()},
        read_registrations=read_registry,
        read_installation=lambda: f['installation'],
        clock=clock,
    )
    if self_authority:
        with pytest.raises(AutomationPilotDenied):
            group.begin(request)
        assert not mounted and adapter.final_wire is None
        return
    assert group.begin(request) == (purpose,)
    if reference is not None:
        for target in _TARGETS:
            reference.begin(target.asset_id)
            reference.end(target.asset_id)
    current['now'] = _NOW + timedelta(seconds=3)
    assert group.finalize(request, f['result']) == (purpose,)
    if use_authority:
        import json

        final = json.loads(adapter.final_wire)['payload']
        assert _network(final['observations'], request.context) == 'observed_policy'
    assert purpose in mounted and group.abort()
    with pytest.raises(AutomationPilotDenied):
        group.finalize(request, f['result'])


def test_independent_network_authority_requires_exact_live_endpoint_and_all_paths(prepared):
    import json
    from dataclasses import asdict, replace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
    from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority, verify_network_policy

    context = prepared['context']
    inventory = context.inventory()
    key = Ed25519PrivateKey.generate()
    authority = NetworkPolicyAuthority(key.public_key().public_bytes_raw(), 'a' * 64, 'b' * 64)
    endpoints = {
        asset: native.EndpointPolicyObservation(
            binding_for('network_path_policy', asset),
            'unknown',
            'unknown',
            sha256(asset.encode()).hexdigest(),
            candidate_ingress='allowed',
            candidate_egress='allowed',
        )
        for asset in sorted(inventory)
    }
    paths = assess_technical_topology(inventory, context.topology()).peer_paths
    assert len(paths) == 10
    body = dict(
        schema='kaori.native-network-authority-policy.v1',
        scope='f' * 64,
        authority=authority.public_payload(),
        issued_at=_NOW.isoformat(),
        expires_at=(_NOW + timedelta(seconds=30)).isoformat(),
        endpoints={
            asset: dict(
                observation=asdict(value), ingress='allowed', egress='allowed', completeness_evidence_ref='c' * 64
            )
            for asset, value in endpoints.items()
        },
        paths=[
            dict(
                kind=p.kind,
                source_asset=p.source_asset,
                destination_asset=p.destination_asset,
                protocol=p.protocol,
                port=p.port,
                state='allowed',
                native_evidence_ref='d' * 64,
            )
            for p in paths
        ],
        execution_authorized=False,
        mutation_authorized=False,
    )

    def envelope(payload):
        return canonical_statement(dict(payload=payload, signature=key.sign(canonical_statement(payload)).hex()))

    wire = envelope(body)
    args = dict(
        authority=authority,
        scope='f' * 64,
        endpoints=endpoints,
        paths=paths,
        now=_NOW + timedelta(seconds=1),
        not_before=_NOW,
        not_after=_NOW + timedelta(seconds=60),
    )
    effective, external = verify_network_policy(wire, **args)
    assert len(external) == 10 and all(o.ingress == o.egress == 'unknown' for o in effective.values())
    # Same actual local observation but no independent proof cannot become Allowed.
    legacy = rows.network_rows(context, endpoints.__getitem__, lambda p: None, lambda a: endpoints[a].binding)
    assert _network(legacy, context) == 'unknown'
    composed = rows.network_rows(
        context,
        endpoints.__getitem__,
        lambda p: None,
        lambda a: endpoints[a].binding,
        read_authority=lambda: authority,
        read_policy=lambda: wire,
        scope=args['scope'],
        clock=lambda: args['now'],
        not_before=args['not_before'],
        not_after=args['not_after'],
    )
    assert _network(composed, context) == 'unknown'  # legacy global authority cannot qualify exact paths
    readings = iter((wire, wire + b' '))
    with pytest.raises(native.SourceRefused):
        rows.network_rows(
            context,
            endpoints.__getitem__,
            lambda p: None,
            lambda a: endpoints[a].binding,
            read_authority=lambda: authority,
            read_policy=lambda: next(readings),
            scope=args['scope'],
            clock=lambda: args['now'],
            not_before=args['not_before'],
            not_after=args['not_after'],
        )
    for change in (
        dict(args, scope='e' * 64),
        dict(args, now=_NOW + timedelta(seconds=31)),
        dict(args, authority=replace(authority, source_fingerprint='e' * 64)),
        dict(
            args,
            endpoints=dict(
                endpoints, **{next(iter(endpoints)): replace(next(iter(endpoints.values())), evidence_ref='f' * 64)}
            ),
        ),
    ):
        with pytest.raises(native.SourceRefused):
            verify_network_policy(wire, **change)
    missing = json.loads(canonical_statement(body))
    missing['paths'].pop()
    with pytest.raises(native.SourceRefused):
        verify_network_policy(envelope(missing), **args)
    bad = json.loads(canonical_statement(body))
    asset = next(iter(endpoints))
    bad['endpoints'][asset]['observation']['candidate_ingress'] = 'unknown'
    bad_endpoints = dict(endpoints, **{asset: replace(endpoints[asset], candidate_ingress='unknown')})
    with pytest.raises(native.SourceRefused):
        verify_network_policy(envelope(bad), **dict(args, endpoints=bad_endpoints))
    with pytest.raises(native.SourceRefused):
        verify_network_policy(wire + b' ', **args)


def test_exact_path_candidate_requires_independent_qualified_path_and_no_global_allow(prepared):
    from dataclasses import asdict, replace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
    from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
    from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, packets_for_asset

    ctx = prepared['context']
    inventory = ctx.inventory()
    paths = assess_technical_topology(inventory, ctx.topology()).peer_paths
    endpoints = {
        asset: native.EndpointPolicyObservation(
            binding_for('network_path_policy', asset),
            'unknown',
            'unknown',
            'a' * 64,
            path_candidates=tuple(
                NativePathCandidate(packet, 'allowed') for packet in packets_for_asset(inventory, paths, asset)
            ),
        )
        for asset in inventory
    }
    key = Ed25519PrivateKey.generate()
    authority = NetworkPolicyAuthority(key.public_key().public_bytes_raw(), 'b' * 64, 'c' * 64)
    body = dict(
        schema='kaori.native-network-authority-policy.v2',
        scope='d' * 64,
        authority=authority.public_payload(),
        issued_at=_NOW.isoformat(),
        expires_at=(_NOW + timedelta(seconds=30)).isoformat(),
        endpoints={
            asset: dict(observation=asdict(o), completeness_evidence_ref='e' * 64) for asset, o in endpoints.items()
        },
        paths=[
            dict(
                kind=p.kind,
                source_asset=p.source_asset,
                destination_asset=p.destination_asset,
                protocol=p.protocol,
                port=p.port,
                state='allowed',
                native_evidence_ref='f' * 64,
                source_egress='allowed',
                destination_ingress='allowed',
            )
            for p in paths
        ],
        execution_authorized=False,
        mutation_authorized=False,
    )

    def run(data=None, observed=endpoints):
        kw = {}
        if data is not None:
            wire = canonical_statement(dict(payload=data, signature=key.sign(canonical_statement(data)).hex()))
            kw = dict(
                read_authority=lambda: authority,
                read_policy=lambda: wire,
                scope='d' * 64,
                clock=lambda: _NOW + timedelta(seconds=1),
                not_before=_NOW,
                not_after=_NOW + timedelta(seconds=60),
            )
        return rows.network_rows(ctx, observed.__getitem__, lambda p: None, lambda a: observed[a].binding, **kw)

    assert all(row['state'] == 'unknown' for row in run())
    assert all(row['state'] == 'allowed' for row in run(body))
    asset = next(iter(endpoints))
    old = endpoints[asset]
    first = old.path_candidates[0]
    forged = replace(old, path_candidates=(replace(first, qualified='allowed'), *old.path_candidates[1:]))
    with pytest.raises(native.SourceRefused):
        run(observed=dict(endpoints, **{asset: forged}))
    wrong = replace(
        old,
        path_candidates=(
            replace(first, packet=replace(first.packet, source_address='10.9.8.7')),
            *old.path_candidates[1:],
        ),
    )
    with pytest.raises(native.SourceRefused):
        run(observed=dict(endpoints, **{asset: wrong}))
    unavailable = replace(old, path_candidates=(replace(first, candidate='unknown'), *old.path_candidates[1:]))
    changed = dict(endpoints, **{asset: unavailable})
    forged_body = dict(
        body, endpoints={a: dict(observation=asdict(o), completeness_evidence_ref='e' * 64) for a, o in changed.items()}
    )
    with pytest.raises(native.SourceRefused):
        run(forged_body, changed)
