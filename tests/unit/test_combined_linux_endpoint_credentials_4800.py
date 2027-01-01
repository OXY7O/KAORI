from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import combined_linux_endpoint_credentials as credentials
from scripts.devcontainer import combined_linux_native_sources as native
from scripts.devcontainer import combined_linux_read_transport as transport
from scripts.devcontainer.combined_linux_endpoint_launcher import SelectedEndpoint


def test_stock_csr_and_owner_tls_material_exact_scope(tmp_path, monkeypatch):
    config = tmp_path / 'source'
    config.mkdir(mode=0o700)
    claims = tmp_path / 'claims'
    claims.mkdir(mode=0o700)
    client = tmp_path / 'client'
    client.mkdir(mode=0o700)
    binding = native.LocalSourceBinding('independent_clock_reference', 'reference', 'a' * 64, 'b' * 64)
    monkeypatch.setattr(native, 'qualify_local_binding', lambda b, p: None)
    selection = credentials.EndpointCsrSelection(
        binding, 'c' * 64, ('127.0.0.1', 18446), transport._now() + 90000, (), None, (), str(config), str(claims)
    )
    owner_key = Ed25519PrivateKey.generate()
    owner = owner_key.public_key().public_bytes_raw()
    ref = credentials.selection_fingerprint(selection)
    with pytest.raises(ValueError):
        credentials.prepare_endpoint_csr(selection, read_current=lambda: selection, read_approval=lambda: 'd' * 64)
    assert list(config.iterdir()) == []
    offer = credentials.prepare_endpoint_csr(selection, read_current=lambda: selection, read_approval=lambda: ref)
    assert (config / 'server.key').stat().st_mode & 0o777 == 0o600
    assert not hasattr(offer, 'private_key')
    with pytest.raises(ValueError):
        credentials.prepare_endpoint_csr(selection, read_current=lambda: selection, read_approval=lambda: ref)
    current = {'offer': offer}
    proof = credentials.offer_fingerprint(offer)
    with pytest.raises(ValueError):
        credentials.prepare_owner_tls_material(offer, client, read_current=lambda: offer, read_approval=lambda: None)
    assert list(client.iterdir()) == []
    material = credentials.prepare_owner_tls_material(
        offer, client, read_current=lambda: current['offer'], read_approval=lambda: proof
    )
    args = dict(installation_fingerprint='d' * 64, provider_source_fingerprint='e' * 64, manifest_fingerprint='f' * 64)
    statement = credentials.owner_deployment_statement(offer, material, **args)
    approval = sha256(statement).hexdigest()
    with pytest.raises(ValueError):
        credentials.sign_owner_endpoint_deployment(
            offer,
            material,
            **args,
            owner_pin=owner,
            read_current=lambda: (offer, material),
            read_approval=lambda: None,
            sign=owner_key.sign,
        )
    wire = credentials.sign_owner_endpoint_deployment(
        offer,
        material,
        **args,
        owner_pin=owner,
        read_current=lambda: (offer, material),
        read_approval=lambda: approval,
        sign=owner_key.sign,
    )
    digest = sha256(wire).hexdigest()
    with monkeypatch.context() as m:
        now = [transport._now()]
        m.setattr(transport, '_now', lambda: now[0])

        def expired_binding(b, p):
            now[0] = selection.expires_ms

        m.setattr(native, 'qualify_local_binding', expired_binding)
        with pytest.raises(ValueError):
            credentials.finalize_endpoint_tls(
                offer,
                material.server_cert,
                material.ca_cert,
                wire,
                owner_pin=owner,
                expected_digest=digest,
                read_current=lambda: selection,
                read_approval=lambda: digest,
            )
        assert {p.name for p in config.iterdir()} == {'server.key', 'server.csr'}
    endpoint = credentials.finalize_endpoint_tls(
        offer,
        material.server_cert,
        material.ca_cert,
        wire,
        owner_pin=owner,
        expected_digest=digest,
        read_current=lambda: selection,
        read_approval=lambda: digest,
    )
    assert type(endpoint) is SelectedEndpoint and endpoint.admission == material.admission
    assert (client / 'client.key').exists() and not (client / 'server.key').exists()
    assert not (config / 'client.key').exists()
    assert not list(claims.iterdir())  # no endpoint start
    with pytest.raises(ValueError):
        credentials.finalize_endpoint_tls(
            offer,
            material.server_cert,
            material.ca_cert,
            wire,
            owner_pin=owner,
            expected_digest=digest,
            read_current=lambda: selection,
            read_approval=lambda: digest,
        )
