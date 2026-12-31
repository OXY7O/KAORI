"""Actual AF_UNIX and signatures; synthetic only, no real provider."""
from threading import Thread

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_native_protected_sink_5636 import setup


@pytest.mark.parametrize('wrong_client',[False,True])
def test_actual_authenticated_sink_transport(tmp_path,monkeypatch,external_directory,wrong_client):
    from scripts.devcontainer import fresh_native_sink_transport as transport

    _,controller,req,peer,expected,sink,holder,_=setup(tmp_path,monkeypatch,external_directory)
    native=Ed25519PrivateKey.generate()
    external=Ed25519PrivateKey.generate()
    other=Ed25519PrivateKey.generate()
    binding=transport.TransportBinding(peer.scope_sha256,peer.peer_receipt_sha256,req.session_nonce,req.slot,
        req.challenge_sha256,req.ciphertext_sha256,req.sink_ref,'a'*32,native.public_key().public_bytes_raw().hex(),
        external.public_key().public_bytes_raw().hex(),req.issued,req.expires)
    source=transport.VerifiedCommitSource(binding,peer,clock=lambda:req.issued,qualify_binding=lambda:binding,qualify_commit=transport.read_external_commit)
    sink.qualify_commit=source.read
    controller.qualify_share=sink.current_admission
    directory=tmp_path/'ipc'
    directory.mkdir(mode=0o700)
    failures=[]
    with transport.SinkServer(directory,binding,peer,sink,controller,source,clock=lambda:req.issued,
            qualify_binding=lambda:binding,qualify_transport_peer=lambda actual:actual,
            sign=native.sign) as server:
        def serve():
            try:
                server.serve()
            except ValueError as exc:
                failures.append(str(exc))
        thread=Thread(target=serve,daemon=True)
        thread.start()
        try:
            signer=other if wrong_client else external
            if wrong_client:
                with pytest.raises(ValueError):
                    with transport.SinkClient(directory,binding,peer,clock=lambda:req.issued,
                        qualify_binding=lambda:binding,qualify_transport_peer=lambda actual:actual,sign=signer.sign):
                        pytest.fail('wrong client completed handshake')
                assert sink._material is None
            else:
                with transport.SinkClient(directory,binding,peer,clock=lambda:req.issued,
                    qualify_binding=lambda:binding,qualify_transport_peer=lambda actual:actual,sign=signer.sign) as client:
                    assert client.deliver(req,bytearray(b'synthetic transport material'))==expected
                    assert client.qualify_delivery(req)==expected
                    name=f'fresh-decrypt-{req.session_nonce}-{req.slot}.claim'
                    for suffix,raw in (('',holder[0].claim),('.delivery-pending',holder[0].pending),('.delivered',holder[0].committed)):
                        path=req.claim_directory/(name+suffix)
                        path.touch(mode=0o600)
                        path.write_bytes(raw)
                    observed=client.commit(holder[0])
                    assert observed['progress']==1 and observed['sealed'] is True
        finally:
            thread.join(timeout=5)
        assert not thread.is_alive()
        assert bool(failures) is wrong_client


def test_signed_commit_alone_is_not_independent_durable_evidence(tmp_path,monkeypatch,external_directory):
    from scripts.devcontainer import fresh_native_sink_transport as transport

    _,_,req,peer,_,_,holder,_=setup(tmp_path,monkeypatch,external_directory)
    native=Ed25519PrivateKey.generate()
    external=Ed25519PrivateKey.generate()
    binding=transport.TransportBinding(peer.scope_sha256,peer.peer_receipt_sha256,req.session_nonce,req.slot,
        req.challenge_sha256,req.ciphertext_sha256,req.sink_ref,'a'*32,native.public_key().public_bytes_raw().hex(),
        external.public_key().public_bytes_raw().hex(),req.issued,req.expires)
    source=transport.VerifiedCommitSource(binding,peer,clock=lambda:req.issued,qualify_binding=lambda:binding,qualify_commit=transport.read_external_commit)
    digest=transport._binding(binding,peer,lambda:req.issued,lambda:binding)
    wire=transport._signed(transport._commit_payload(digest,holder[0]),external.sign,binding.client_pin)
    with pytest.raises(ValueError):
        source.accept(wire)


def test_independent_signed_commit_readback_rejects_changed_record(tmp_path,monkeypatch,external_directory):
    from scripts.devcontainer import fresh_native_sink_transport as transport

    _,_,req,peer,_,_,holder,_=setup(tmp_path,monkeypatch,external_directory)
    native=Ed25519PrivateKey.generate()
    external=Ed25519PrivateKey.generate()
    binding=transport.TransportBinding(peer.scope_sha256,peer.peer_receipt_sha256,req.session_nonce,req.slot,
        req.challenge_sha256,req.ciphertext_sha256,req.sink_ref,'a'*32,native.public_key().public_bytes_raw().hex(),
        external.public_key().public_bytes_raw().hex(),req.issued,req.expires)
    name=f'fresh-decrypt-{req.session_nonce}-{req.slot}.claim'
    for suffix,raw in (('',holder[0].claim),('.delivery-pending',holder[0].pending),('.delivered',holder[0].committed)):
        path=req.claim_directory/(name+suffix)
        path.touch(mode=0o600)
        path.write_bytes(raw)
    source=transport.VerifiedCommitSource(binding,peer,clock=lambda:req.issued,qualify_binding=lambda:binding,
        qualify_commit=transport.read_external_commit)
    digest=transport._binding(binding,peer,lambda:req.issued,lambda:binding)
    wire=transport._signed(transport._commit_payload(digest,holder[0]),external.sign,binding.client_pin)
    source.accept(wire)
    (req.claim_directory/(name+'.delivered')).write_bytes(b'foreign')
    with pytest.raises(ValueError):
        source.read(req)
