"""Protected read-port factory keeps transport inputs bound to exact attempt."""

from dataclasses import replace

import pytest
from test_combined_linux_provider_rows_4800 import binding_for
from test_combined_native_witness_producer_4800 import appointment
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS

from scripts.devcontainer import combined_linux_read_transport as transport
from scripts.devcontainer.combined_linux_native_sources import DnsObservation, ReferenceClockCapture
from scripts.devcontainer.combined_linux_read_ports import bound_read_ports, read_scope, transport_manifest_fingerprint
from scripts.devcontainer.combined_linux_read_transport import ReadAdmission, ReadClient
from scripts.devcontainer.combined_native_provider_session import NativeProviderRequest


def _request(f):
    return NativeProviderRequest(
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


def _clients(request, purpose):
    scope = read_scope(request, purpose)
    keys = ('reference',) if purpose == 'independent_clock_reference' else tuple(t.asset_id for t in _TARGETS)
    result = {}
    for index, key in enumerate(keys):
        c = object.__new__(ReadClient)
        names = (
            tuple(sorted(r.name for r in request.context.dns_requirements if r.asset_id == key))
            if purpose == 'dns_resolution'
            else ()
        )
        c.admission = ReadAdmission(
            scope,
            binding_for(purpose, key),
            'a' * 64,
            str(index + 1) * 64,
            'b' * 64,
            str(index + 4) * 64,
            min(int(_NOW.timestamp() * 1000) + 60000, int(request.not_after.timestamp() * 1000)),
            names,
        )
        c.address = ('127.0.0.1', 11000 + index)
        result[key] = c
    return result


def test_port_has_exact_scope_and_dispatch(prepared, monkeypatch):
    request = _request(prepared)
    monkeypatch.setattr(transport, '_now', lambda: int(_NOW.timestamp() * 1000) + 1000)
    clients = _clients(request, 'dns_resolution')
    monkeypatch.setattr(
        ReadClient, 'dns', lambda client, name: DnsObservation(client.admission.binding, name, 'unknown', (), 'd' * 64)
    )
    manifest = transport_manifest_fingerprint(request, 'dns_resolution', clients)
    ports = bound_read_ports(request, 'dns_resolution', clients, lambda: None, manifest, lambda: manifest)
    required = request.context.dns_requirements[0]
    assert ports.dns(required).binding == clients[required.asset_id].admission.binding
    assert ports.dns(required).name == required.name
    client = clients[required.asset_id]
    client.admission = replace(client.admission, scope='f' * 64)
    with pytest.raises(ValueError):
        ports.dns(required)


def test_clock_port_samples_only_bound_remote_read(prepared, monkeypatch):
    request = _request(prepared)
    monkeypatch.setattr(transport, '_now', lambda: int(_NOW.timestamp() * 1000) + 1000)
    clients = _clients(request, 'independent_clock_reference')
    ticks = iter((1000, 1010, 1020, 1030, 1040, 1050))
    monkeypatch.setattr(ReadClient, 'clock', lambda client: next(ticks))
    manifest = transport_manifest_fingerprint(request, 'independent_clock_reference', clients)
    ports = bound_read_ports(request, 'independent_clock_reference', clients, lambda: None, manifest, lambda: manifest)
    reference = ports.reference
    assert type(reference) is ReferenceClockCapture
    assets = tuple(t.asset_id for t in _TARGETS)
    reference.arm(clients['reference'].admission.binding, assets, 'c' * 64, 1000)
    for asset in assets:
        reference.begin(asset)
        reference.end(asset)
    result = reference.rows('c' * 64)
    assert result['reference_synchronized'] is True
    assert len(result['windows']) == 3


def test_owner_manifest_pin_and_endpoint_drift(prepared, monkeypatch):
    request = _request(prepared)
    monkeypatch.setattr(transport, '_now', lambda: int(_NOW.timestamp() * 1000) + 1000)
    clients = _clients(request, 'dns_resolution')
    manifest = transport_manifest_fingerprint(request, 'dns_resolution', clients)
    readback = {'value': manifest}
    ports = bound_read_ports(request, 'dns_resolution', clients, lambda: None, manifest, lambda: readback['value'])
    asset = request.context.dns_requirements[0].asset_id
    client = clients[asset]
    client.address = ('127.0.0.1', 12345)
    with pytest.raises(ValueError):
        ports.read_binding(asset)
    client.address = ('127.0.0.1', 11000 + list(clients).index(asset))
    readback['value'] = 'f' * 64
    with pytest.raises(ValueError):
        ports.read_binding(asset)
    readback['value'] = manifest
    client.admission = replace(client.admission, server_pin='e' * 64)
    with pytest.raises(ValueError):
        ports.read_binding(asset)


def test_distinct_leafs_same_server_spki_refused(prepared, monkeypatch):
    request = _request(prepared)
    monkeypatch.setattr(transport, '_now', lambda: int(_NOW.timestamp() * 1000) + 1000)
    clients = _clients(request, 'dns_resolution')
    first, second, *_ = clients.values()
    assert first.admission.server_pin != second.admission.server_pin
    second.admission = replace(second.admission, server_spki=first.admission.server_spki)
    with pytest.raises(ValueError):
        transport_manifest_fingerprint(request, 'dns_resolution', clients)


def test_owner_transport_manifest_binds_exact_network_packets(prepared, monkeypatch):
    from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
    from scripts.devcontainer.combined_linux_path_policy import packets_for_asset

    request = _request(prepared)
    monkeypatch.setattr(transport, '_now', lambda: int(_NOW.timestamp() * 1000) + 1000)
    clients = _clients(request, 'network_path_policy')
    inventory = request.context.inventory()
    paths = assess_technical_topology(inventory, request.context.topology()).peer_paths
    for asset, c in clients.items():
        c.admission = replace(c.admission, network_paths=packets_for_asset(inventory, paths, asset))
    original = transport_manifest_fingerprint(request, 'network_path_policy', clients)
    assert len(original) == 64
    selected = next(iter(clients.values()))
    before = selected.admission
    altered = replace(before.network_paths[0], source_address='10.9.8.7')
    selected.admission = replace(before, network_paths=(altered, *before.network_paths[1:]))
    with pytest.raises(ValueError):
        transport_manifest_fingerprint(request, 'network_path_policy', clients)
    selected.admission = replace(before, network_paths=())
    with pytest.raises(ValueError):
        transport_manifest_fingerprint(request, 'network_path_policy', clients)
