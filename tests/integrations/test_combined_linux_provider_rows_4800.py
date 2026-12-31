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
    ['dns_resolution', 'network_path_policy', 'privileged_identity', 'independent_clock_reference', 'transport_dns'],
)
def test_native_capture_enters_existing_provider_lifecycle(prepared, monkeypatch, purpose):
    from test_combined_native_provider_registration_4800 import registry
    from test_combined_native_witness_producer_4800 import appointment

    from app.infrastructure_automation.source import AutomationPilotDenied
    from scripts.devcontainer import combined_linux_provider_port as local
    from scripts.devcontainer import combined_native_provider_session as session
    from scripts.devcontainer.combined_native_provider_registration import NativeProviderRegistration

    use_transport = purpose == 'transport_dns'
    if use_transport:
        purpose = 'dns_resolution'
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

    source_ref = local.source_manifest_fingerprint(purpose, tuple(t.asset_id for t in _TARGETS), bindings)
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
    assert group.begin(request) == (purpose,)
    if reference is not None:
        for target in _TARGETS:
            reference.begin(target.asset_id)
            reference.end(target.asset_id)
    current['now'] = _NOW + timedelta(seconds=3)
    assert group.finalize(request, f['result']) == (purpose,)
    assert purpose in mounted and group.abort()
    with pytest.raises(AutomationPilotDenied):
        group.finalize(request, f['result'])
